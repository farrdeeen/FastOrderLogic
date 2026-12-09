"""
services/customer_app.py
────────────────────────
The customer chat app (installable PWA at /c/): each customer gets exactly two
threads, MD (super admin only) and Staff (shared team inbox).

Storage is deliberately the EXISTING chat tables, so the dashboard's Chat inbox
and every tool in it (saved replies, products, media, orders panel) work on app
threads unchanged:

  chat_sessions  one row per thread; phone_number = 'md:<10 digits>' or
                 'st:<10 digits>', channel = 'app_md' / 'app_staff'. The prefix
                 keeps the UNIQUE(phone_number) key and means no WhatsApp lookup
                 by a real phone can ever pick an app thread up.
  chat_messages  sender 'user' = customer, 'ai' = staff (as for WhatsApp human
                 replies). meta JSON holds media/reply/reactions/edits.

Only three small tables are new: app_devices (login tokens, never expire),
app_otps (login codes) and app_settings (brand name/logo, key/value).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

KINDS = {"md": "app_md", "staff": "app_staff"}
PREFIX = {"md": "md:", "staff": "st:"}

OTP_TTL_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_MAX_SENDS = 3            # per OTP_SEND_WINDOW_MINUTES per mobile
OTP_SEND_WINDOW_MINUTES = 15
EDIT_WINDOW_MINUTES = 15
TYPING_SECONDS = 6

DDL = [
    """CREATE TABLE IF NOT EXISTS app_devices (
      id            BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
      mobile        CHAR(10)     NOT NULL,
      token_hash    CHAR(64)     NOT NULL,
      label         VARCHAR(255) NULL,
      created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
      last_seen_at  DATETIME     NULL,
      revoked_at    DATETIME     NULL,
      UNIQUE KEY uq_token (token_hash),
      KEY idx_mobile (mobile)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS app_otps (
      id          BIGINT      NOT NULL AUTO_INCREMENT PRIMARY KEY,
      mobile      CHAR(10)    NOT NULL,
      code_hash   CHAR(64)    NOT NULL,
      attempts    INT         NOT NULL DEFAULT 0,
      expires_at  DATETIME    NOT NULL,
      used_at     DATETIME    NULL,
      created_at  DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
      KEY idx_mobile_created (mobile, created_at)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS app_settings (
      k  VARCHAR(64) NOT NULL PRIMARY KEY,
      v  TEXT        NULL
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
]
_READY = False


def ensure_schema(db: Session) -> None:
    global _READY
    if _READY:
        return
    for ddl in DDL:
        db.execute(text(ddl))
    db.commit()
    from services.chat_service import ensure_chat_session_columns
    ensure_chat_session_columns(db)
    # 2026-12-09: the Staff thread became AI-first (it shipped human-only).
    # One-time, marker-guarded, so a later staff takeover is never undone.
    done = db.execute(text("SELECT v FROM app_settings WHERE k = 'migr_staff_ai'")).scalar()
    if not done:
        db.execute(text("UPDATE chat_sessions SET is_human = 0 WHERE channel = 'app_staff'"))
        db.execute(text("INSERT IGNORE INTO app_settings (k, v) VALUES ('migr_staff_ai', '1')"))
        db.commit()
    _READY = True


# ── pure helpers ─────────────────────────────────────────────────────────────

def normalize_mobile(raw: str) -> str:
    """10-digit Indian mobile, or '' if it isn't one."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else ""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _code_hash(mobile: str, code: str) -> str:
    # Keyed by the mobile so one leaked hash can't be replayed for another number.
    return _sha(f"{mobile}:{code}")


def thread_phone(kind: str, mobile: str) -> str:
    return f"{PREFIX[kind]}{mobile}"


def kind_of_phone(phone: str) -> Optional[str]:
    phone = str(phone or "")
    if phone.startswith("md:"):
        return "md"
    if phone.startswith("st:"):
        return "staff"
    return None


def _meta(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


# ── OTP ──────────────────────────────────────────────────────────────────────

class OtpError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def create_otp(db: Session, mobile: str) -> str:
    """Store a fresh code for *mobile* and return it (caller delivers it)."""
    sent = db.execute(text(
        "SELECT COUNT(*) FROM app_otps WHERE mobile = :m "
        "AND created_at > NOW() - INTERVAL :w MINUTE"
    ), {"m": mobile, "w": OTP_SEND_WINDOW_MINUTES}).scalar() or 0
    if sent >= OTP_MAX_SENDS:
        raise OtpError("Too many codes requested. Try again in a few minutes.", 429)
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.execute(text(
        "INSERT INTO app_otps (mobile, code_hash, expires_at, created_at) "
        "VALUES (:m, :h, NOW() + INTERVAL :ttl MINUTE, NOW())"
    ), {"m": mobile, "h": _code_hash(mobile, code), "ttl": OTP_TTL_MINUTES})
    db.commit()
    return code


def verify_otp(db: Session, mobile: str, code: str) -> None:
    """Consume the newest live code for *mobile* or raise OtpError."""
    row = db.execute(text(
        "SELECT id, code_hash, attempts FROM app_otps "
        "WHERE mobile = :m AND used_at IS NULL AND expires_at > NOW() "
        "ORDER BY id DESC LIMIT 1 FOR UPDATE"
    ), {"m": mobile}).mappings().first()
    if not row:
        db.rollback()
        raise OtpError("Code expired. Request a new one.")
    if row["attempts"] >= OTP_MAX_ATTEMPTS:
        db.rollback()
        raise OtpError("Too many wrong attempts. Request a new code.", 429)
    if not hmac.compare_digest(row["code_hash"], _code_hash(mobile, str(code or "").strip())):
        db.execute(text("UPDATE app_otps SET attempts = attempts + 1 WHERE id = :id"), {"id": row["id"]})
        db.commit()
        raise OtpError("Wrong code.")
    db.execute(text("UPDATE app_otps SET used_at = NOW() WHERE id = :id"), {"id": row["id"]})
    db.commit()


# ── devices (login that never expires) ───────────────────────────────────────

def create_device(db: Session, mobile: str, label: str = "") -> str:
    token = secrets.token_urlsafe(32)
    db.execute(text(
        "INSERT INTO app_devices (mobile, token_hash, label, created_at, last_seen_at) "
        "VALUES (:m, :h, :l, NOW(), NOW())"
    ), {"m": mobile, "h": _sha(token), "l": (label or "")[:255]})
    db.commit()
    return token


def device_for_token(db: Session, token: str) -> Optional[dict]:
    if not token:
        return None
    row = db.execute(text(
        "SELECT id, mobile, label, created_at, last_seen_at FROM app_devices "
        "WHERE token_hash = :h AND revoked_at IS NULL"
    ), {"h": _sha(token)}).mappings().first()
    if not row:
        return None
    dev = dict(row)
    # last_seen is "online / last seen"; one write a minute is plenty.
    if not dev["last_seen_at"] or dev["last_seen_at"] < datetime.now() - timedelta(seconds=60):
        db.execute(text("UPDATE app_devices SET last_seen_at = NOW() WHERE id = :id"), {"id": dev["id"]})
        db.commit()
    return dev


def revoke_device(db: Session, device_id: int, mobile: Optional[str] = None) -> bool:
    sql = "UPDATE app_devices SET revoked_at = NOW() WHERE id = :id AND revoked_at IS NULL"
    params: Dict[str, Any] = {"id": device_id}
    if mobile:
        sql += " AND mobile = :m"
        params["m"] = mobile
    res = db.execute(text(sql), params)
    db.commit()
    return bool(res.rowcount)


def list_devices(db: Session, mobile: str) -> list:
    rows = db.execute(text(
        "SELECT id, label, created_at, last_seen_at FROM app_devices "
        "WHERE mobile = :m AND revoked_at IS NULL ORDER BY last_seen_at DESC"
    ), {"m": mobile}).mappings().all()
    return [dict(r) for r in rows]


def last_seen(db: Session, mobile: str) -> Optional[datetime]:
    return db.execute(text(
        "SELECT MAX(last_seen_at) FROM app_devices WHERE mobile = :m AND revoked_at IS NULL"
    ), {"m": mobile}).scalar()


# ── threads ──────────────────────────────────────────────────────────────────

def link_customer(db: Session, mobile: str) -> dict:
    """The buyer can exist in customer, offline_customer or both — the mobile is
    the only join key, so look in both and keep both ids."""
    c = db.execute(text(
        "SELECT customer_id, name FROM customer WHERE mobile = :m LIMIT 1"
    ), {"m": mobile}).mappings().first()
    o = db.execute(text(
        "SELECT customer_id, name FROM offline_customer WHERE mobile = :m LIMIT 1"
    ), {"m": mobile}).mappings().first()
    return {
        "customer_id": c["customer_id"] if c else None,
        "offline_customer_id": o["customer_id"] if o else None,
        "name": ((c and c["name"]) or (o and o["name"]) or "").strip(),
    }


def ensure_threads(db: Session, mobile: str, name: str = "") -> Dict[str, int]:
    """Both sessions for *mobile*, created on first login. Returns kind -> id."""
    ensure_schema(db)
    link = link_customer(db, mobile)
    display = (name or link["name"] or "").strip()[:255]
    out: Dict[str, int] = {}
    for kind, channel in KINDS.items():
        phone = thread_phone(kind, mobile)
        # INSERT IGNORE: two devices logging in at once must not 500 on the UNIQUE key.
        # Staff starts AI-first (the bot answers until staff take over, as on
        # WhatsApp); MD is the super admin's own line, so always human.
        db.execute(text(
            "INSERT IGNORE INTO chat_sessions "
            "(phone_number, wa_contact_name, status, channel, is_human, lead_source, "
            " customer_id, offline_customer_id, created_at, updated_at) "
            "VALUES (:ph, :n, 'active', :ch, :human, 'app', :cid, :oid, NOW(), NOW())"
        ), {"ph": phone, "n": display, "ch": channel, "human": 1 if kind == "md" else 0,
            "cid": link["customer_id"], "oid": link["offline_customer_id"]})
        db.execute(text(
            "UPDATE chat_sessions SET customer_id = :cid, offline_customer_id = :oid, "
            "wa_contact_name = COALESCE(NULLIF(:n, ''), wa_contact_name) WHERE phone_number = :ph"
        ), {"ph": phone, "n": display, "cid": link["customer_id"], "oid": link["offline_customer_id"]})
        out[kind] = int(db.execute(text(
            "SELECT id FROM chat_sessions WHERE phone_number = :ph"
        ), {"ph": phone}).scalar())
    db.commit()
    return out


def set_name(db: Session, mobile: str, name: str) -> None:
    name = (name or "").strip()[:255]
    if not name:
        return
    db.execute(text(
        "UPDATE chat_sessions SET wa_contact_name = :n, updated_at = NOW() "
        "WHERE phone_number IN (:a, :b)"
    ), {"n": name, "a": thread_phone("md", mobile), "b": thread_phone("staff", mobile)})
    db.commit()


def thread_summaries(db: Session, mobile: str) -> list:
    rows = db.execute(text(
        """
        SELECT cs.id, cs.phone_number, cs.last_message, cs.last_message_at,
               cs.typing_by, cs.typing_until,
               (SELECT COUNT(*) FROM chat_messages cm
                 WHERE cm.session_id = cs.id AND cm.sender IN ('ai','system')
                   AND COALESCE(cm.status,'sent') <> 'read') AS unread
        FROM chat_sessions cs WHERE cs.phone_number IN (:a, :b)
        """
    ), {"a": thread_phone("md", mobile), "b": thread_phone("staff", mobile)}).mappings().all()
    now = datetime.now()
    out = []
    for r in rows:
        out.append({
            "kind": kind_of_phone(r["phone_number"]),
            "session_id": r["id"],
            "last_message": r["last_message"],
            "last_message_at": r["last_message_at"],
            "unread": int(r["unread"] or 0),
            "typing": r["typing_by"] == "agent" and bool(r["typing_until"] and r["typing_until"] > now),
        })
    out.sort(key=lambda t: 0 if t["kind"] == "md" else 1)
    return out


def session_id_for(db: Session, mobile: str, kind: str) -> int:
    if kind not in KINDS:
        raise KeyError(kind)
    sid = db.execute(text("SELECT id FROM chat_sessions WHERE phone_number = :ph"),
                     {"ph": thread_phone(kind, mobile)}).scalar()
    if not sid:
        sid = ensure_threads(db, mobile)[kind]
    return int(sid)


def touch(db: Session, session_id: int) -> None:
    """Bump updated_at — the sync fingerprint's change signal for edits, reads,
    reactions and typing (new messages already bump it via save_message)."""
    db.execute(text("UPDATE chat_sessions SET updated_at = NOW() WHERE id = :sid"), {"sid": session_id})
    db.commit()


# ── messages ─────────────────────────────────────────────────────────────────

def serialize(row: Any) -> dict:
    m = dict(row)
    meta = _meta(m.get("meta"))
    # The bot stores product photos as image_url and UPI QRs as qr_url; read
    # them the way the dashboard's renderer does.
    media_url = meta.get("media_url") or meta.get("image_url") or meta.get("qr_url") or meta.get("file_url")
    mtype = meta.get("media_type") or meta.get("kind") or ("image" if (meta.get("image_url") or meta.get("qr_url")) else "text")
    return {
        "id": m["id"],
        "client_id": m.get("wa_message_id"),
        "from": "me" if m["sender"] == "user" else ("system" if m["sender"] == "system" else "them"),
        "text": m.get("message") or "",
        "status": m.get("status") or "sent",
        "ts": m.get("timestamp"),
        "agent": meta.get("agent_name") or None,
        "type": mtype,
        "media_url": media_url,
        "file_name": meta.get("file_name"),
        "file_size": meta.get("file_size"),
        "mime": meta.get("mime_type"),
        "duration": meta.get("duration"),
        "location": meta.get("location"),
        "contact": meta.get("contact"),
        "reply_to": meta.get("reply_to"),
        "reactions": meta.get("reactions") or {},
        "edited": bool(meta.get("edited_at")),
        "deleted": bool(meta.get("deleted")),
        "starred": bool(meta.get("starred")),
        "product": meta.get("product") if isinstance(meta.get("product"), dict) else None,
    }


def list_messages(db: Session, session_id: int, before_id: Optional[int] = None, limit: int = 60) -> list:
    params: Dict[str, Any] = {"sid": session_id, "lim": max(1, min(int(limit), 200))}
    cursor = ""
    if before_id:
        cursor = "AND id < :bid"
        params["bid"] = before_id
    rows = db.execute(text(f"""
        SELECT * FROM (
            SELECT id, wa_message_id, sender, message, meta, status, timestamp
            FROM chat_messages WHERE session_id = :sid {cursor}
            ORDER BY id DESC LIMIT :lim
        ) t ORDER BY id ASC
    """), params).mappings().all()
    return [serialize(r) for r in rows]


def mark_read(db: Session, session_id: int, by: str) -> int:
    """by='customer' reads staff messages; by='agent' reads the customer's."""
    senders = "('ai','system')" if by == "customer" else "('user')"
    res = db.execute(text(
        f"UPDATE chat_messages SET status = 'read' WHERE session_id = :sid "
        f"AND sender IN {senders} AND COALESCE(status,'sent') <> 'read'"
    ), {"sid": session_id})
    db.commit()
    if res.rowcount:
        touch(db, session_id)
    return res.rowcount


def mark_delivered(db: Session, session_ids: list) -> None:
    if not session_ids:
        return
    ids = ",".join(str(int(i)) for i in session_ids)
    res = db.execute(text(
        f"UPDATE chat_messages SET status = 'delivered' WHERE session_id IN ({ids}) "
        f"AND sender IN ('ai','system') AND (status IS NULL OR status = 'sent')"
    ))
    db.commit()
    if res.rowcount:
        db.execute(text(f"UPDATE chat_sessions SET updated_at = NOW() WHERE id IN ({ids})"))
        db.commit()


def existing_by_client_id(db: Session, session_id: int, client_id: str) -> Optional[dict]:
    if not client_id:
        return None
    row = db.execute(text(
        "SELECT id, wa_message_id, sender, message, meta, status, timestamp FROM chat_messages "
        "WHERE session_id = :sid AND wa_message_id = :cid LIMIT 1"
    ), {"sid": session_id, "cid": client_id}).mappings().first()
    return serialize(row) if row else None


def _own_message(db: Session, mobile: str, message_id: int, sender: Optional[str] = None) -> dict:
    row = db.execute(text(
        "SELECT cm.id, cm.session_id, cm.sender, cm.message, cm.meta, cm.timestamp "
        "FROM chat_messages cm JOIN chat_sessions cs ON cs.id = cm.session_id "
        "WHERE cm.id = :id AND cs.phone_number IN (:a, :b)"
    ), {"id": message_id, "a": thread_phone("md", mobile), "b": thread_phone("staff", mobile)}).mappings().first()
    if not row or (sender and row["sender"] != sender):
        raise KeyError("message not found")
    return dict(row)


def _write_meta(db: Session, message_id: int, meta: dict, message: Optional[str] = None) -> None:
    if message is None:
        db.execute(text("UPDATE chat_messages SET meta = :meta WHERE id = :id"),
                   {"meta": json.dumps(meta), "id": message_id})
    else:
        db.execute(text("UPDATE chat_messages SET meta = :meta, message = :msg WHERE id = :id"),
                   {"meta": json.dumps(meta), "msg": message, "id": message_id})
    db.commit()


def edit_message(db: Session, mobile: str, message_id: int, new_text: str) -> dict:
    row = _own_message(db, mobile, message_id, sender="user")
    meta = _meta(row["meta"])
    if meta.get("deleted"):
        raise ValueError("Message was deleted")
    if row["timestamp"] < datetime.now() - timedelta(minutes=EDIT_WINDOW_MINUTES):
        raise ValueError("Messages can only be edited for 15 minutes")
    new_text = (new_text or "").strip()
    if not new_text:
        raise ValueError("Message cannot be empty")
    meta["edited_at"] = datetime.now().isoformat(timespec="seconds")
    _write_meta(db, message_id, meta, new_text)
    touch(db, row["session_id"])
    return {"id": message_id}


def delete_message(db: Session, mobile: str, message_id: int) -> dict:
    row = _own_message(db, mobile, message_id, sender="user")
    meta = _meta(row["meta"])
    # Delete for everyone: the media is unlinked from the row, the text replaced
    # with the same placeholder WhatsApp shows (the inbox renders message text).
    for k in ("media_url", "download_url", "media_type", "file_name", "location", "contact", "reply_to"):
        meta.pop(k, None)
    meta["deleted"] = True
    _write_meta(db, message_id, meta, "🚫 This message was deleted")
    # If it was the newest message, the chat-list preview must not keep showing it.
    db.execute(text(
        "UPDATE chat_sessions SET last_message = '🚫 This message was deleted' WHERE id = :sid "
        "AND NOT EXISTS (SELECT 1 FROM chat_messages WHERE session_id = :sid AND id > :mid)"
    ), {"sid": row["session_id"], "mid": message_id})
    db.commit()
    touch(db, row["session_id"])
    return {"id": message_id}


def react(db: Session, mobile: str, message_id: int, emoji: str, side: str = "customer") -> dict:
    row = _own_message(db, mobile, message_id)
    meta = _meta(row["meta"])
    reactions = meta.get("reactions") or {}
    emoji = (emoji or "").strip()[:16]
    if emoji and reactions.get(side) != emoji:
        reactions[side] = emoji
    else:
        reactions.pop(side, None)  # same emoji again = remove, as in WhatsApp
    meta["reactions"] = reactions
    _write_meta(db, message_id, meta)
    touch(db, row["session_id"])
    return {"id": message_id, "reactions": reactions}


def toggle_star(db: Session, mobile: str, message_id: int) -> dict:
    row = _own_message(db, mobile, message_id)
    meta = _meta(row["meta"])
    meta["starred"] = not meta.get("starred")
    _write_meta(db, message_id, meta)
    return {"id": message_id, "starred": meta["starred"]}


def reply_meta(db: Session, session_id: int, reply_to_id: Optional[int]) -> Optional[dict]:
    if not reply_to_id:
        return None
    row = db.execute(text(
        "SELECT id, sender, message, meta, wa_message_id FROM chat_messages WHERE id = :id AND session_id = :sid"
    ), {"id": reply_to_id, "sid": session_id}).mappings().first()
    if not row:
        return None
    meta = _meta(row["meta"])
    snippet = (row["message"] or "").strip()
    if meta.get("media_type") and (not snippet or snippet.startswith("[")):
        snippet = {"image": "📷 Photo", "video": "🎥 Video", "audio": "🎤 Voice message",
                   "document": "📄 Document"}.get(meta["media_type"], "Media")
    # The inbox's quote renderer reads {wa_id, text, sender}; the app reads {id}.
    return {"id": row["id"], "wa_id": row["wa_message_id"], "text": snippet[:400], "sender": row["sender"]}


def set_typing(db: Session, session_id: int, who: str) -> None:
    db.execute(text(
        "UPDATE chat_sessions SET typing_by = :w, typing_until = NOW() + INTERVAL :s SECOND, "
        "updated_at = NOW() WHERE id = :sid"
    ), {"w": who, "s": TYPING_SECONDS, "sid": session_id})
    db.commit()


def fingerprint(db: Session, session_ids: list) -> str:
    """Changes whenever anything a customer could see changes: a new message
    (MAX id), a status/meta/text change in recent history (CRC), or a session
    bump (updated_at, typing). Cheap: session_id is indexed, LIMIT 200."""
    if not session_ids:
        return ""
    ids = ",".join(str(int(i)) for i in session_ids)
    row = db.execute(text(f"""
        SELECT
          (SELECT GROUP_CONCAT(CONCAT(id, ':', updated_at, ':', COALESCE(typing_until, '')) ORDER BY id)
             FROM chat_sessions WHERE id IN ({ids})) AS s,
          (SELECT CONCAT(COALESCE(MAX(id), 0), ':', COALESCE(BIT_XOR(CRC32(CONCAT(
                     id, COALESCE(status, ''), COALESCE(meta, ''), COALESCE(message, '')))), 0))
             FROM (SELECT id, status, meta, message FROM chat_messages
                   WHERE session_id IN ({ids}) ORDER BY id DESC LIMIT 200) recent) AS m
    """)).mappings().first()
    return _sha(f"{row['s']}|{row['m']}")[:16]


# ── brand (super admin settings) ─────────────────────────────────────────────

def get_brand(db: Session) -> dict:
    ensure_schema(db)
    rows = dict(db.execute(text("SELECT k, v FROM app_settings WHERE k LIKE 'brand_%'")).all())
    return {
        "name": (rows.get("brand_name") or "").strip() or "Chat",
        "logo_url": rows.get("brand_logo_url") or "",
        "icon_192": rows.get("brand_icon_192") or "",
        "icon_512": rows.get("brand_icon_512") or "",
        "md_label": (rows.get("brand_md_label") or "").strip() or "MD",
        "staff_label": (rows.get("brand_staff_label") or "").strip() or "Staff",
        "md_photo": rows.get("brand_md_photo") or "",
        "staff_photo": rows.get("brand_staff_photo") or "",
    }


def save_brand(db: Session, values: Dict[str, Optional[str]]) -> dict:
    ensure_schema(db)
    for k, v in values.items():
        if v is None:
            continue
        db.execute(text(
            "INSERT INTO app_settings (k, v) VALUES (:k, :v) ON DUPLICATE KEY UPDATE v = VALUES(v)"
        ), {"k": f"brand_{k}", "v": v})
    db.commit()
    return get_brand(db)


def otp_echo_enabled() -> bool:
    """Local testing only: return the code in the API response. Refuses to turn
    on unless the WhatsApp credentials are absent, so it can never be live."""
    return os.getenv("APP_OTP_ECHO") == "1" and not os.getenv("WHATSAPP_ACCESS_TOKEN")
