"""
services/review_requests.py
───────────────────────────
Sends mtm-store's post-delivery product review requests on WhatsApp.

mtm-store owns the tables and decides WHO is asked and WHEN: it queues one
`review_requests` row per order (channel='whatsapp', status='queued') once the
parcel should have arrived. FOL claims each row, re-checks it, sends the
`review_request` template (en / hi) and writes the result back. The website sets
reviewed_at when the buyer submits; one reminder follows 4 days later if not.

Never touched: channel='email' rows (mtm-store's email script owns them).

Guards
  * Off unless REVIEW_REQUESTS_ENABLED=1 — it messages real customers on a
    marketing template.
  * Only orders created on/after REVIEW_REQUESTS_START (default 2026-11-17). The
    first queue holds ~139 older orders; those are marked skipped, not sent.
  * 10:00–19:00 IST only.
  * Both gunicorn workers run this loop, so every send is preceded by a
    conditional UPDATE and only rowcount == 1 sends (see gunicorn-scheduler-race).
  * A reply of STOP to a review message lands in review_opt_outs. It does NOT
    touch orders.send_whatsapp — order notices keep working.

All timestamps are naive IST, like `orders`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import text

from database import SessionLocal

logger = logging.getLogger(__name__)

TEMPLATE_NAME = "review_request"
REVIEW_BASE = "https://mtm-store.com/review/"
GOOGLE_REVIEW_LINK = "https://g.page/r/CS0v1Knm-JBvEB0/review"
BATCH = 20                     # per cycle; marketing sends are paced by Meta (131049)
POLL_SECONDS = 600

# Short on purpose: these go to shop owners in small towns, many of whom read
# WhatsApp in Hindi. One idea per line, no jargon, no reward, and the ask is for
# an honest rating either way (Google's review policy and IS 19000:2022 forbid
# asking only happy buyers).
TEMPLATE_SPECS: List[Dict[str, Any]] = [
    {
        "name": TEMPLATE_NAME,
        "language": "en",
        "category": "MARKETING",
        "body": (
            "Hello {{1}} 🙏\n"
            "Your {{2}} should have reached you.\n\n"
            "How is it working? Please give it 1 to 5 stars.\n"
            "Good or bad, tell us the truth. Your answer helps other shop owners "
            "buy the right device.\n\n"
            "Tap *Give Rating* below. It takes only 1 minute.\n\n"
            f"You can also rate our shop on Google: {GOOGLE_REVIEW_LINK}"
        ),
        "body_samples": ["Ramesh Kumar", "Mantra MFS110 L1 Fingerprint Scanner"],
        "footer": "Reply STOP if you do not want these messages",
        "buttons": [{"type": "url", "text": "Give Rating", "url": REVIEW_BASE + "{{1}}"}],
    },
    {
        "name": TEMPLATE_NAME,
        "language": "hi",
        "category": "MARKETING",
        "body": (
            "नमस्ते {{1}} 🙏\n"
            "आपका {{2}} आपको मिल गया होगा।\n\n"
            "यह कैसा चल रहा है? कृपया 1 से 5 स्टार दें।\n"
            "अच्छा हो या खराब, सच बताइए। आपकी राय से दूसरे दुकानदारों को सही "
            "डिवाइस खरीदने में मदद मिलती है।\n\n"
            "नीचे *रेटिंग दें* बटन दबाइए। सिर्फ 1 मिनट लगेगा।\n\n"
            f"Google पर हमारी दुकान को भी रेटिंग दे सकते हैं: {GOOGLE_REVIEW_LINK}"
        ),
        "body_samples": ["रमेश कुमार", "Mantra MFS110 L1 Fingerprint Scanner"],
        "footer": "ये मैसेज नहीं चाहिए तो STOP लिखें",
        "buttons": [{"type": "url", "text": "रेटिंग दें", "url": REVIEW_BASE + "{{1}}"}],
    },
]

# STOP, "band karo", "मत भेजो" and their obvious neighbours. Whole-message match
# only: "stop working" is a support question, not an opt-out.
OPT_OUT_RE = re.compile(
    r"^\s*(stop|unsubscribe|band\s*kar[oe]?|mat\s*bhej[oe]?|मत\s*भेजो|मत\s*भेजें|बंद\s*करो|बंद\s*करें|रोको)"
    r"[\s.!।🙏]*$",
    re.IGNORECASE,
)


def now_ist() -> datetime:
    return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)


def _enabled() -> bool:
    return os.getenv("REVIEW_REQUESTS_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def _start() -> datetime:
    return datetime.fromisoformat(os.getenv("REVIEW_REQUESTS_START", "2026-11-17"))


# ── editable flow settings (Dashboard → Reviews → Message flow) ─────────────
# FOL's own table; everything here is free text or a number. Template wording
# lives on Meta and is edited there (routes/review_moderation.py).

_SETTINGS_SQL = ("CREATE TABLE IF NOT EXISTS fol_review_flow ("
                 " k VARCHAR(64) NOT NULL PRIMARY KEY, v TEXT NULL, updated_at DATETIME NULL)")


def default_settings() -> Dict[str, str]:
    from services.chat_service import support_wa_line

    rd = "https://rdrecharge.com/product/rd-services-recharge-for-aadhaar-devices/"
    return {
        "send_start_hour": "10",
        "send_end_hour": "19",
        "reminder_days": "4",
        "support_en": f"{support_wa_line('en')}\n\n💳 RD Service recharge for Aadhaar devices: {rd}",
        "support_hi": f"{support_wa_line('hi')}\n\n💳 Aadhaar device ka RD Service recharge yahan karein: {rd}",
        "optout_en": "Okay, we will not send you rating messages again. Order updates will still come.",
        "optout_hi": "ठीक है, अब आपको रेटिंग के मैसेज नहीं भेजेंगे। ऑर्डर की जानकारी मिलती रहेगी।",
    }


def settings(db) -> Dict[str, str]:
    """Defaults overlaid with whatever staff saved. Never raises."""
    out = default_settings()
    try:
        db.execute(text(_SETTINGS_SQL))
        for k, v in db.execute(text("SELECT k, v FROM fol_review_flow")):
            if k in out and v not in (None, ""):
                out[k] = v
    except Exception:
        db.rollback()
        logger.warning("fol_review_flow unreadable; using defaults", exc_info=True)
    return out


def save_settings(db, values: Dict[str, Any]) -> Dict[str, str]:
    allowed = default_settings()
    for k, v in values.items():
        if k not in allowed:
            raise ValueError(f"unknown setting {k}")
        if k.endswith(("_hour", "_days")) and not str(v).strip().isdigit():
            raise ValueError(f"{k} must be a whole number")
    db.execute(text(_SETTINGS_SQL))
    for k, v in values.items():
        db.execute(text("REPLACE INTO fol_review_flow (k, v, updated_at) VALUES (:k, :v, :now)"),
                   {"k": k, "v": str(v).strip(), "now": now_ist()})
    db.commit()
    return settings(db)


def in_send_hours(now: datetime, cfg: Optional[Dict[str, str]] = None) -> bool:
    cfg = cfg or {"send_start_hour": "10", "send_end_hour": "19"}
    return int(cfg["send_start_hour"]) <= now.hour < int(cfg["send_end_hour"])


def reminder_after(cfg: Dict[str, str]) -> timedelta:
    return timedelta(days=max(1, int(cfg["reminder_days"])))


# ── SQL (module constants so tests execute the real statements) ──────────────

DUE_SQL = """
SELECT order_id FROM review_requests
WHERE status = 'queued' AND channel = 'whatsapp' AND scheduled_for <= :now
ORDER BY scheduled_for, order_id
LIMIT :lim
"""

CLAIM_SQL = """
UPDATE review_requests SET status = 'claimed', claimed_by = :worker, claimed_at = :now
WHERE order_id = :id AND status = 'queued' AND channel = 'whatsapp'
"""

# The reminder claim IS the "never more than one" guarantee: reminder_count goes
# 0 → 1 before the send, so a failed send still burns the only reminder.
DUE_REMINDERS_SQL = """
SELECT order_id FROM review_requests
WHERE status = 'sent' AND channel = 'whatsapp' AND reviewed_at IS NULL
  AND reminder_count = 0 AND last_sent_at < :cutoff
