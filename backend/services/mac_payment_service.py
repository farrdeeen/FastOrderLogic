"""Mac Payment Approvals — one designated Mac reads bank credit SMS and approves
"Full amount received" UTRs without the accountant's quote-reply.

The manual path (payment_receipt_service: accounts WhatsApp line → "received")
is untouched and always available; this is a second, optional way in.

  1. update_utr_number → create_request(): a structured row (order, full UTR,
     expected paise). Only while the switch is ON; errors never reach staff.
  2. The Mac worker (mac_worker/fol_mac_worker.py) GETs pending rows, matches a
     parsed SMS on its own side, and POSTs the match. Raw SMS never leaves it.
  3. approve(): ONE transaction that share-locks the switch row (so OFF cannot
     interleave), locks the request and the order, rechecks everything, then
     records the money. send_payment_receipt takes the same order-row lock, so
     a simultaneous manual "received" waits and then finds no balance left.
  4. deliver_receipt(): after the commit, reusing send_payment_receipt in its
     re-send mode. Tracked on its own so a retry never credits twice.

Logs carry request ids and outcomes only — never a UTR, an amount or SMS text.
"""

import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

# A request older than this, or an SMS this far from the request, is stale →
# manual. Covers "customer paid yesterday, staff typed the UTR today".
MAX_AGE = timedelta(hours=int(os.getenv("MAC_PAYMENT_MAX_AGE_HOURS", "72")))
# Same DDL as migrations/2026-11-26_mac_payment_approvals.sql (*.sql is
# git-ignored there, so the runtime copy lives here).
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mac_payment_settings (
    id TINYINT PRIMARY KEY,
    enabled TINYINT(1) NOT NULL DEFAULT 0,
    enabled_at DATETIME NULL,
    token_hash CHAR(64) NULL,
    token_created_at DATETIME NULL,
    last_seen_at DATETIME NULL,
    last_seen_info VARCHAR(255) NULL,
    last_event VARCHAR(255) NULL,
    last_event_at DATETIME NULL,
    updated_by VARCHAR(191) NULL,
    updated_at DATETIME NULL);
