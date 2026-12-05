"""
services/mail_store.py
──────────────────────
MySQL half of the Inbox mail client: everything Gmail does that IMAP cannot.

  mail_settings       shared mailbox settings (signature, undo seconds, vacation…)
  mail_outbox         every send: held N seconds for Undo, or until a scheduled time
  mail_snoozes        snoozed messages and when they come back
  mail_contacts       autocomplete for To/Cc/Bcc
  mail_label_prefs    label colour + show/hide (Gmail's colours aren't on IMAP)
  mail_filters        Gmail-style filters, applied by the automation loop
  mail_blocked        blocked senders → straight to Spam
  mail_muted          muted conversations → new replies skip the Inbox
  mail_vacation_log   who already got the vacation auto-reply (once per 4 days)

Schema is in backend/migrations/2026-12-05_inbox.sql too; ensure_tables() makes
it idempotently so a deploy works without running that file by hand.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text

from database import SessionLocal

logger = logging.getLogger(__name__)

DDL = [
    """CREATE TABLE IF NOT EXISTS mail_settings (
      k           VARCHAR(64)  NOT NULL PRIMARY KEY,
      v           MEDIUMTEXT   NULL,
      updated_by  VARCHAR(191) NULL,
      updated_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_outbox (
      id          BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
      status      VARCHAR(12)  NOT NULL DEFAULT 'queued',
      send_at     DATETIME     NOT NULL,
      scheduled   TINYINT(1)   NOT NULL DEFAULT 0,
      raw         LONGBLOB     NOT NULL,
      subject     VARCHAR(500) NULL,
      to_summary  VARCHAR(1000) NULL,
      draft_uid   BIGINT       NULL,
      attempts    INT          NOT NULL DEFAULT 0,
      error       TEXT         NULL,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      sent_at     DATETIME     NULL,
      KEY idx_due (status, send_at)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_snoozes (
      msgid        VARCHAR(32)  NOT NULL PRIMARY KEY,
      thread_id    VARCHAR(32)  NULL,
      subject      VARCHAR(500) NULL,
      from_summary VARCHAR(300) NULL,
      source_label VARCHAR(255) NOT NULL DEFAULT 'INBOX',
      until        DATETIME     NOT NULL,
      status       VARCHAR(12)  NOT NULL DEFAULT 'snoozed',
      created_by   VARCHAR(191) NULL,
      created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
      KEY idx_due (status, until)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_contacts (
      email           VARCHAR(255) NOT NULL PRIMARY KEY,
      name            VARCHAR(255) NULL,
      times_contacted INT          NOT NULL DEFAULT 0,
      last_contacted  DATETIME     NULL,
      last_seen       DATETIME     NULL,
      KEY idx_name (name)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_label_prefs (
      label_id  VARCHAR(255) NOT NULL PRIMARY KEY,
      color     VARCHAR(16)  NULL,
      hidden    TINYINT(1)   NOT NULL DEFAULT 0
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_filters (
      id          INT          NOT NULL AUTO_INCREMENT PRIMARY KEY,
      criteria    TEXT         NOT NULL,
      actions     TEXT         NOT NULL,
      enabled     TINYINT(1)   NOT NULL DEFAULT 1,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_blocked (
      email       VARCHAR(255) NOT NULL PRIMARY KEY,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_muted (
      thread_id   VARCHAR(32)  NOT NULL PRIMARY KEY,
      subject     VARCHAR(500) NULL,
      created_by  VARCHAR(191) NULL,
      created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS mail_vacation_log (
      email       VARCHAR(255) NOT NULL PRIMARY KEY,
      replied_at  DATETIME     NOT NULL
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
        for ddl in DDL:
            db.execute(text(ddl))
        db.commit()
        _READY = True
    finally:
        if own:
            db.close()


# ── settings ─────────────────────────────────────────────────────────────────
DEFAULTS: Dict[str, Any] = {
    "conversation_view": True,
    "reading_pane": "none",        # none | right
    "density": "default",          # default | comfortable | compact
    "page_size": 50,
    "undo_seconds": 10,            # 5 | 10 | 20 | 30
    "images": "ask",               # ask | always
    "inbox_tabs": True,            # Primary / Promotions / Social / Updates / Forums
    "shortcuts": True,
    "signature_html": "",
    "signature_on_replies": True,
    "reply_default": "reply",      # reply | replyAll
    "vacation": {"enabled": False, "start": "", "end": "", "subject": "", "body_html": "",
                 "only_contacts": False},
}
_PUBLIC = set(DEFAULTS)


def _clean_setting(k: str, v: Any) -> Any:
    if k in ("conversation_view", "inbox_tabs", "shortcuts", "signature_on_replies"):
        return bool(v)
    if k == "reading_pane":
        return v if v in ("none", "right") else "none"
    if k == "density":
        return v if v in ("default", "comfortable", "compact") else "default"
    if k == "page_size":
        return v if v in (25, 50, 100) else 50
    if k == "undo_seconds":
        return v if v in (5, 10, 20, 30) else 10
    if k == "images":
        return v if v in ("ask", "always") else "ask"
    if k == "reply_default":
        return v if v in ("reply", "replyAll") else "reply"
    if k == "signature_html":
        return str(v or "")[:20000]
    if k == "vacation":
        v = v or {}
        return {"enabled": bool(v.get("enabled")), "start": str(v.get("start") or "")[:10],
                "end": str(v.get("end") or "")[:10], "subject": str(v.get("subject") or "")[:300],
                "body_html": str(v.get("body_html") or "")[:20000], "only_contacts": bool(v.get("only_contacts"))}
    raise ValueError(f"Unknown setting {k}")


def get_settings(db) -> Dict[str, Any]:
    ensure_tables(db)
    out = dict(DEFAULTS)
    for k, v in db.execute(text("SELECT k, v FROM mail_settings")).all():
        if k in _PUBLIC:
            try:
                out[k] = json.loads(v)
            except (TypeError, ValueError):
                pass
    return out


def save_settings(db, user: str, values: Dict[str, Any]) -> Dict[str, Any]:
    ensure_tables(db)
    for k, v in (values or {}).items():
        if k not in _PUBLIC:
            continue
        db.execute(text("INSERT INTO mail_settings (k, v, updated_by) VALUES (:k, :v, :u) "
                        "ON DUPLICATE KEY UPDATE v=VALUES(v), updated_by=VALUES(updated_by)"),
                   {"k": k, "v": json.dumps(_clean_setting(k, v)), "u": user})
    db.commit()
    return get_settings(db)


def get_state(db, k: str, default=None):
    ensure_tables(db)
    v = db.execute(text("SELECT v FROM mail_settings WHERE k=:k"), {"k": f"_{k}"}).scalar()
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


def set_state(db, k: str, value) -> None:
    db.execute(text("INSERT INTO mail_settings (k, v) VALUES (:k, :v) ON DUPLICATE KEY UPDATE v=VALUES(v)"),
               {"k": f"_{k}", "v": json.dumps(value)})
    db.commit()


# ── outbox (undo send + scheduled send) ──────────────────────────────────────
# Times are stored relative to MySQL's own NOW() (delay in seconds), so a
# timezone difference between the app server and the DB can't shift a send.
def queue_send(db, user: str, raw: bytes, subject: str, to_summary: str,
               delay_seconds: int, scheduled: bool, draft_uid: Optional[int]) -> int:
    ensure_tables(db)
    res = db.execute(text(
        "INSERT INTO mail_outbox (status, send_at, scheduled, raw, subject, to_summary, draft_uid, created_by) "
        "VALUES ('queued', DATE_ADD(NOW(), INTERVAL :s SECOND), :sch, :raw, :sub, :to, :d, :u)"),
        {"s": max(0, int(delay_seconds)), "sch": 1 if scheduled else 0, "raw": raw, "sub": (subject or "")[:500],
         "to": (to_summary or "")[:1000], "d": draft_uid, "u": user})
    db.commit()
    return int(res.lastrowid)


def cancel_send(db, outbox_id: int) -> Optional[tuple]:
    """Undo / cancel: only wins while the row is still queued. Returns the raw
    message so the caller can turn it back into a draft."""
    ensure_tables(db)
    res = db.execute(text("UPDATE mail_outbox SET status='cancelled' WHERE id=:id AND status='queued'"),
                     {"id": int(outbox_id)})
    db.commit()
    if res.rowcount != 1:
        return None
    row = db.execute(text("SELECT raw, draft_uid FROM mail_outbox WHERE id=:id"), {"id": int(outbox_id)}).first()
    return (bytes(row[0] or b""), row[1]) if row else None


def outbox_status(db, outbox_id: int) -> Optional[dict]:
    ensure_tables(db)
    r = db.execute(text("SELECT id, status, error, TIMESTAMPDIFF(SECOND, NOW(), send_at) AS seconds_left "
                        "FROM mail_outbox WHERE id=:id"),
                   {"id": int(outbox_id)}).mappings().first()
    return _row(r) if r else None


def list_scheduled(db) -> List[dict]:
    ensure_tables(db)
    rows = db.execute(text(
        "SELECT id, status, TIMESTAMPDIFF(SECOND, NOW(), send_at) AS seconds_left, subject, to_summary, "
        "error, created_by FROM mail_outbox "
        "WHERE scheduled=1 AND status IN ('queued','failed') ORDER BY send_at")).mappings().all()
    return [_row(r) for r in rows]


def reschedule(db, outbox_id: int, delay_seconds: int) -> bool:
    res = db.execute(text("UPDATE mail_outbox SET send_at=DATE_ADD(NOW(), INTERVAL :s SECOND), status='queued', "
                          "error=NULL WHERE id=:id AND status IN ('queued','failed')"),
                     {"id": int(outbox_id), "s": max(0, int(delay_seconds))})
    db.commit()
    return res.rowcount == 1


def claim_due(db, limit: int = 10) -> List[dict]:
    """Rows to send now. The conditional UPDATE is the claim, so two workers
    never send the same message twice."""
    ensure_tables(db)
    ids = [r[0] for r in db.execute(text(
        "SELECT id FROM mail_outbox WHERE status='queued' AND send_at <= NOW() ORDER BY send_at LIMIT :n"),
        {"n": limit}).all()]
    out = []
    for i in ids:
        res = db.execute(text("UPDATE mail_outbox SET status='sending', attempts=attempts+1 "
                              "WHERE id=:id AND status='queued'"), {"id": i})
        db.commit()
        if res.rowcount == 1:
            out.append(dict(db.execute(text("SELECT id, raw, draft_uid, attempts FROM mail_outbox WHERE id=:id"),
                                       {"id": i}).mappings().first()))
    return out


def mark_sent(db, outbox_id: int, error: str = "", retry: bool = False) -> None:
    if not error:
        db.execute(text("UPDATE mail_outbox SET status='sent', sent_at=NOW(), raw='' WHERE id=:id"), {"id": outbox_id})
    elif retry:
        db.execute(text("UPDATE mail_outbox SET status='queued', send_at=DATE_ADD(NOW(), INTERVAL 1 MINUTE), "
                        "error=:e WHERE id=:id"), {"id": outbox_id, "e": error[:2000]})
    else:
        db.execute(text("UPDATE mail_outbox SET status='failed', error=:e WHERE id=:id"),
                   {"id": outbox_id, "e": error[:2000]})
    db.commit()


def requeue_stuck(db) -> None:
    """A worker that died mid-send leaves 'sending' rows; after 10 min they are
    failed (not retried — the send may have gone out) so a human can look."""
    db.execute(text("UPDATE mail_outbox SET status='failed', error='Interrupted while sending — check Sent before retrying' "
                    "WHERE status='sending' AND send_at < DATE_SUB(NOW(), INTERVAL 10 MINUTE)"))
    db.commit()


# ── snoozes ──────────────────────────────────────────────────────────────────
def add_snoozes(db, user: str, rows: List[dict], delay_seconds: int) -> None:
    ensure_tables(db)
    for r in rows:
        db.execute(text(
            "INSERT INTO mail_snoozes (msgid, thread_id, subject, from_summary, source_label, until, status, created_by) "
            "VALUES (:m, :t, :s, :f, :src, DATE_ADD(NOW(), INTERVAL :d SECOND), 'snoozed', :u) ON DUPLICATE KEY UPDATE "
            "until=VALUES(until), status='snoozed', source_label=VALUES(source_label)"),
            {"m": r["msgid"], "t": r.get("thread_id"), "s": (r.get("subject") or "")[:500],
             "f": (r.get("from") or "")[:300], "src": r.get("source") or "INBOX", "d": max(60, int(delay_seconds)),
             "u": user})
    db.commit()


def snooze_map(db, msgids: Iterable[str]) -> Dict[str, str]:
    ids = [m for m in msgids if m]
    if not ids:
        return {}
    ensure_tables(db)
    params = {f"m{i}": m for i, m in enumerate(ids)}
    rows = db.execute(text(f"SELECT msgid, TIMESTAMPDIFF(SECOND, NOW(), until) FROM mail_snoozes "
                           f"WHERE status='snoozed' AND msgid IN ({','.join(':' + k for k in params)})"), params).all()
    return {r[0]: int(r[1]) for r in rows}  # seconds until it comes back


def due_snoozes(db) -> List[dict]:
    ensure_tables(db)
    return [dict(r) for r in db.execute(text(
        "SELECT msgid, source_label FROM mail_snoozes WHERE status='snoozed' AND until <= NOW() LIMIT 200")).mappings()]


def end_snoozes(db, msgids: List[str], status: str = "done") -> None:
    for m in msgids:
        db.execute(text("UPDATE mail_snoozes SET status=:s WHERE msgid=:m"), {"m": m, "s": status})
    db.commit()


# ── contacts ─────────────────────────────────────────────────────────────────
_EMAIL = re.compile(r"^[^@\s<>\"]+@[^@\s<>\"]+\.[^@\s<>\"]+$")


def seen_contacts(db, people: Iterable[dict], contacted: bool = False) -> None:
    ensure_tables(db)
    col = "last_contacted" if contacted else "last_seen"
    inc = ", times_contacted = times_contacted + 1" if contacted else ""
    done = set()
    for p in people:
        e = (p.get("email") or "").strip().lower()
        if not _EMAIL.match(e) or e in done:
            continue
        done.add(e)
        db.execute(text(
            f"INSERT INTO mail_contacts (email, name, {col}, times_contacted) VALUES (:e, :n, NOW(), :t) "
            f"ON DUPLICATE KEY UPDATE name = COALESCE(NULLIF(VALUES(name), ''), name), {col} = NOW(){inc}"),
            {"e": e[:255], "n": (p.get("name") or "")[:255], "t": 1 if contacted else 0})
    db.commit()


def search_contacts(db, q: str, limit: int = 8) -> List[dict]:
    ensure_tables(db)
    q = (q or "").strip()
    if not q:
        return []
    rows = db.execute(text(
        "SELECT email, name FROM mail_contacts WHERE email LIKE :p OR name LIKE :p OR name LIKE :w "
        "ORDER BY times_contacted DESC, COALESCE(last_contacted, last_seen) DESC LIMIT :n"),
        {"p": f"{q}%", "w": f"% {q}%", "n": limit}).mappings().all()
    return [dict(r) for r in rows]


def is_contact(db, email_addr: str) -> bool:
    return bool(db.execute(text("SELECT 1 FROM mail_contacts WHERE email=:e AND times_contacted > 0"),
                           {"e": (email_addr or "").lower()}).scalar())


# ── labels / filters / blocked / muted ───────────────────────────────────────
LABEL_COLORS = ["#fb4c2f", "#ffad47", "#fad165", "#16a766", "#43d692", "#4a86e8", "#a479e2", "#f691b3",
                "#2da2bb", "#b99aff", "#999999", "#000000"]


def label_prefs(db) -> Dict[str, dict]:
    ensure_tables(db)
    return {r["label_id"]: {"color": r["color"], "hidden": bool(r["hidden"])}
            for r in db.execute(text("SELECT label_id, color, hidden FROM mail_label_prefs")).mappings()}


def set_label_pref(db, label_id: str, color: Optional[str] = None, hidden: Optional[bool] = None) -> None:
    ensure_tables(db)
    if color is not None and color not in LABEL_COLORS and color != "":
        raise ValueError("Pick one of the label colours")
    cur = label_prefs(db).get(label_id, {"color": None, "hidden": False})
    db.execute(text("INSERT INTO mail_label_prefs (label_id, color, hidden) VALUES (:l, :c, :h) "
                    "ON DUPLICATE KEY UPDATE color=VALUES(color), hidden=VALUES(hidden)"),
               {"l": label_id, "c": (color if color is not None else cur["color"]) or None,
                "h": 1 if (hidden if hidden is not None else cur["hidden"]) else 0})
    db.commit()


def rename_label_pref(db, old: str, new: str) -> None:
    db.execute(text("UPDATE mail_label_prefs SET label_id=:n WHERE label_id=:o"), {"o": old, "n": new})
    db.commit()


FILTER_CRITERIA = ("from", "to", "subject", "has_words", "doesnt_have", "has_attachment")
FILTER_ACTIONS = ("skip_inbox", "mark_read", "star", "label", "important", "not_important",
                  "never_spam", "delete", "forward_to")


def filter_query(criteria: dict) -> str:
    """Gmail search string for a filter's criteria — the same syntax Gmail uses."""
    def term(v: str) -> str:
        v = str(v).strip()
        return f"({v})" if " " in v and not (v.startswith("(") or v.startswith('"')) else v
    parts = []
    if criteria.get("from"):
        parts.append(f"from:{term(criteria['from'])}")
    if criteria.get("to"):
        parts.append(f"to:{term(criteria['to'])}")
    if criteria.get("subject"):
        parts.append(f"subject:{term(criteria['subject'])}")
    if criteria.get("has_words"):
        parts.append(str(criteria["has_words"]).strip())
    if criteria.get("doesnt_have"):
        parts.append(f"-{term(criteria['doesnt_have'])}")
    if criteria.get("has_attachment"):
        parts.append("has:attachment")
    return " ".join(parts)


def _clean_filter(criteria: dict, actions: dict) -> tuple:
    c = {k: (bool(criteria.get(k)) if k == "has_attachment" else str(criteria.get(k) or "").strip()[:500])
         for k in FILTER_CRITERIA}
    if not filter_query(c):
        raise ValueError("Give the filter at least one condition")
    a = {}
    for k in FILTER_ACTIONS:
        v = (actions or {}).get(k)
        if k in ("label", "forward_to"):
            if v:
                a[k] = str(v).strip()[:255]
        elif v:
            a[k] = True
    if a.get("forward_to") and not _EMAIL.match(a["forward_to"]):
        raise ValueError("Forward address is not a valid email")
    if not a:
        raise ValueError("Choose at least one action")
    return c, a


def list_filters(db) -> List[dict]:
    ensure_tables(db)
    out = []
    for r in db.execute(text("SELECT id, criteria, actions, enabled FROM mail_filters ORDER BY id")).mappings():
        c, a = json.loads(r["criteria"]), json.loads(r["actions"])
        out.append({"id": r["id"], "criteria": c, "actions": a, "enabled": bool(r["enabled"]),
                    "query": filter_query(c)})
    return out


def save_filter(db, user: str, criteria: dict, actions: dict, filter_id: Optional[int] = None) -> dict:
    ensure_tables(db)
    c, a = _clean_filter(criteria, actions)
    if filter_id:
        db.execute(text("UPDATE mail_filters SET criteria=:c, actions=:a WHERE id=:id"),
                   {"c": json.dumps(c), "a": json.dumps(a), "id": int(filter_id)})
        fid = int(filter_id)
    else:
        fid = int(db.execute(text("INSERT INTO mail_filters (criteria, actions, created_by) VALUES (:c, :a, :u)"),
                             {"c": json.dumps(c), "a": json.dumps(a), "u": user}).lastrowid)
    db.commit()
    return {"id": fid, "criteria": c, "actions": a, "query": filter_query(c), "enabled": True}


def delete_filter(db, filter_id: int) -> None:
    db.execute(text("DELETE FROM mail_filters WHERE id=:id"), {"id": int(filter_id)})
    db.commit()


def list_blocked(db) -> List[str]:
    ensure_tables(db)
    return [r[0] for r in db.execute(text("SELECT email FROM mail_blocked ORDER BY email")).all()]


def block(db, user: str, addr: str) -> None:
    ensure_tables(db)
    addr = (addr or "").strip().lower()
    if not _EMAIL.match(addr):
        raise ValueError("Not a valid email address")
    db.execute(text("INSERT IGNORE INTO mail_blocked (email, created_by) VALUES (:e, :u)"), {"e": addr, "u": user})
    db.commit()


def unblock(db, addr: str) -> None:
    db.execute(text("DELETE FROM mail_blocked WHERE email=:e"), {"e": (addr or "").strip().lower()})
    db.commit()


def mute(db, user: str, thread_id: str, subject: str) -> None:
    ensure_tables(db)
    db.execute(text("INSERT IGNORE INTO mail_muted (thread_id, subject, created_by) VALUES (:t, :s, :u)"),
               {"t": str(thread_id), "s": (subject or "")[:500], "u": user})
    db.commit()


def unmute(db, thread_id: str) -> None:
    db.execute(text("DELETE FROM mail_muted WHERE thread_id=:t"), {"t": str(thread_id)})
    db.commit()


def muted_ids(db) -> set:
    ensure_tables(db)
    return {r[0] for r in db.execute(text("SELECT thread_id FROM mail_muted")).all()}


def vacation_should_reply(db, addr: str) -> bool:
    """Gmail replies at most once every 4 days per sender."""
    r = db.execute(text("SELECT replied_at FROM mail_vacation_log WHERE email=:e"), {"e": addr.lower()}).scalar()
    return not r or r < datetime.now() - timedelta(days=4)


def vacation_mark(db, addr: str) -> None:
    db.execute(text("INSERT INTO mail_vacation_log (email, replied_at) VALUES (:e, NOW()) "
                    "ON DUPLICATE KEY UPDATE replied_at=NOW()"), {"e": addr.lower()[:255]})
    db.commit()


def _row(r) -> dict:
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


if __name__ == "__main__":
    # Pure self-check (no DB): python -m services.mail_store
    assert filter_query({"from": "alerts@bank.com", "subject": "OTP code", "has_attachment": True}) == \
        "from:alerts@bank.com subject:(OTP code) has:attachment"
    assert filter_query({"doesnt_have": "unsubscribe"}) == "-unsubscribe"
    c, a = _clean_filter({"from": "x@y.com"}, {"label": "Leads", "skip_inbox": 1, "bogus": 1})
    assert a == {"label": "Leads", "skip_inbox": True} and c["from"] == "x@y.com"
    for bad in (({}, {"star": 1}), ({"from": "a@b.com"}, {}), ({"from": "a@b.com"}, {"forward_to": "nope"})):
        try:
            _clean_filter(*bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    assert _clean_setting("undo_seconds", 7) == 10 and _clean_setting("reading_pane", "right") == "right"
    assert _clean_setting("vacation", {"enabled": 1, "subject": "Away"})["enabled"] is True
    print("mail_store self-check OK")