ORDER BY last_sent_at, order_id
LIMIT :lim
"""

CLAIM_REMINDER_SQL = """
UPDATE review_requests SET reminder_count = 1, last_sent_at = :now
WHERE order_id = :id AND status = 'sent' AND channel = 'whatsapp'
  AND reviewed_at IS NULL AND reminder_count = 0 AND last_sent_at < :cutoff
"""

ROW_SQL = """
SELECT rr.order_id, rr.phone, rr.customer_name, rr.products, rr.token, rr.reviewed_at,
       o.created_at AS order_created_at, o.send_whatsapp, o.order_status,
       (SELECT 1 FROM review_opt_outs x WHERE x.phone = rr.phone) AS opted_out
FROM review_requests rr
LEFT JOIN orders o ON o.order_id = rr.order_id
WHERE rr.order_id = :id
"""

OPT_OUT_SQL = "INSERT IGNORE INTO review_opt_outs (phone, created_at, source) VALUES (:phone, :now, 'whatsapp_stop')"


def claim(db, order_id: str, worker: str, now: datetime) -> bool:
    res = db.execute(text(CLAIM_SQL), {"id": order_id, "worker": worker, "now": now})
    db.commit()
    return res.rowcount == 1


def claim_reminder(db, order_id: str, now: datetime, after: timedelta = timedelta(days=4)) -> bool:
    res = db.execute(text(CLAIM_REMINDER_SQL), {"id": order_id, "now": now, "cutoff": now - after})
    db.commit()
    return res.rowcount == 1


def skip_reason(row: Dict[str, Any], start: datetime) -> str:
    """Why this request must not be sent, or "" to send it."""
    if not row.get("order_created_at"):
        return "order_not_found"
    created = row["order_created_at"]
    if not isinstance(created, datetime):
        created = datetime.fromisoformat(str(created))
    if created < start:
        return "before_activation"
    if str(row.get("send_whatsapp", 1)).strip().lower() in {"0", "false", "no", "off"}:
        return "send_whatsapp_off"
    if str(row.get("order_status") or "").strip().upper() == "REJECTED":
        return "order_rejected"
    if row.get("opted_out"):
        return "opted_out"
    if row.get("reviewed_at"):
        return "already_reviewed"
    return ""


def product_label(products: Any, limit: int = 60) -> str:
    """{{2}}: the first product, plus "and N more" when the order had several."""
    from services.abandoned_cart_poller import _wa_param

    items = json.loads(products) if isinstance(products, str) else (products or [])
    names = [str(p.get("name") or "").strip() for p in items if str(p.get("name") or "").strip()]
    if not names:
        return "order"
    extra = len(names) - 1
    suffix = f" and {extra} more" if extra else ""
    return _wa_param(names[0], limit - len(suffix)) + suffix


def scrub(detail: str, row: Dict[str, Any]) -> str:
    """Error text for the shared table: never the token or the full phone."""
    out = str(detail or "")
    for secret in (row.get("token"), row.get("phone")):
        if secret:
            out = out.replace(str(secret), "***")
    out = re.sub(r"\b(?:91)?[6-9]\d{9}\b", "***", out)
    return out[:500]


def pick_language(db, session_id: Optional[int]) -> str:
    """hi when the customer's last message reads as Hindi, else en."""
    from services.language import detect, reply_language

    if not session_id:
        return "en"
    last = db.execute(
        text("SELECT message FROM chat_messages WHERE session_id = :sid AND sender = 'user' "
             "ORDER BY id DESC LIMIT 1"),
        {"sid": session_id},
    ).scalar()
    return "hi" if reply_language(detect(last or "")) == "hi" else "en"