INSERT IGNORE INTO mac_payment_settings (id, enabled) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS mac_payment_audit (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    action VARCHAR(32) NOT NULL,
    actor VARCHAR(191) NOT NULL,
    at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS mac_payment_requests (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    order_id VARCHAR(64) NOT NULL,
    utr VARCHAR(64) NOT NULL,
    amount_paise BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    version INT NOT NULL DEFAULT 1,
    reason VARCHAR(64) NULL,
    created_at DATETIME NOT NULL,
    decided_at DATETIME NULL,
    credited_utr VARCHAR(64) NULL UNIQUE,
    sms_fingerprint CHAR(64) NULL UNIQUE,
    receipt_status VARCHAR(12) NULL,
    receipt_error VARCHAR(255) NULL,
    receipt_attempts INT NOT NULL DEFAULT 0,
    sms_at DATETIME NULL,
    sms_sender VARCHAR(32) NULL,
    sms_bank VARCHAR(16) NULL,
    sms_account VARCHAR(8) NULL,
    KEY idx_status (status, created_at),
    KEY idx_order (order_id),
    KEY idx_utr (utr));
CREATE TABLE IF NOT EXISTS mac_worker_log (
    id INTEGER PRIMARY KEY AUTO_INCREMENT,
    at DATETIME NOT NULL,
    level VARCHAR(8) NOT NULL,
    msg VARCHAR(300) NOT NULL,
    received_at DATETIME NOT NULL,
    KEY idx_received (received_at));
"""
_SCHEMA_READY = False

# Decisions that park the request for a human. Anything else (switch off,
# version moved on, not pending) changes nothing and simply isn't approved.
REVIEW = "review"


def ensure_schema(db) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    for stmt in filter(None, (s.strip() for s in _SCHEMA_SQL.split(";"))):
        db.execute(text(stmt))
    db.commit()
    # Columns added after the first deploy (2026-11-26). Both gunicorn workers
    # race here; the loser's duplicate-column error is ignored.
    have = {r[0] for r in db.execute(text("SHOW COLUMNS FROM mac_payment_requests")).fetchall()}
    for col, ddl in (("sms_at", "DATETIME NULL"), ("sms_sender", "VARCHAR(32) NULL"),
                     ("sms_bank", "VARCHAR(16) NULL"), ("sms_account", "VARCHAR(8) NULL")):
        if col not in have:
            try:
                db.execute(text(f"ALTER TABLE mac_payment_requests ADD COLUMN {col} {ddl}"))
                db.commit()
            except Exception:
                db.rollback()
    _SCHEMA_READY = True


def _paise(amount) -> int:
    # Decimal → str → round half up, never a float multiply (0.29 * 100 = 28.999…).
    from decimal import Decimal, ROUND_HALF_UP
    return int((Decimal(str(amount or 0)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _event(db, message: str) -> None:
    """Latest approval/failure for the dashboard. Own transaction, AFTER the
    claim commits — writing the settings row inside the claim would upgrade
    its share lock and deadlock against a concurrent switch flip."""
    try:
        db.execute(text("UPDATE mac_payment_settings SET last_event = :e, last_event_at = :t WHERE id = 1"),
                   {"e": message[:255], "t": datetime.now()})
        db.commit()
    except Exception:
        db.rollback()


# ── settings / switch ────────────────────────────────────────────────────────

def get_settings(db) -> dict:
    ensure_schema(db)
    row = db.execute(text("SELECT * FROM mac_payment_settings WHERE id = 1")).mappings().first()
    return dict(row) if row else {"enabled": 0}


def set_enabled(db, enabled: bool, actor: str) -> dict:
    """ON starts a new enablement period (enabled_at = now). OFF blocks every
    commit from the moment this UPDATE lands: approve() share-locks this row,
    so the flip waits for an in-flight claim and the next claim sees OFF."""
    ensure_schema(db)
    now = datetime.now()
    db.execute(
        text("UPDATE mac_payment_settings SET enabled = :on, "
             "enabled_at = IF(:on, :now, enabled_at), updated_by = :who, updated_at = :now WHERE id = 1"),
        {"on": 1 if enabled else 0, "now": now, "who": actor},
    )
    db.execute(text("INSERT INTO mac_payment_audit (action, actor, at) VALUES (:a, :who, :now)"),
               {"a": "switch_on" if enabled else "switch_off", "who": actor, "now": now})
    db.commit()
    logger.info("Mac payment approvals switched %s", "ON" if enabled else "OFF")
    return get_settings(db)


def rotate_token(db, actor: str) -> str:
    """New worker credential, shown once. Only its hash is stored; issuing a
    new one revokes the old."""
    ensure_schema(db)
    token = "macw_" + secrets.token_urlsafe(32)
    now = datetime.now()
    db.execute(text("UPDATE mac_payment_settings SET token_hash = :h, token_created_at = :now WHERE id = 1"),
               {"h": hashlib.sha256(token.encode()).hexdigest(), "now": now})
    db.execute(text("INSERT INTO mac_payment_audit (action, actor, at) VALUES ('token_issued', :who, :now)"),
               {"who": actor, "now": now})
    db.commit()
    return token


def revoke_token(db, actor: str) -> None:
    ensure_schema(db)
    now = datetime.now()
    db.execute(text("UPDATE mac_payment_settings SET token_hash = NULL WHERE id = 1"))
    db.execute(text("INSERT INTO mac_payment_audit (action, actor, at) VALUES ('token_revoked', :who, :now)"),
               {"who": actor, "now": now})
    db.commit()


def token_valid(db, token: Optional[str]) -> bool:
    if not token:
        return False
    stored = get_settings(db).get("token_hash")
    return bool(stored) and hmac.compare_digest(stored, hashlib.sha256(token.encode()).hexdigest())


WORKER_LOG_DAYS = 14


def record_worker_log(db, events: list) -> None:
    """The Mac's own log lines (see ShipHandler in mac_worker/), so a problem on
    that machine can be read here. Capped by the API model; pruned to 14 days."""
    now = datetime.now()
    if events:
        db.execute(
            text("INSERT INTO mac_worker_log (at, level, msg, received_at) VALUES (:at, :level, :msg, :now)"),
            [{"at": datetime.fromtimestamp(e["at"]), "level": e["level"][:8], "msg": e["msg"][:300], "now": now}
             for e in events],
        )
    db.execute(text("DELETE FROM mac_worker_log WHERE received_at < :cut"),
               {"cut": now - timedelta(days=WORKER_LOG_DAYS)})
    db.commit()


def worker_log(db, limit: int = 50) -> list:
    return [dict(r) for r in db.execute(
        text("SELECT at, level, msg FROM mac_worker_log ORDER BY id DESC LIMIT :n"), {"n": limit},
    ).mappings().all()]


def check_in(db, info: str = "") -> None:
    db.execute(text("UPDATE mac_payment_settings SET last_seen_at = :t, last_seen_info = :i WHERE id = 1"),
               {"t": datetime.now(), "i": (info or "")[:255]})
    db.commit()


# ── requests ────────────────────────────────────────────────────────────────

# Offline orders are created 'paid' on trust (routes/orders.initial_payment_status)
# with amount_paid 0, so for them only amount_paid proves the money arrived.
# Every recorded payment (receipt, gateway, Mac) sets amount_paid.
def awaiting_money(payment_status, channel, amount_paid) -> bool:
    if float(amount_paid or 0) > 0:
        return False
    return (str(payment_status or "").lower() != "paid"
            or str(channel or "").strip().lower() == "offline")


_AWAITING_MONEY_SQL = ("COALESCE(o.amount_paid, 0) = 0 AND (LOWER(COALESCE(o.payment_status, '')) <> 'paid' "
                       "OR LOWER(TRIM(COALESCE(o.channel, ''))) = 'offline')")


def create_request(db, order_id: str, utr: str, total_amount) -> Optional[int]:
    """Called from update_utr_number on "Full amount received". OFF → nothing.
    A new UTR on the same order supersedes the older pending request."""
    ensure_schema(db)
    if not int(get_settings(db).get("enabled") or 0):
        return None
    utr, paise = (utr or "").strip(), _paise(total_amount)
    if not utr or paise <= 0:
        return None
    db.execute(text("UPDATE mac_payment_requests SET status = 'superseded', version = version + 1 "
                    "WHERE order_id = :o AND status = 'pending'"), {"o": order_id})
    rid = db.execute(
        text("INSERT INTO mac_payment_requests (order_id, utr, amount_paise, created_at) VALUES (:o, :u, :p, :t)"),
        {"o": order_id, "u": utr, "p": paise, "t": datetime.now()},
    ).lastrowid
    db.commit()
    logger.info("Mac payment request %s created", rid)
    return rid


def pending_for_worker(db) -> dict:
    """What the Mac may try to match: pending, from THIS enablement period, not
    stale, order still unpaid. Empty when OFF."""
    s = get_settings(db)
    if not int(s.get("enabled") or 0) or not s.get("enabled_at"):
        return {"enabled": False, "requests": []}
    rows = db.execute(
        text(f"""
            SELECT r.id, r.version, r.utr, r.amount_paise, r.created_at
            FROM mac_payment_requests r JOIN orders o ON o.order_id = r.order_id
            WHERE r.status = 'pending' AND r.created_at >= :since AND r.created_at >= :fresh
              AND {_AWAITING_MONEY_SQL}
            ORDER BY r.id LIMIT 200
        """),
        {"since": s["enabled_at"], "fresh": datetime.now() - MAX_AGE},
    ).mappings().all()
    return {"enabled": True, "requests": [
        {**dict(r), "created_at": r["created_at"].isoformat()} for r in rows
    ]}


def _park(db, request_id: int, reason: str) -> dict:
    """Leave it for a human: the accounts WhatsApp flow still works on it."""
    db.execute(text("UPDATE mac_payment_requests SET status = 'review', reason = :r, version = version + 1, "
                    "decided_at = :t WHERE id = :id AND status = 'pending'"),
               {"r": reason, "t": datetime.now(), "id": request_id})
    db.commit()
    return {"outcome": REVIEW, "reason": reason}


# The whole SMS handle must be the bank's registered header — same rule as the
# worker's SENDERS. A Mac that reports anything else (an iMessage address, a
# phone number) is refused even with a valid credential.
BANK_SENDERS = {"axis": re.compile(r"(?:[A-Z]{2}-)?AXISBK(?:-[A-Z])?", re.I),
                "icici": re.compile(r"(?:[A-Z]{2}-)?ICICI[TB](?:-[A-Z])?", re.I),
                "hdfc": re.compile(r"(?:[A-Z]{2}-)?HDFCBK(?:-[A-Z])?", re.I)}


def approve(db, *, request_id: int, version: int, utr: str, amount_paise: int,
            sms_at: datetime, sms_fingerprint: str, dry_run: bool = False,
            sms_sender: Optional[str] = None, sms_bank: Optional[str] = None,
            sms_account: Optional[str] = None) -> dict:
    """The only place the Mac can move money. Every check is re-run here under
    locks; the worker's own match is a hint, not a licence."""
    ensure_schema(db)
    db.rollback()  # start a fresh transaction so the locks below are ours
    lock_share, lock_upd = " LOCK IN SHARE MODE", " FOR UPDATE"
    now = datetime.now()

    s = db.execute(text("SELECT enabled, enabled_at FROM mac_payment_settings WHERE id = 1" + lock_share)).first()
    if not s or not int(s.enabled or 0) or not s.enabled_at:
        db.rollback()
        return {"outcome": "disabled"}

    r = db.execute(text("SELECT * FROM mac_payment_requests WHERE id = :id" + lock_upd),
                   {"id": request_id}).mappings().first()
    if not r:
        db.rollback()
        return {"outcome": "not_found"}
    if r["status"] == "approved" and r["sms_fingerprint"] == sms_fingerprint:
        db.rollback()
        return {"outcome": "already_approved"}  # worker retry after a lost response
    if r["status"] != "pending":
        db.rollback()
        return {"outcome": "not_pending", "status": r["status"]}
    if int(r["version"]) != int(version):
        db.rollback()
        return {"outcome": "version_mismatch"}
    if r["created_at"] < s.enabled_at:
        db.rollback()
        return {"outcome": "outside_enablement_period"}

    def park(reason):
        db.rollback()
        if dry_run:  # a dry run never writes, not even the review flag
            return {"outcome": REVIEW, "reason": reason, "dry_run": True}
        return _park(db, request_id, reason)

    # ponytail: sender is optional only while a v1/v2 worker may still be
    # running; once the Mac reports v3 make it required.
    if sms_sender is not None and not (sms_bank in BANK_SENDERS
                                       and BANK_SENDERS[sms_bank].fullmatch(sms_sender.strip())):
        return park("sender_not_a_bank")
    if now - r["created_at"] > MAX_AGE or not (r["created_at"] - MAX_AGE <= sms_at <= now + timedelta(minutes=10)):
        return park("stale")
    if (utr or "").strip() != r["utr"]:
        return park("utr_mismatch")
    if int(amount_paise) != int(r["amount_paise"]):
        return park("amount_mismatch")

    o = db.execute(
        text("SELECT order_id, utr_number, total_amount, amount_paid, payment_status, order_status, channel "
             "FROM orders WHERE order_id = :o" + lock_upd),
        {"o": r["order_id"]},
    ).mappings().first()
    if not o:
        return park("order_missing")
    if (o["utr_number"] or "").strip() != r["utr"]:
        return park("utr_changed_on_order")
    if _paise(o["total_amount"]) != int(r["amount_paise"]):
        return park("order_total_changed")
    if not awaiting_money(o["payment_status"], o["channel"], o["amount_paid"]):
        return park("already_paid")
    if str(o["order_status"] or "").strip().upper() in {"REJECTED", "CANCELLED", "CANCELED"}:
        return park("order_not_eligible")
    dup = db.execute(
        text("SELECT (SELECT COUNT(*) FROM orders WHERE TRIM(utr_number) = :u AND order_id <> :o) + "
             "(SELECT COUNT(*) FROM mac_payment_requests WHERE utr = :u AND order_id <> :o "
             " AND status IN ('pending', 'approved', 'review'))"),
        {"u": r["utr"], "o": r["order_id"]},
    ).scalar()
    if dup:
        return park("duplicate_utr")

    if dry_run:
        db.rollback()
        return {"outcome": "would_approve", "dry_run": True}

    try:
        # Same column writes as a full "received" in send_payment_receipt.
        db.execute(
            text("""
                UPDATE orders
                SET amount_paid = total_amount, paid_at = :paid_at,
                    payment_status = 'paid', payment_type = 'prepaid',
                    order_status = CASE WHEN order_status IS NULL OR UPPER(order_status) IN ('PEND', 'PENDING')
                                        THEN 'APPR' ELSE order_status END,
                    updated_at = :now
                WHERE order_id = :o
            """),
            {"paid_at": sms_at, "now": now, "o": r["order_id"]},
        )
        db.execute(
            text("UPDATE mac_payment_requests SET status = 'approved', version = version + 1, decided_at = :now, "
                 "credited_utr = :u, sms_fingerprint = :f, receipt_status = 'pending', "
                 "sms_at = :sat, sms_sender = :ss, sms_bank = :sb, sms_account = :sa WHERE id = :id"),
            {"now": now, "u": r["utr"], "f": sms_fingerprint, "id": request_id, "sat": sms_at,
             "ss": sms_sender, "sb": sms_bank, "sa": sms_account},
        )
        db.commit()
    except IntegrityError:
        # UNIQUE credited_utr / sms_fingerprint: this credit already paid something.
        return park("duplicate_claim")

    logger.info("Mac payment request %s approved", request_id)
    _event(db, f"Approved {r['order_id']}")
    try:
        from routes.orders import notify_order_change
        notify_order_change(r["order_id"], "updated")
    except Exception:
        logger.debug("order change notify failed", exc_info=True)
    return {"outcome": "approved", "order_id": r["order_id"]}


async def deliver_receipt(db, request_id: int) -> dict:
    """Send the receipt for an approved request — at most once. Never adds money:
    send_payment_receipt with no amount only sends what is recorded.

    The claim is one UPDATE: only a receipt that is 'pending' (just approved) or
    'failed' moves to 'sending', so a retry click, a double click or a retry
    racing the first delivery cannot send the customer a second copy. A
    'sending' left behind by a crash mid-send is reclaimable after 15 minutes.
    (The chat panel's "Send payment receipt" button stays a deliberate re-send.)"""
    from services.payment_receipt_service import send_payment_receipt

    claimed = db.execute(
        text("UPDATE mac_payment_requests SET receipt_status = 'sending' "
             "WHERE id = :id AND status = 'approved' AND (receipt_status IN ('pending', 'failed') "
             " OR (receipt_status = 'sending' AND decided_at < :stuck))"),
        {"id": request_id, "stuck": datetime.now() - timedelta(minutes=15)},
    ).rowcount
    db.commit()
    r = db.execute(text("SELECT order_id, status, receipt_status FROM mac_payment_requests WHERE id = :id"),
                   {"id": request_id}).mappings().first()
    if not r or r["status"] != "approved":
        return {"receipt_status": None, "error": "not_approved"}
    if not claimed:
        return {"receipt_status": r["receipt_status"],
                "error": "already_sent" if r["receipt_status"] in ("sent", "skipped") else "in_progress"}
    try:
        res = await send_payment_receipt(db, r["order_id"], extra_meta={"mac_request": request_id})
        if not res.get("success"):
            status, err = "failed", res.get("error")
        elif res.get("skipped"):
            status, err = "skipped", res.get("reason")
        elif res.get("errors"):
            status, err = "failed", str(res["errors"][0])
        else:
            status, err = "sent", None
    except Exception as exc:
        db.rollback()
        status, err = "failed", str(exc)
    db.execute(text("UPDATE mac_payment_requests SET receipt_status = :s, receipt_error = :e, "
                    "receipt_attempts = receipt_attempts + 1 WHERE id = :id"),
               {"s": status, "e": (err or "")[:255] or None, "id": request_id})
    db.commit()
    if status == "failed":
        logger.warning("Mac payment request %s: receipt delivery failed", request_id)
        _event(db, f"Receipt failed for {r['order_id']} (payment recorded)")
    return {"receipt_status": status, "error": err}


async def tell_accounts(db, request_id: int) -> dict:
    """Tell the accounts number (ACCOUNTS_PHONE, 9311886444) what the Mac
    approved, so nobody re-checks the bank or replies "received" to the line.
    Best effort: a later "received" on that line is refused anyway.

    The note is a free-form WhatsApp text, so Meta only delivers it within 24h
    of the accounts number's own last message. Outside that window the send
    still returns 200 and dies later as 131047, so check first and flag it on
    the dashboard instead of pretending it went."""
    from services.chat_service import _wa_message_id, save_message
    from services.payment_receipt_service import (
        ACCOUNTS_PHONE, accounts_thread, send_text_message, whatsapp_window_open,
    )

    r = db.execute(
        text("SELECT r.order_id, r.utr, r.amount_paise, r.receipt_status, r.receipt_error, o.receipt_number, "
             "r.sms_at, r.sms_sender, r.sms_bank, r.sms_account, r.decided_at "
             "FROM mac_payment_requests r LEFT JOIN orders o ON o.order_id = r.order_id WHERE r.id = :id"),
        {"id": request_id},
    ).mappings().first()
    if not r:
        return {"accounts_notified": False}
    # Where and when the money was seen, so the accountant can spot a payment
    # that was never really received (wrong sender, odd time, wrong account).
    via = (f"{r['sms_sender']} ({(r['sms_bank'] or '').upper()} A/c XX{r['sms_account']})"
           if r["sms_sender"] else "sender not reported (old Mac worker)")
    sms_time = f"{r['sms_at']:%d-%b %H:%M:%S}" if r["sms_at"] else "unknown"
    approved = f"{r['decided_at']:%d-%b %H:%M:%S}" if r["decided_at"] else "unknown"
    msg = (f"✅ Auto-approved by the Mac: {r['order_id']}, ₹{r['amount_paise'] / 100:,.2f} "
           f"(UTR …{r['utr'][-4:]}).\n"
           f"Received via: bank SMS from {via}\n"
           f"SMS time: {sms_time} · Approved: {approved}\n"
           "Order marked PAID.")
    if r["receipt_status"] == "sent":
        msg += f" Receipt {r['receipt_number']} sent to the customer."
    elif r["receipt_status"] == "skipped":
        msg += f" No receipt sent: {(r['receipt_error'] or '').replace('_', ' ')}."
    else:
        msg += (f" ⚠️ Receipt NOT delivered ({r['receipt_error'] or 'unknown error'}); "
                "retry from Dashboard → Payment Recon.")
    msg += ("\nNo reply needed. Not in the bank statement? Switch Mac Payment Approvals OFF "
            "(Dashboard → Payment Recon) and tell the admin.")
    try:
        phone, session_id = accounts_thread(db)
        # The app thread has no 24h window; only the WhatsApp fallback does.
        if phone == ACCOUNTS_PHONE and not whatsapp_window_open(db, session_id):
            _event(db, f"Approved {r['order_id']}; accounts note not sent (WhatsApp 24h window closed)")
            return {"accounts_notified": False, "accounts_error": "window_closed"}
        wa_id = _wa_message_id(await send_text_message(phone, msg))
        save_message(db, session_id, "system", msg, wa_message_id=wa_id,
                     meta={"flow": "mac_payment_approved", "mac_request": request_id})
        if not wa_id:
            raise RuntimeError("no WhatsApp message id")
        return {"accounts_notified": True}
    except Exception as exc:
        db.rollback()
        logger.warning("Mac payment request %s: accounts note failed", request_id)
        _event(db, f"Approved {r['order_id']}; accounts note failed ({type(exc).__name__})")
        return {"accounts_notified": False, "accounts_error": type(exc).__name__}


def recent(db, limit: int = 15) -> list:
    rows = db.execute(
        text("SELECT id, order_id, utr, status, reason, created_at, decided_at, receipt_status, receipt_error, "
             "sms_at, sms_sender, sms_account "
             "FROM mac_payment_requests ORDER BY id DESC LIMIT :n"), {"n": limit},
    ).mappings().all()
    # Full UTR: this is Super Admin only, and staff match it against the bank statement.
    return [dict(r) for r in rows]


def audit(db, limit: int = 10) -> list:
    return [dict(r) for r in db.execute(
        text("SELECT action, actor, at FROM mac_payment_audit ORDER BY id DESC LIMIT :n"), {"n": limit},
    ).mappings().all()]
