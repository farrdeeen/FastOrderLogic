"""
services/wa_inbox.py
────────────────────
The super-admin Inbox's WhatsApp half: the store's official WhatsApp Business
APP number (9311886444) joined to the Cloud API through Meta's "coexistence"
onboarding. The phone keeps working exactly as before; Meta copies every
message — received, sent from the phone, and the history sync — to our webhook,
and replies typed here go out through the Cloud API.

THE ONE RULE: nothing on this number may reach the AI bot. routes/webhook.py asks
`claims(body)` first, and anything for a phone_number_id other than the bot's
(WHATSAPP_PHONE_ID) comes here and stops here — no chat_service, no orders, no
follow-ups, no read receipts.

Tables (self-provisioning):
  wa_inbox_config    single row: phone id, WABA, display number, encrypted token
  wa_inbox_messages  one row per wamid (deterministic PK: both gunicorn workers
                     may see the same webhook retry — INSERT IGNORE, never dupes)
  wa_inbox_contacts  name + read marker per customer
"""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import text

from database import SessionLocal

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 24 * 3600
_COEX_FIELDS = {"smb_message_echoes", "history", "smb_app_state_sync"}
_MEDIA_TYPES = {"image", "video", "audio", "document", "sticker"}

_DDL = [
    """CREATE TABLE IF NOT EXISTS wa_inbox_config (
      id               TINYINT      NOT NULL PRIMARY KEY,
      phone_number_id  VARCHAR(64)  NULL,
      waba_id          VARCHAR(64)  NULL,
      display_number   VARCHAR(32)  NULL,
      verified_name    VARCHAR(191) NULL,
      token_enc        TEXT         NULL,
      es_config_id     VARCHAR(64)  NULL,
      connected_at     DATETIME     NULL,
      updated_by       VARCHAR(191) NULL,
      updated_at       TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS wa_inbox_messages (
      wamid      VARCHAR(191) NOT NULL PRIMARY KEY,
      contact    VARCHAR(32)  NOT NULL,
      direction  VARCHAR(3)   NOT NULL,
      source     VARCHAR(16)  NOT NULL,
      msg_type   VARCHAR(24)  NOT NULL,
      body       TEXT         NULL,
      media_id   VARCHAR(128) NULL,
      mime       VARCHAR(128) NULL,
      filename   VARCHAR(255) NULL,
      status     VARCHAR(16)  NULL,
      ts         BIGINT       NOT NULL,
      created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      KEY idx_contact_ts (contact, ts),
      KEY idx_ts (ts),
      KEY idx_media (media_id)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS wa_inbox_contacts (
      wa_id        VARCHAR(32)  NOT NULL PRIMARY KEY,
      name         VARCHAR(191) NULL,
      last_read_ts BIGINT       NOT NULL DEFAULT 0,
      last_in_ts   BIGINT       NOT NULL DEFAULT 0,
      updated_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
]
_READY = False


def ensure_tables(db=None) -> None:
    global _READY
    if _READY:
        return
    own = db is None
    db = db or SessionLocal()
    try:
        for ddl in _DDL:
            db.execute(text(ddl))
        db.commit()
        _READY = True
    finally:
        if own:
            db.close()


def _version() -> str:
    return os.getenv("WHATSAPP_API_VERSION", "v20.0")


def _graph(path: str) -> str:
    return f"https://graph.facebook.com/{_version()}/{path.lstrip('/')}"


def _digits(v: Any) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ── config ───────────────────────────────────────────────────────────────────
def get_config(db) -> dict:
    ensure_tables(db)
    row = db.execute(text("SELECT * FROM wa_inbox_config WHERE id=1")).mappings().first()
    cfg = dict(row) if row else {}
    cfg["phone_number_id"] = cfg.get("phone_number_id") or os.getenv("WHATSAPP_INBOX_PHONE_ID") or None
    return cfg


def _token(cfg: dict) -> str:
    if cfg.get("token_enc"):
        try:
            from services.marketing import crypto
            tok = (crypto.decrypt(cfg["token_enc"]) or {}).get("access_token")
            if tok:
                return tok
        except Exception as exc:
            logger.warning("wa_inbox token decrypt failed: %s", exc)
    # A system-user token that has been given the new WABA works as well.
    return os.getenv("WHATSAPP_INBOX_TOKEN") or os.getenv("WHATSAPP_ACCESS_TOKEN", "")


def _save_config(db, user: str, **fields) -> None:
    ensure_tables(db)
    cols = ["phone_number_id", "waba_id", "display_number", "verified_name",
            "token_enc", "es_config_id", "connected_at"]
    vals = {k: fields[k] for k in cols if k in fields}
    vals["updated_by"] = user
    sets = ", ".join(f"{k}=:{k}" for k in vals)
    db.execute(text(
        f"INSERT INTO wa_inbox_config (id, {', '.join(vals)}) VALUES (1, {', '.join(':' + k for k in vals)}) "
        f"ON DUPLICATE KEY UPDATE {sets}"), vals)
    db.commit()


def status(db) -> dict:
    cfg = get_config(db)
    last = db.execute(text("SELECT MAX(ts) FROM wa_inbox_messages")).scalar()
    return {
        "connected": bool(cfg.get("phone_number_id")),
        "phone_number_id": cfg.get("phone_number_id"),
        "waba_id": cfg.get("waba_id"),
        "display_number": cfg.get("display_number"),
        "verified_name": cfg.get("verified_name"),
        "connected_at": cfg["connected_at"].isoformat() if cfg.get("connected_at") else None,
        "es_config_id": cfg.get("es_config_id") or os.getenv("WHATSAPP_ES_CONFIG_ID") or "",
        "app_id": os.getenv("FACEBOOK_APP_ID", ""),
        "graph_version": os.getenv("FACEBOOK_API_VERSION") or _version(),
        "has_app_secret": bool(os.getenv("FACEBOOK_APP_SECRET")),
        "last_message_ts": int(last) if last else None,
    }


def set_es_config(db, user: str, es_config_id: str) -> None:
    es = _digits(es_config_id)
    if not es:
        raise ValueError("Configuration ID is a number from Facebook Login for Business → Configurations")
    _save_config(db, user, es_config_id=es)


def _request_sync(pid: str, token: str) -> None:
    """Ask Meta to push contacts + up to 6 months of history. Only allowed in the
    first 24 h after onboarding — Meta answers with an error after that, harmless."""
    for kind in ("smb_app_state_sync", "history"):
        try:
            r = httpx.post(_graph(f"{pid}/smb_app_data"), timeout=20,
                           headers={"Authorization": f"Bearer {token}"},
                           json={"messaging_product": "whatsapp", "sync_type": kind})
            logger.info("wa_inbox %s sync request → %s %s", kind, r.status_code, r.text[:300])
        except httpx.HTTPError as exc:
            logger.warning("wa_inbox %s sync request failed: %s", kind, exc)


def connect(db, user: str, code: str, waba_id: str, phone_number_id: str, page_url: str = "") -> dict:
    """Finish Embedded Signup: code → business token, subscribe our app to the
    WABA (that is what routes its webhooks to us), read the number, request sync."""
    app_id, secret = os.getenv("FACEBOOK_APP_ID"), os.getenv("FACEBOOK_APP_SECRET")
    if not (app_id and secret):
        raise ValueError("FACEBOOK_APP_ID / FACEBOOK_APP_SECRET are not set on the server")
    pid, waba = _digits(phone_number_id), _digits(waba_id)
    if not code:
        raise ValueError("Meta did not return a signup code — finish the popup and try again")
    # The exchange must name the redirect_uri the popup used (else 36008). With
    # the JS SDK that is the calling page, so try none, the page, its origin; a
    # mismatch does not burn the code.
    origin = "/".join(page_url.split("/")[:3]) + "/" if page_url.startswith("https://") else ""
    tries = list(dict.fromkeys([None] + [u for u in (page_url, origin) if u.startswith("https://")]))
    for redirect in tries:
        params = {"client_id": app_id, "client_secret": secret, "code": code}
        if redirect is not None:
            params["redirect_uri"] = redirect
        r = httpx.get(_graph("oauth/access_token"), timeout=20, params=params)
        logger.info("wa_inbox connect: code exchange redirect_uri=%r -> %s", redirect, r.status_code)
        if r.status_code == 200 or "36008" not in r.text:
            break
    if r.status_code != 200:
        raise ValueError(f"Meta refused the signup code: {r.text[:300]}")
    token = r.json().get("access_token")
    if not token:
        raise ValueError("Meta returned no access token")
    auth = {"Authorization": f"Bearer {token}"}
    if not waba:  # the browser never got the FINISH event: ask Meta what the token was granted
        dbg = httpx.get(_graph("debug_token"), timeout=20,
                        params={"input_token": token, "access_token": f"{app_id}|{secret}"})
        scopes = (dbg.json().get("data") or {}).get("granular_scopes") or [] if dbg.status_code == 200 else []
        waba = next((_digits(t) for sc in scopes if sc.get("scope") == "whatsapp_business_management"
                     for t in sc.get("target_ids") or []), "")
        logger.info("wa_inbox connect: no FINISH event, debug_token gave waba=%s", waba or "none")
        if not waba:
            raise ValueError(f"Meta granted no WhatsApp account to this app: {dbg.text[:300]}")
    if not pid:  # business-app onboarding's FINISH event carries only waba_id
        nums = httpx.get(_graph(f"{waba}/phone_numbers"), headers=auth, timeout=20)
        pid = _digits(((nums.json().get("data") or [{}])[0] if nums.status_code == 200 else {}).get("id"))
        if not pid:
            raise ValueError(f"Could not find the phone number on that WhatsApp account: {nums.text[:300]}")
    if pid == _digits(os.getenv("WHATSAPP_PHONE_ID")):
        raise ValueError("That is the bot's own number — the Inbox can't take it over")
    sub = httpx.post(_graph(f"{waba}/subscribed_apps"), headers=auth, timeout=20)
    if sub.status_code != 200:
        raise ValueError(f"Could not subscribe the app to the WhatsApp account: {sub.text[:300]}")
    info = httpx.get(_graph(pid), headers=auth, timeout=20,
                     params={"fields": "display_phone_number,verified_name"})
    meta = info.json() if info.status_code == 200 else {}
    from datetime import datetime
    from services.marketing import crypto
    _save_config(db, user, phone_number_id=pid, waba_id=waba,
                 display_number=_digits(meta.get("display_phone_number")) or None,
                 verified_name=meta.get("verified_name"),
                 token_enc=crypto.encrypt({"access_token": token}),
                 connected_at=datetime.utcnow())
    _request_sync(pid, token)
    return status(db)


def link_manual(db, user: str, phone_number_id: str) -> dict:
    """Number already onboarded some other way: just point the Inbox at it."""
    pid = _digits(phone_number_id)
    if not pid:
        raise ValueError("Phone number ID is required")
    if pid == _digits(os.getenv("WHATSAPP_PHONE_ID")):
        raise ValueError("That is the AI bot's number — the Inbox number must be a different one")
    from datetime import datetime
    cfg = get_config(db)
    info = httpx.get(_graph(pid), timeout=20, headers={"Authorization": f"Bearer {_token(cfg)}"},
                     params={"fields": "display_phone_number,verified_name"})
    if info.status_code != 200:
        raise ValueError(f"Meta does not let our token read that number: {info.text[:300]}")
    meta = info.json()
    _save_config(db, user, phone_number_id=pid, display_number=_digits(meta.get("display_phone_number")),
                 verified_name=meta.get("verified_name"), connected_at=datetime.utcnow())
    return status(db)


def disconnect(db, user: str) -> None:
    """Unlink the Inbox from the number. Does not offboard it from Meta — the
    phone app is untouched either way."""
    _save_config(db, user, phone_number_id=None, waba_id=None, token_enc=None,
                 display_number=None, verified_name=None, connected_at=None)


# ── webhook ──────────────────────────────────────────────────────────────────
def _changes(body: dict):
    for entry in (body or {}).get("entry") or []:
        for ch in entry.get("changes") or []:
            yield ch.get("field") or "", ch.get("value") or {}


def claims(body: dict) -> bool:
    """True when this webhook belongs to the Inbox and must NOT reach the bot.

    Pure (no DB): coexistence-only fields, or any phone_number_id that is not
    the bot's. The bot can only answer from its own number, so a message for
    another number reaching it is a bug by definition."""
    bot = _digits(os.getenv("WHATSAPP_PHONE_ID"))
    for field, value in _changes(body):
        if field in _COEX_FIELDS:
            return True
        pid = _digits((value.get("metadata") or {}).get("phone_number_id"))
        if pid and bot and pid != bot:
            return True
    return False


def _content(m: dict) -> dict:
    """One Cloud API message object → {msg_type, body, media_id, mime, filename}."""
    t = m.get("type") or "unknown"
    out = {"msg_type": t, "body": None, "media_id": None, "mime": None, "filename": None}
    if t == "text":
        out["body"] = (m.get("text") or {}).get("body")
    elif t in _MEDIA_TYPES:
        md = m.get(t) or {}
        out.update(media_id=md.get("id"), mime=md.get("mime_type"),
                   filename=md.get("filename"), body=md.get("caption"))
    elif t == "location":
        loc = m.get("location") or {}
        out["body"] = " ".join(str(x) for x in (loc.get("name"), loc.get("address")) if x) or \
            f"📍 {loc.get('latitude')}, {loc.get('longitude')}"
    elif t == "contacts":
        names = [((c.get("name") or {}).get("formatted_name") or "") for c in m.get("contacts") or []]
        out["body"] = "👤 " + ", ".join(n for n in names if n)
    elif t == "reaction":
        out["body"] = (m.get("reaction") or {}).get("emoji") or ""
    elif t == "button":
        out["body"] = (m.get("button") or {}).get("text")
    elif t == "interactive":
        it = m.get("interactive") or {}
        out["body"] = ((it.get("button_reply") or it.get("list_reply") or {}).get("title"))
    elif t == "order":
        items = (m.get("order") or {}).get("product_items") or []
        out["body"] = f"🛒 Order: {len(items)} item(s)"
    elif t == "template":
        out["body"] = "[template message]"
    if out["body"] is None and not out["media_id"]:
        out["body"] = f"[{t}]"
    return out


def parse_webhook(body: dict) -> Dict[str, list]:
    """Pure: webhook body → rows to store. Kept separate so it is testable."""
    msgs, contacts, statuses = [], [], []
    for field, value in _changes(body):
        biz = _digits((value.get("metadata") or {}).get("display_phone_number"))
        for c in value.get("contacts") or []:
            name = ((c.get("profile") or {}).get("name") or "").strip()
            if c.get("wa_id"):
                contacts.append({"wa_id": _digits(c["wa_id"]), "name": name})
        for m in value.get("messages") or []:
            if not m.get("id"):
                continue
            msgs.append({"wamid": m["id"], "contact": _digits(m.get("from")), "direction": "in",
                         "source": "webhook", "ts": int(m.get("timestamp") or time.time()),
                         "status": None, **_content(m)})
        for m in value.get("message_echoes") or []:
            if not m.get("id"):
                continue
            msgs.append({"wamid": m["id"], "contact": _digits(m.get("to")), "direction": "out",
                         "source": "app", "ts": int(m.get("timestamp") or time.time()),
                         "status": "sent", **_content(m)})
        for h in value.get("history") or []:
            for th in h.get("threads") or []:
                peer = _digits(th.get("id"))
                for m in th.get("messages") or []:
                    if not m.get("id"):
                        continue
                    frm = _digits(m.get("from"))
                    out = bool(biz and frm == biz) or (bool(peer) and frm != peer)
                    msgs.append({"wamid": m["id"], "contact": peer or frm,
                                 "direction": "out" if out else "in", "source": "history",
                                 "ts": int(m.get("timestamp") or 0),
                                 "status": ((m.get("history_context") or {}).get("status") or "").lower() or None,
                                 **_content(m)})
        for s in value.get("state_sync") or []:
            c = s.get("contact") or {}
            if s.get("type") == "contact" and c.get("phone_number") and s.get("action") != "remove":
                contacts.append({"wa_id": _digits(c["phone_number"]),
                                 "name": (c.get("full_name") or c.get("first_name") or "").strip()})
        for st in value.get("statuses") or []:
            if st.get("id") and st.get("status"):
                statuses.append({"wamid": st["id"], "status": st["status"]})
    return {"messages": [m for m in msgs if m["contact"]], "contacts": contacts, "statuses": statuses}




def store(db, parsed: dict) -> int:
    ensure_tables(db)
    for c in parsed["contacts"]:
        db.execute(text(
            "INSERT INTO wa_inbox_contacts (wa_id, name) VALUES (:wa_id, :name) "
            "ON DUPLICATE KEY UPDATE name = COALESCE(NULLIF(VALUES(name), ''), name)"), c)
    n = 0
    for m in parsed["messages"]:
        res = db.execute(text(
            "INSERT IGNORE INTO wa_inbox_messages "
            "(wamid, contact, direction, source, msg_type, body, media_id, mime, filename, status, ts) VALUES "
            "(:wamid, :contact, :direction, :source, :msg_type, :body, :media_id, :mime, :filename, :status, :ts)"),
            m)
        n += res.rowcount or 0
        db.execute(text(
            "INSERT INTO wa_inbox_contacts (wa_id, last_in_ts) VALUES (:c, :t) "
            "ON DUPLICATE KEY UPDATE last_in_ts = GREATEST(last_in_ts, VALUES(last_in_ts))"),
            {"c": m["contact"], "t": m["ts"] if m["direction"] == "in" else 0})
        if m["source"] == "history":  # old history is not "unread"
            db.execute(text("UPDATE wa_inbox_contacts SET last_read_ts = GREATEST(last_read_ts, :t) "
                            "WHERE wa_id = :c"), {"c": m["contact"], "t": m["ts"]})
    for s in parsed["statuses"]:
        # Only move forward: a late "delivered" must not overwrite "read".
        db.execute(text(
            "UPDATE wa_inbox_messages SET status = :status WHERE wamid = :wamid AND "
            "(status IS NULL OR FIELD(status,'sent','delivered','read','failed') < FIELD(:status,'sent','delivered','read','failed'))"),
            s)
    db.commit()
    return n


def ingest(body: dict) -> None:
    """Webhook background task — its own session (the request's is closed)."""
    db = SessionLocal()
    try:
        parsed = parse_webhook(body)
        n = store(db, parsed)
        logger.info("wa_inbox stored %d new message(s), %d status update(s)", n, len(parsed["statuses"]))
    except Exception:
        logger.exception("wa_inbox ingest failed")
    finally:
        db.close()


# ── reads ────────────────────────────────────────────────────────────────────
def list_chats(db, q: str = "", limit: int = 200) -> List[dict]:
    ensure_tables(db)
    params: Dict[str, Any] = {"limit": int(limit)}
    where = ""
    if q:
        where = "WHERE (c.name LIKE :q OR x.contact LIKE :q)"
        params["q"] = f"%{q.strip()}%"
    rows = db.execute(text(f"""
        SELECT x.contact, x.last_ts, c.name, COALESCE(c.last_read_ts,0) AS last_read_ts,
               COALESCE(c.last_in_ts,0) AS last_in_ts,
               (SELECT COUNT(*) FROM wa_inbox_messages u WHERE u.contact = x.contact
                  AND u.direction='in' AND u.ts > COALESCE(c.last_read_ts,0)) AS unread,
               lm.body, lm.msg_type, lm.direction
        FROM (SELECT contact, MAX(ts) AS last_ts FROM wa_inbox_messages GROUP BY contact) x
        LEFT JOIN wa_inbox_contacts c ON c.wa_id = x.contact
        LEFT JOIN wa_inbox_messages lm ON lm.wamid = (
            SELECT m2.wamid FROM wa_inbox_messages m2 WHERE m2.contact = x.contact
            ORDER BY m2.ts DESC, m2.created_at DESC LIMIT 1)
        {where}
        ORDER BY x.last_ts DESC LIMIT :limit"""), params).mappings().all()
    now = time.time()
    return [{
        "contact": r["contact"], "name": r["name"] or "", "last_ts": int(r["last_ts"] or 0),
        "unread": int(r["unread"] or 0), "preview": r["body"] or f"[{r['msg_type']}]",
        "preview_out": r["direction"] == "out",
        "window_open": now - int(r["last_in_ts"] or 0) < WINDOW_SECONDS,
    } for r in rows]


def list_messages(db, contact: str, before: Optional[int] = None, limit: int = 80) -> dict:
    ensure_tables(db)
    contact = _digits(contact)
    params: Dict[str, Any] = {"c": contact, "limit": int(limit)}
    cond = ""
    if before:
        cond, params["b"] = "AND ts < :b", int(before)
    rows = db.execute(text(
        f"SELECT wamid, direction, source, msg_type, body, media_id, mime, filename, status, ts "
        f"FROM wa_inbox_messages WHERE contact = :c {cond} ORDER BY ts DESC, created_at DESC LIMIT :limit"),
        params).mappings().all()
    c = db.execute(text("SELECT name, last_in_ts FROM wa_inbox_contacts WHERE wa_id=:c"),
                   {"c": contact}).mappings().first() or {}
    last_in = int(c.get("last_in_ts") or 0)
    return {
        "contact": contact, "name": c.get("name") or "",
        "window_open": time.time() - last_in < WINDOW_SECONDS,
        "window_closes_at": last_in + WINDOW_SECONDS if last_in else None,
        "has_more": len(rows) == int(limit),
        "messages": [dict(r) for r in reversed(rows)],
    }


def mark_read(db, contact: str) -> None:
    ensure_tables(db)
    db.execute(text(
        "UPDATE wa_inbox_contacts SET last_read_ts = GREATEST(last_read_ts, "
        "(SELECT COALESCE(MAX(ts),0) FROM wa_inbox_messages WHERE contact=:c)) WHERE wa_id=:c"),
        {"c": _digits(contact)})
    db.commit()


# ── sending ──────────────────────────────────────────────────────────────────
class WindowClosed(Exception):
    pass


def _send_kind(mime: str) -> str:
    mime = (mime or "").lower()
    if mime in ("image/jpeg", "image/png"):
        return "image"
    if mime.startswith("video/") and mime in ("video/mp4", "video/3gpp"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    return "document"


def send(db, user: str, contact: str, body: str = "", file: Optional[dict] = None) -> dict:
    cfg = get_config(db)
    pid = cfg.get("phone_number_id")
    if not pid:
        raise ValueError("WhatsApp is not connected yet")
    contact = _digits(contact)
    last_in = db.execute(text("SELECT last_in_ts FROM wa_inbox_contacts WHERE wa_id=:c"),
                         {"c": contact}).scalar() or 0
    if time.time() - int(last_in) >= WINDOW_SECONDS:
        # Outside 24 h only a paid template may be sent — never do that silently.
        raise WindowClosed("The customer hasn't messaged in 24 hours. Reply from the phone app (free), "
                           "or send an approved template.")
    body = (body or "").strip()
    if not body and not file:
        raise ValueError("Type a message or attach a file")
    token = _token(cfg)
    auth = {"Authorization": f"Bearer {token}"}
    payload: Dict[str, Any] = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": contact}
    row = {"msg_type": "text", "body": body, "media_id": None, "mime": None, "filename": None}
    if file:
        kind = _send_kind(file["mime"])
        up = httpx.post(_graph(f"{pid}/media"), headers=auth, timeout=60,
                        data={"messaging_product": "whatsapp", "type": file["mime"]},
                        files={"file": (file["filename"], file["data"], file["mime"])})
        if up.status_code != 200:
            raise ValueError(f"WhatsApp rejected the file: {up.text[:300]}")
        media_id = up.json().get("id")
        obj: Dict[str, Any] = {"id": media_id}
        if body and kind != "audio":
            obj["caption"] = body
        if kind == "document":
            obj["filename"] = file["filename"]
        payload.update(type=kind, **{kind: obj})
        row.update(msg_type=kind, media_id=media_id, mime=file["mime"], filename=file["filename"],
                   body=body or None)
    else:
        payload.update(type="text", text={"body": body, "preview_url": True})
    r = httpx.post(_graph(f"{pid}/messages"), headers=auth, json=payload, timeout=30)
    if r.status_code != 200:
        logger.error("wa_inbox send failed %s: %s", r.status_code, r.text)
        raise ValueError(f"WhatsApp refused the message: {r.text[:300]}")
    wamid = (r.json().get("messages") or [{}])[0].get("id") or f"local-{time.time_ns()}"
    row.update(wamid=wamid, contact=contact, direction="out", source="dashboard",
               status="sent", ts=int(time.time()))
    store(db, {"messages": [row], "contacts": [], "statuses": []})
    logger.info("wa_inbox sent %s to %s by %s", row["msg_type"], contact, user)
    return row


def fetch_media(db, media_id: str) -> dict:
    """Proxy a WhatsApp media id — only ids we actually stored, so this is not an
    open proxy for arbitrary Graph objects."""
    ensure_tables(db)
    row = db.execute(text("SELECT mime, filename FROM wa_inbox_messages WHERE media_id=:m LIMIT 1"),
                     {"m": media_id}).mappings().first()
    if not row:
        raise LookupError("Unknown media")
    auth = {"Authorization": f"Bearer {_token(get_config(db))}"}
    meta = httpx.get(_graph(media_id), headers=auth, timeout=20)
    if meta.status_code != 200:
        raise LookupError("WhatsApp no longer has this file (media expires after ~30 days)")
    data = httpx.get(meta.json().get("url", ""), headers=auth, timeout=60)
    if data.status_code != 200:
        raise LookupError("Could not download the file from WhatsApp")
    return {"data": data.content, "mime": row["mime"] or data.headers.get("content-type", "application/octet-stream"),
            "filename": row["filename"] or media_id}


if __name__ == "__main__":
    # Pure self-check: python -m services.wa_inbox  (no DB, no network)
    os.environ["WHATSAPP_PHONE_ID"] = "1024802667392817"
    bot_msg = {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "1024802667392817"}, "messages": [{"id": "a", "type": "text"}]}}]}]}
    assert not claims(bot_msg), "bot traffic must stay with the bot"
    inbox_msg = {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "555", "display_phone_number": "91 93118 86444"},
        "contacts": [{"wa_id": "919800000001", "profile": {"name": "Ravi"}}],
        "messages": [{"id": "w1", "from": "919800000001", "timestamp": "1700000000",
                      "type": "image", "image": {"id": "m1", "mime_type": "image/jpeg", "caption": "this one"}}],
        "statuses": [{"id": "w0", "status": "read"}]}}]}]}
    assert claims(inbox_msg), "another number must never reach the bot"
    echo = {"entry": [{"changes": [{"field": "smb_message_echoes", "value": {
        "metadata": {"phone_number_id": "555"},
        "message_echoes": [{"id": "e1", "from": "919311886444", "to": "919800000001",
                            "timestamp": "1700000100", "type": "text", "text": {"body": "sent from phone"}}]}}]}]}
    assert claims(echo)
    hist = {"entry": [{"changes": [{"field": "history", "value": {
        "metadata": {"display_phone_number": "919311886444"},
        "history": [{"threads": [{"id": "919800000001", "messages": [
            {"id": "h1", "from": "919311886444", "timestamp": "1690000000", "type": "text", "text": {"body": "old out"},
             "history_context": {"status": "READ"}},
            {"id": "h2", "from": "919800000001", "timestamp": "1690000001", "type": "text", "text": {"body": "old in"}}]}]}]}}]}]}
    p = parse_webhook(inbox_msg)
    assert p["messages"][0] == {"wamid": "w1", "contact": "919800000001", "direction": "in", "source": "webhook",
                                "ts": 1700000000, "status": None, "msg_type": "image", "body": "this one",
                                "media_id": "m1", "mime": "image/jpeg", "filename": None}, p
    assert p["contacts"] == [{"wa_id": "919800000001", "name": "Ravi"}] and p["statuses"][0]["status"] == "read"
    e = parse_webhook(echo)["messages"][0]
    assert e["direction"] == "out" and e["contact"] == "919800000001" and e["body"] == "sent from phone"
    h = parse_webhook(hist)["messages"]
    assert [(m["wamid"], m["direction"], m["status"]) for m in h] == [("h1", "out", "read"), ("h2", "in", None)], h
    sync = {"entry": [{"changes": [{"field": "smb_app_state_sync", "value": {"state_sync": [
        {"type": "contact", "action": "add", "contact": {"full_name": "Ravi K", "phone_number": "+91 98000 00001"}}]}}]}]}
    assert parse_webhook(sync)["contacts"] == [{"wa_id": "919800000001", "name": "Ravi K"}]
    assert _send_kind("image/png") == "image" and _send_kind("application/pdf") == "document"
    assert _send_kind("image/webp") == "document"
    print("wa_inbox self-check OK")