def _mark(db, order_id: str, **cols) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    db.execute(text(f"UPDATE review_requests SET {sets} WHERE order_id = :id"), {**cols, "id": order_id})
    db.commit()


# ── send ─────────────────────────────────────────────────────────────────────

async def _send(db, row: Dict[str, Any], templates: Dict[tuple, Dict[str, Any]], flow: str) -> Dict[str, Any]:
    """One template send. Returns {wa_message_id} or raises."""
    from services import whatsapp_templates as wt
    from services.abandoned_cart_poller import build_greeting_name, is_sendable_phone
    from services.chat_service import normalize_phone

    phone = normalize_phone(row.get("phone") or "")
    if not is_sendable_phone(phone):
        raise wt.TemplateError("unusable phone")
    session_id = db.execute(
        text("SELECT id FROM chat_sessions WHERE phone_number = :ph"), {"ph": phone}
    ).scalar()
    lang = pick_language(db, session_id)
    # The other language when this one is still in Meta review (en was pending
    # when hi was approved) — a Hindi ask beats burning the request as failed.
    template = templates.get((TEMPLATE_NAME, lang)) or next(iter(templates.values()), None)
    if not template:
        raise wt.TemplateError("review_request template is not approved yet")
    values = {
        "body": [build_greeting_name(row.get("customer_name") or "", limit=40),
                 product_label(row.get("products"))],
        "buttons": {"0": row["token"]},
    }
    sent = await wt.send_to_number(
        db, phone, template, values, contact_name=row.get("customer_name") or "",
        meta_extra={"flow": flow, "order_id": row["order_id"]}, lead_source="review_request",
    )
    return sent


def _error_detail(exc: Exception) -> str:
    from services.abandoned_cart_poller import _extract_error_detail

    return _extract_error_detail(exc)


async def run_once(worker: str = "") -> Dict[str, int]:
    """One cycle: first requests, then reminders. Returns counts for the log."""
    from services import whatsapp_templates as wt

    worker = worker or f"fol-{os.getpid()}"
    counts = {"sent": 0, "skipped": 0, "failed": 0, "reminded": 0}
    now = now_ist()
    db = SessionLocal()
    try:
        cfg = settings(db)
        if not in_send_hours(now, cfg):
            return counts
        after = reminder_after(cfg)
        due = [r[0] for r in db.execute(text(DUE_SQL), {"now": now, "lim": BATCH})]
        reminders = [r[0] for r in db.execute(
            text(DUE_REMINDERS_SQL), {"cutoff": now - after, "lim": BATCH})]
        if not due and not reminders:
            return counts
        templates = {(t["name"], t.get("language")): t
                     for t in await wt.list_templates(approved_only=True) if t.get("name") == TEMPLATE_NAME}
        if not templates:
            # Nothing approved yet: claim nothing, so the rows wait instead of failing.
            return counts
        start = _start()

        for order_id in due:
            if not claim(db, order_id, worker, now):
                continue
            row = dict(db.execute(text(ROW_SQL), {"id": order_id}).mappings().first() or {})
            reason = skip_reason(row, start)
            if reason:
                _mark(db, order_id, status="skipped", error=reason)
                counts["skipped"] += 1
                continue
            try:
                sent = await _send(db, row, templates, "review_request")
            except Exception as exc:
                detail = _error_detail(exc)
                if "moments ago" in detail:  # second order to the same phone this cycle
                    _mark(db, order_id, status="skipped", error="duplicate_phone")
                    counts["skipped"] += 1
                else:
                    _mark(db, order_id, status="failed", error=scrub(detail, row))
                    counts["failed"] += 1
                    logger.warning("review_request %s failed: %s", order_id, scrub(detail, row))
                continue
            t = now_ist()
            _mark(db, order_id, status="sent", sent_at=t, last_sent_at=t,
                  wa_message_id=(sent.get("wa_message_id") or "")[:128], error=None)
            counts["sent"] += 1
            await asyncio.sleep(wt.BATCH_PAUSE_SECONDS)

        for order_id in reminders:
            if not claim_reminder(db, order_id, now, after):
                continue
            row = dict(db.execute(text(ROW_SQL), {"id": order_id}).mappings().first() or {})
            if skip_reason(row, start):
                continue  # reminder slot is already used up; nothing else to do
            try:
                await _send(db, row, templates, "review_reminder")
                counts["reminded"] += 1
            except Exception as exc:
                _mark(db, order_id, error=scrub("reminder: " + _error_detail(exc), row))
            await asyncio.sleep(wt.BATCH_PAUSE_SECONDS)
    finally:
        db.close()
    if any(counts.values()):
        logger.info("Review requests cycle: %s", counts)
    return counts


# ── opt-out (called from chat_service.handle_inbound_message) ────────────────

def last_bot_flow(db, session_id: int) -> str:
    raw = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id = :sid AND sender <> 'user' "
             "ORDER BY id DESC LIMIT 1"),
        {"sid": session_id},
    ).scalar()
    try:
        return str((json.loads(raw) if raw else {}).get("flow") or "")
    except (TypeError, ValueError):
        return ""


def opt_out_ack(db, text_body: str) -> str:
    cfg = settings(db)
    return cfg["optout_hi"] if re.search(r"[\u0900-\u097F]", text_body or "") else cfg["optout_en"]


def handle_opt_out(db, session_id: int, phone: str, text_body: str) -> bool:
    """True when this message was a STOP reply to a review message (and was recorded)."""
    if not OPT_OUT_RE.match(text_body or ""):
        return False
    if last_bot_flow(db, session_id) not in ("review_request", "review_reminder"):
        return False
    local = re.sub(r"\D", "", phone or "")[-10:]
    db.execute(text(OPT_OUT_SQL), {"phone": local, "now": now_ist()})
    db.commit()
    logger.info("Review opt-out recorded for session %s", session_id)
    return True


# ── async failures (called from the status webhook) ──────────────────────────

def mark_async_failure(db, order_id: str, flow: str, detail: str) -> None:
    """A review template Meta accepted and then failed to deliver (131026, 131049…)."""
    if flow == "review_request":
        db.execute(
            text("UPDATE review_requests SET status = 'failed', error = :e "
                 "WHERE order_id = :id AND status = 'sent'"),
            {"e": scrub(detail, {}), "id": order_id},
        )
        db.commit()


# ── scheduler ────────────────────────────────────────────────────────────────

_TASK: Optional[asyncio.Task] = None


async def _loop() -> None:
    while True:
        try:
            await run_once()
        except Exception:
            logger.exception("Review request cycle failed")
        await asyncio.sleep(POLL_SECONDS)


def start_review_request_poller() -> Optional[asyncio.Task]:
    global _TASK
    if not _enabled():
        logger.info("Review request poller disabled (REVIEW_REQUESTS_ENABLED)")
        return None
    if _TASK and not _TASK.done():
        return _TASK
    _TASK = asyncio.create_task(_loop())
    logger.info("Review request poller started; orders from %s", _start().date())
    return _TASK
