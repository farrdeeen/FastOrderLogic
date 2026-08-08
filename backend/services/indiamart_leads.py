"""
services/indiamart_leads.py
───────────────────────────
IndiaMART Lead Manager, brought into the dashboard: every buyer enquiry lands in
`indiamart_leads`, and a person works it from the IndiaMART tab — click to call,
or send the approved `shop_now` WhatsApp template for a product they pick.

Two ways in, one table
    PUSH  IndiaMART POSTs each lead the moment it arrives, to the webhook in
          routes/indiamart.py. This is the fast path and needs no polling.
    PULL  https://mapi.indiamart.com/wservce/crm/crmListing/v2/ — a backstop for
          anything push missed (our deploy, their retry policy), and the only way
          to backfill leads that predate the integration.

Both go through ingest_lead(), and both dedupe on UNIQUE_QUERY_ID, which is the
only identifier IndiaMART guarantees. So a lead arriving twice — once pushed,
once pulled — is one row, and re-running a pull window is free.

IndiaMART's rate limits are strict and the penalty is silence, not an error the
admin would notice: one call per 5 minutes, more than 5 in a minute locks the key
for 15, and a key nobody calls for 7 days expires. This matters more than usual
here because the poller runs in EVERY gunicorn worker — four workers on a naive
5-minute timer is four calls a minute, which is exactly the lockout. So every
outbound call, including the Connections screen's Test button, first has to win
a lease in `indiamart_sync` with a conditional UPDATE (rowcount == 1), the same
optimistic claim services/affiliate_lead_poller.py uses.

The WhatsApp send is deliberately the SAME shop_now template the affiliate flow
sends (services/affiliate_lead_poller.py) — approved, image + price + two buttons.
The one difference is where the product comes from: an affiliate lead names its
own product, an IndiaMART enquiry often doesn't, so the admin picks it and this
module resolves the real name/price/photo/slug from the catalogue server-side.

Credentials live in mkt_connections (Fernet-encrypted, see marketing/crypto.py)
with an INDIAMART_CRM_KEY env fallback, so the key is entered once in the UI and
never needs a redeploy to change.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal

logger = logging.getLogger(__name__)

PULL_URL = os.getenv(
    "INDIAMART_PULL_URL", "https://mapi.indiamart.com/wservce/crm/crmListing/v2/"
)

# IndiaMART's own floor is 5 minutes between hits. The default sits above it so
# clock skew between workers cannot turn "just over 5 minutes" into "just under".
MIN_INTERVAL_SECONDS = int(os.getenv("INDIAMART_MIN_INTERVAL_SECONDS", "330"))
POLL_SECONDS = int(os.getenv("INDIAMART_PULL_SECONDS", "600"))
# Each pull re-reads a little of the previous window. Dedupe makes the overlap
# free, and it closes the gap where a lead created during a call is stamped just
# before the window we then treat as already read.
OVERLAP_MINUTES = int(os.getenv("INDIAMART_PULL_OVERLAP_MINUTES", "30"))
HTTP_TIMEOUT = int(os.getenv("INDIAMART_HTTP_TIMEOUT", "45"))
# IndiaMART rejects a window wider than this outright.
MAX_WINDOW_DAYS = 7

# Guards a double-click on Send WhatsApp, nothing more. Unlike the affiliate
# cooldown this is not a pacing control: a human chose to send, and re-sending a
# different product to the same buyer is a legitimate thing to want.
SEND_DEBOUNCE_SECONDS = int(os.getenv("INDIAMART_SEND_DEBOUNCE_SECONDS", "30"))

# Meta: "recipient phone number is not a WhatsApp user".
_NOT_ON_WHATSAPP_CODES = {131026}

# What a lead can be, in the order a human works it. Stored as a plain string so
# adding one later needs no migration.
STATUS_NEW = "new"
STATUS_CONTACTED = "contacted"
STATUS_QUALIFIED = "qualified"
STATUS_WON = "won"
STATUS_LOST = "lost"
LEAD_STATUSES = (STATUS_NEW, STATUS_CONTACTED, STATUS_QUALIFIED, STATUS_WON, STATUS_LOST)

# IndiaMART's own enquiry taxonomy, spelled out because "W" on a row tells the
# reader nothing.
QUERY_TYPE_LABELS = {
    "W": "Direct enquiry",
    "B": "Buy lead",
    "P": "Phone call",
    "BIZ": "Catalogue view",
    "WA": "WhatsApp enquiry",
}

_schema_lock = threading.Lock()
_schema_ready = False
_POLLER_TASK: Optional[asyncio.Task] = None


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# ── schema ────────────────────────────────────────────────────────────────────

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS indiamart_leads (
        id                    BIGINT       NOT NULL AUTO_INCREMENT,
        unique_query_id       VARCHAR(64)  NOT NULL,
        source                VARCHAR(8)   NOT NULL DEFAULT 'pull',
        query_type            VARCHAR(8)   NULL,
        query_time            DATETIME     NULL,
        sender_name           VARCHAR(150) NULL,
        sender_mobile         VARCHAR(32)  NULL,
        sender_mobile_alt     VARCHAR(32)  NULL,
        sender_phone          VARCHAR(32)  NULL,
        sender_email          VARCHAR(160) NULL,
        sender_email_alt      VARCHAR(160) NULL,
        sender_company        VARCHAR(200) NULL,
        sender_address        VARCHAR(500) NULL,
        sender_city           VARCHAR(120) NULL,
        sender_state          VARCHAR(120) NULL,
        sender_pincode        VARCHAR(20)  NULL,
        sender_country_iso    VARCHAR(8)   NULL,
        subject               VARCHAR(500) NULL,
        product_name          VARCHAR(300) NULL,
        mcat_name             VARCHAR(300) NULL,
        query_message         TEXT         NULL,
        call_duration         VARCHAR(32)  NULL,
        receiver_mobile       VARCHAR(32)  NULL,
        raw                   LONGTEXT     NULL,
        status                VARCHAR(24)  NOT NULL DEFAULT 'new',
        whatsapp_status       VARCHAR(24)  NOT NULL DEFAULT 'pending',
        whatsapp_sent_at      DATETIME     NULL,
        whatsapp_product_id   INT          NULL,
        whatsapp_product_name VARCHAR(255) NULL,
        whatsapp_error        VARCHAR(500) NULL,
        called_at             DATETIME     NULL,
        call_count            INT          NOT NULL DEFAULT 0,
        chat_session_id       INT          NULL,
        notes                 TEXT         NULL,
        created_at            DATETIME     NOT NULL,
        updated_at            DATETIME     NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uq_indiamart_query (unique_query_id),
        KEY idx_indiamart_status (status, query_time),
        KEY idx_indiamart_time (query_time),
        KEY idx_indiamart_mobile (sender_mobile)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    # One row. Holds the rate-limit lease AND the read cursor, so every gunicorn
    # worker shares one view of "when did we last call IndiaMART, and up to when
    # have we read?".
    """
    CREATE TABLE IF NOT EXISTS indiamart_sync (
        id               TINYINT      NOT NULL DEFAULT 1,
        last_attempt_at  DATETIME     NULL,
        last_success_at  DATETIME     NULL,
        cursor_at        DATETIME     NULL,
        last_result      VARCHAR(500) NULL,
        last_error       VARCHAR(500) NULL,
        updated_at       DATETIME     NOT NULL,
        PRIMARY KEY (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
)


def ensure_schema() -> bool:
    """Create the two tables if absent. Idempotent, once per process, locked.

    Locked rather than bare DDL because two gunicorn workers booting together
    would otherwise race — the same reason services/brain_db.py and
    services/marketing/store.py hold a lock here.
    """
    global _schema_ready
    if _schema_ready:
        return True
    with _schema_lock:
        if _schema_ready:
            return True
        try:
            db = SessionLocal()
            try:
                for ddl in _DDL:
                    db.execute(text(ddl))
                db.execute(
                    text(
                        "INSERT IGNORE INTO indiamart_sync (id, updated_at) "
                        "VALUES (1, :now)"
                    ),
                    {"now": datetime.now()},
                )
                db.commit()
            finally:
                db.close()
            _schema_ready = True
            logger.info("indiamart: schema ready (indiamart_leads, indiamart_sync)")
            return True
        except Exception as exc:
            logger.error("indiamart: schema provisioning failed: %s", exc)
            return False


# ── credentials ───────────────────────────────────────────────────────────────


def _connection() -> Optional[Dict[str, Any]]:
    """The stored IndiaMART connection, if one has been made."""
    try:
        from services.marketing import config as mkt_config, store as mkt_store

        rows = mkt_store.list_connections(mkt_config.CONN_INDIAMART)
        return rows[0] if rows else None
    except Exception as exc:
        logger.warning("indiamart: could not read the connection: %s", exc)
        return None


def crm_key(connection_id: Optional[str] = None) -> str:
    """The pull-API key: the encrypted connection first, then the env fallback.

    The connection wins so the key can be rotated from the UI without a redeploy.
    INDIAMART_CRM_KEY stays supported because it is how a server can be brought up
    already working, before anyone opens the dashboard.
    """
    try:
        from services.marketing import connections as mkt_connections

        if connection_id is None:
            conn = _connection()
            connection_id = (conn or {}).get("id")
        if connection_id:
            stored = (mkt_connections.secret_for(connection_id) or {}).get("crm_key")
            if str(stored or "").strip():
                return str(stored).strip()
    except Exception as exc:
        logger.warning("indiamart: could not read the stored key: %s", exc)
    return (os.getenv("INDIAMART_CRM_KEY") or "").strip()


def push_identifier() -> str:
    """The unguessable path segment on the push webhook URL.

    IndiaMART sends no token, header or signature with a pushed lead — their own
    integration guide makes the URL itself the secret. So the URL carries a random
    segment, generated once and kept on the connection, and the webhook rejects
    anything that does not match it. Without this the endpoint would accept
    fabricated leads from anyone who guessed the path.
    """
    env_value = (os.getenv("INDIAMART_PUSH_IDENTIFIER") or "").strip()
    if env_value:
        return env_value

    conn = _connection()
    if not conn:
        return ""
    existing = str((conn.get("config") or {}).get("push_identifier") or "").strip()
    if existing:
        return existing

    identifier = secrets.token_hex(16)
    try:
        from services.marketing import store as mkt_store

        cfg = dict(conn.get("config") or {})
        cfg["push_identifier"] = identifier
        mkt_store.upsert_connection(
            kind=conn["kind"],
            label=conn["label"],
            account_ref=conn.get("account_ref"),
            conf=cfg,
            secret_enc=None,  # leave the stored key alone
            status=conn.get("status") or "disconnected",
            connection_id=conn["id"],
        )
    except Exception as exc:
        logger.warning("indiamart: could not persist the push identifier: %s", exc)
        return ""

    # Re-read rather than returning what we just generated: two admins opening
    # the tab at the same moment would each generate one and the last write
    # wins, so the value in the database is the only one the webhook will
    # accept — and it is the one that has to be shown for copying.
    stored = _connection() or {}
    return str((stored.get("config") or {}).get("push_identifier") or identifier)


def push_url(request_base: str = "") -> str:
    """The full URL to register in IndiaMART Lead Manager.

    Deliberately NOT built from the incoming request. Apache fronts this app with
    `ProxyPass /api/ http://127.0.0.1:8000/`, which strips the prefix before
    FastAPI sees anything — so `request.base_url` is missing the `/api` the
    outside world needs, and points at 127.0.0.1 unless Host is preserved. An
    admin would copy that into IndiaMART, IndiaMART would POST it to the React
    SPA, and every pushed lead would be silently lost with a 200 in their logs.

    The same trap is why FACEBOOK_REDIRECT_URI is spelled out in full in .env
    rather than derived — see services/marketing/oauth.redirect_uri.

    Order: an explicit override; then a var that already names the backend root;
    then BASE_URL plus the `/api` mount this deployment uses; then, only in
    development where there is no proxy, the request itself.
    """
    identifier = push_identifier()
    if not identifier:
        return ""

    explicit = (os.getenv("INDIAMART_PUSH_BASE_URL") or "").strip()
    backend_root = (
        os.getenv("PUBLIC_BACKEND_URL") or os.getenv("BACKEND_PUBLIC_URL") or ""
    ).strip()
    site_root = (os.getenv("BASE_URL") or "").strip()

    if explicit:
        base = explicit
    elif backend_root:
        base = backend_root
    elif site_root:
        base = f"{site_root.rstrip('/')}/api"
    else:
        base = request_base

    base = (base or "").rstrip("/")
    return f"{base}/indiamart/push/{identifier}" if base else ""


def configured() -> bool:
    return bool(crm_key())


# ── the rate-limit lease ──────────────────────────────────────────────────────


def _claim_call_slot(db: Session) -> bool:
    """Win the right to call IndiaMART now. True iff this process may proceed.

    One conditional UPDATE decides it for every worker at once: whoever moves
    last_attempt_at forward owns the slot, and everyone else backs off. Written
    before the call rather than after, so a call that hangs still holds the slot.
    """
    cutoff = datetime.now() - timedelta(seconds=max(0, MIN_INTERVAL_SECONDS))
    result = db.execute(
        text(
            "UPDATE indiamart_sync SET last_attempt_at = :now, updated_at = :now "
            "WHERE id = 1 AND (last_attempt_at IS NULL OR last_attempt_at < :cutoff)"
        ),
        {"now": datetime.now(), "cutoff": cutoff},
    )
    db.commit()
    return result.rowcount == 1


def _seconds_until_next_call(db: Session) -> int:
    row = db.execute(
        text("SELECT last_attempt_at FROM indiamart_sync WHERE id = 1")
    ).first()
    last = row[0] if row else None
    if not last:
        return 0
    elapsed = (datetime.now() - last).total_seconds()
    return max(0, int(MIN_INTERVAL_SECONDS - elapsed))


def _record_sync(
    db: Session,
    *,
    success: bool,
    message: str,
    cursor_at: Optional[datetime] = None,
) -> None:
    sets = ["last_result = :msg", "updated_at = :now"]
    params: Dict[str, Any] = {"msg": (message or "")[:500], "now": datetime.now()}
    if success:
        sets += ["last_success_at = :now", "last_error = NULL"]
        if cursor_at:
            sets.append("cursor_at = :cursor")
            params["cursor"] = cursor_at
    else:
        sets.append("last_error = :msg")
    db.execute(text(f"UPDATE indiamart_sync SET {', '.join(sets)} WHERE id = 1"), params)
    db.commit()


def sync_state() -> Dict[str, Any]:
    """What the IndiaMART tab shows about the connection's health."""
    if not ensure_schema():
        return {}
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT last_attempt_at, last_success_at, cursor_at, last_result, "
                "last_error FROM indiamart_sync WHERE id = 1"
            )
        ).mappings().first()
        wait = _seconds_until_next_call(db)
    finally:
        db.close()
    state = dict(row) if row else {}
    state["seconds_until_next_call"] = wait
    return state


# ── the pull API ──────────────────────────────────────────────────────────────


def _format_window(value: datetime) -> str:
    """IndiaMART's DD-MM-YYYYHH:MM:SS, IST, with no separator before the time."""
    return value.strftime("%d-%m-%Y%H:%M:%S")


def _call_pull_api(
    key: str, start: Optional[datetime], end: Optional[datetime]
) -> Dict[str, Any]:
    """One GET against the pull API. Raises nothing — errors come back as CODE.

    Synchronous on purpose. Both callers are synchronous — the Connections
    screen's Test button reaches it through a sync FastAPI route, and the poller
    hands the whole cycle to a thread — so an async client here would buy nothing
    and would force the test path to spin up its own event loop.

    Called with no window, IndiaMART returns everything since our last hit. That
    is the documented fallback used when a windowed call is rejected for its
    dates, which is the one failure mode we cannot fix by retrying the same way.
    """
    params = {"glusr_crm_key": key}
    if start and end:
        params["start_time"] = _format_window(start)
        params["end_time"] = _format_window(end)

    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            resp = client.get(PULL_URL, params=params)
            try:
                body = resp.json()
            except Exception:
                return {
                    "CODE": resp.status_code,
                    "STATUS": "FAILURE",
                    "MESSAGE": (resp.text or "")[:300] or "Unreadable response",
                    "RESPONSE": [],
                }
    except httpx.HTTPError as exc:
        return {"CODE": 0, "STATUS": "FAILURE",
                "MESSAGE": f"Could not reach IndiaMART: {exc}", "RESPONSE": []}

    if not isinstance(body, dict):
        return {"CODE": 500, "STATUS": "FAILURE",
                "MESSAGE": "Unexpected response shape", "RESPONSE": []}

    # A windowed call rejected on its dates is worth exactly one retry without
    # them — IndiaMART then returns everything since the previous hit, which is
    # the same set we were asking for.
    if str(body.get("CODE")) == "400" and start and end:
        logger.info("indiamart: windowed pull rejected (%s) — retrying unwindowed",
                    body.get("MESSAGE"))
        return _call_pull_api(key, None, None)
    return body


def _response_rows(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The lead records out of a pull or push body, whatever shape they arrive in.

    Pull returns RESPONSE as a list; push sends a single object; a failure
    sometimes puts a human-readable string there instead. All three reach here.
    """
    payload = body.get("RESPONSE")
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def verify_key(connection_id: Optional[str] = None) -> Tuple[bool, str]:
    """Prove the stored key works, for the Connections screen's Test button.

    Any leads it finds are kept rather than thrown away — the test call costs one
    of IndiaMART's five-minute slots either way, so discarding its results would
    waste the one call the admin is most likely to make first.
    """
    key = crm_key(connection_id)
    if not key:
        return False, "No IndiaMART CRM key is stored for this connection."
    if not ensure_schema():
        return False, "The IndiaMART lead table is unavailable — check the database."

    db = SessionLocal()
    try:
        if not _claim_call_slot(db):
            wait = _seconds_until_next_call(db)
            return False, (
                f"IndiaMART allows one call every {MIN_INTERVAL_SECONDS // 60} minutes "
                f"and one has just gone out. Try again in {wait}s — the limit is "
                "theirs, and ignoring it locks the key for 15 minutes."
            )
    finally:
        db.close()

    end = datetime.now()
    body = _call_pull_api(key, end - timedelta(days=1), end)
    code = str(body.get("CODE") or "")
    rows = _response_rows(body)

    db = SessionLocal()
    try:
        if code not in {"200", "204"}:
            message = str(body.get("MESSAGE") or body.get("STATUS") or "Unknown error")
            _record_sync(db, success=False, message=f"CODE {code}: {message}")
            return False, f"IndiaMART rejected the key (CODE {code}): {message}"

        stored = _store_rows(db, rows, source="pull")
        _record_sync(
            db, success=True,
            message=f"Test call: {len(rows)} lead(s) in the last 24h, {stored} new.",
            cursor_at=end,
        )
    finally:
        db.close()

    tail = (
        f", {stored} of them new to this dashboard."
        if stored else " — all of them already imported."
    ) if rows else ". Nothing came in over that period, which is normal for a quiet day."
    return True, (
        f"Connected. IndiaMART returned {len(rows)} enquiry(s) from the last 24 hours"
        + tail
    )


# ── ingest ────────────────────────────────────────────────────────────────────

_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%d-%b-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
)


def _parse_time(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    logger.debug("indiamart: unparseable QUERY_TIME %r", raw)
    return None


def _clean(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    trimmed = " ".join(str(value).split()).strip()
    if not trimmed or trimmed.lower() in {"null", "none", "na", "-"}:
        return None
    return trimmed[:limit]


# Column ← the payload keys that can carry it. Pull and push name most fields
# identically but not all of them, so each column lists every spelling seen
# rather than assuming one source.
_FIELD_MAP: Tuple[Tuple[str, Tuple[str, ...], int], ...] = (
    ("query_type", ("QUERY_TYPE",), 8),
    ("sender_name", ("SENDER_NAME",), 150),
    ("sender_mobile", ("SENDER_MOBILE",), 32),
    ("sender_mobile_alt", ("SENDER_MOBILE_ALT",), 32),
    ("sender_phone", ("SENDER_PHONE", "SENDER_PHONE_ALT"), 32),
    ("sender_email", ("SENDER_EMAIL",), 160),
    ("sender_email_alt", ("SENDER_EMAIL_ALT",), 160),
    ("sender_company", ("SENDER_COMPANY",), 200),
    ("sender_address", ("SENDER_ADDRESS",), 500),
    ("sender_city", ("SENDER_CITY",), 120),
    ("sender_state", ("SENDER_STATE",), 120),
    ("sender_pincode", ("SENDER_PINCODE",), 20),
    ("sender_country_iso", ("SENDER_COUNTRY_ISO",), 8),
    ("subject", ("SUBJECT",), 500),
    ("product_name", ("QUERY_PRODUCT_NAME",), 300),
    ("mcat_name", ("QUERY_MCAT_NAME",), 300),
    ("query_message", ("QUERY_MESSAGE",), 4000),
    ("call_duration", ("CALL_DURATION",), 32),
    ("receiver_mobile", ("RECEIVER_MOBILE",), 32),
)


def _map_lead(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    query_id = _clean(payload.get("UNIQUE_QUERY_ID"), 64)
    if not query_id:
        return None
    row: Dict[str, Any] = {"unique_query_id": query_id}
    for column, keys, limit in _FIELD_MAP:
        value = None
        for key in keys:
            value = _clean(payload.get(key), limit)
            if value:
                break
        row[column] = value
    row["query_time"] = _parse_time(payload.get("QUERY_TIME")) or datetime.now()
    # The whole payload is kept verbatim: IndiaMART adds fields without notice,
    # and a lead we could not fully model is still a lead somebody has to call.
    row["raw"] = json.dumps(payload, ensure_ascii=False, default=str)[:60000]
    return row


def _store_rows(db: Session, rows: List[Dict[str, Any]], *, source: str) -> int:
    """Insert every lead we do not already have. Returns how many were new.

    INSERT ... ON DUPLICATE KEY UPDATE rather than check-then-insert: two workers
    can be ingesting the same lead (one from push, one from a pull that overlaps
    it) and the unique key on unique_query_id is what makes that a no-op instead
    of a race. The update deliberately touches only the payload columns — never
    status, whatsapp_status or notes, which are the human's work and must survive
    the same lead arriving again.
    """
    columns = ["unique_query_id", "query_time", "raw", "source"] + [
        c for c, _, _ in _FIELD_MAP
    ]
    placeholders = ", ".join(f":{c}" for c in columns)
    updates = ", ".join(
        f"{c} = COALESCE(VALUES({c}), {c})"
        for c in columns
        if c not in {"unique_query_id", "source"}
    )
    sql = text(
        f"INSERT INTO indiamart_leads ({', '.join(columns)}, created_at, updated_at) "
        f"VALUES ({placeholders}, :now, :now) "
        f"ON DUPLICATE KEY UPDATE {updates}, updated_at = :now"
    )

    inserted = 0
    for payload in rows:
        mapped = _map_lead(payload)
        if not mapped:
            continue
        mapped["source"] = source
        mapped["now"] = datetime.now()
        try:
            result = db.execute(sql, mapped)
            db.commit()
            # MySQL reports 1 for an insert and 2 for an update on a duplicate key.
            if result.rowcount == 1:
                inserted += 1
        except Exception:
            logger.warning(
                "indiamart: could not store lead %s", mapped.get("unique_query_id"),
                exc_info=True,
            )
            db.rollback()
    return inserted


def ingest_lead(payload: Dict[str, Any], *, source: str = "push") -> Dict[str, Any]:
    """Store one lead from a push (or a hand-replayed payload)."""
    if not ensure_schema():
        return {"stored": 0, "error": "schema unavailable"}
    rows = _response_rows(payload) if "RESPONSE" in payload else [payload]
    if not rows:
        return {"stored": 0, "error": "no lead in the payload"}
    db = SessionLocal()
    try:
        stored = _store_rows(db, rows, source=source)
    finally:
        db.close()
    return {"stored": stored, "received": len(rows)}


# ── the pull cycle ────────────────────────────────────────────────────────────


def run_pull_once(*, days: Optional[int] = None) -> Dict[str, Any]:
    """One windowed pull. `days` reaches further back than the read cursor.

    Deliberately ONE call, never a loop over several windows. IndiaMART caps a
    window at 7 days and a caller at one hit per 5 minutes, so a "last 90 days"
    import would be nine calls spread over three quarters of an hour — a request
    that appears hung, holding a worker thread the whole time. A day range wider
    than the cap is therefore clamped, and the poller's own cursor walks the rest
    forward on its normal cycle.

    Returns a result dict rather than raising: both callers — the poller and the
    tab's Sync button — want to show what happened either way.
    """
    key = crm_key()
    if not key:
        return {"ok": False, "message": "IndiaMART is not connected yet."}
    if not ensure_schema():
        return {"ok": False, "message": "The IndiaMART lead table is unavailable."}

    db = SessionLocal()
    try:
        if not _claim_call_slot(db):
            wait = _seconds_until_next_call(db)
            return {
                "ok": False, "throttled": True, "retry_after": wait,
                "message": (
                    f"IndiaMART allows one call every {MIN_INTERVAL_SECONDS // 60} "
                    f"minutes. The next one can go out in {wait}s."
                ),
            }
        row = db.execute(
            text("SELECT cursor_at FROM indiamart_sync WHERE id = 1")
        ).first()
        cursor = row[0] if row else None
    finally:
        db.close()

    end = datetime.now()
    if days:
        start = end - timedelta(days=max(1, int(days)))
    elif cursor:
        start = cursor - timedelta(minutes=OVERLAP_MINUTES)
    else:
        start = end - timedelta(days=MAX_WINDOW_DAYS)

    # Clamped rather than rejected: a cursor left behind by a long outage would
    # otherwise ask for a window IndiaMART refuses outright, and one refused call
    # per cycle means the cursor never advances and the gap never closes.
    floor = end - timedelta(days=MAX_WINDOW_DAYS)
    clamped = start < floor
    if clamped:
        start = floor

    body = _call_pull_api(key, start, end)
    code = str(body.get("CODE") or "")
    rows = _response_rows(body)

    if code not in {"200", "204"}:
        message = str(body.get("MESSAGE") or body.get("STATUS") or "Unknown error")
        db = SessionLocal()
        try:
            _record_sync(db, success=False, message=f"CODE {code}: {message}")
        finally:
            db.close()
        logger.warning("indiamart: pull failed CODE=%s %s", code, message)
        return {"ok": False, "code": code, "message": message,
                "fetched": 0, "new": 0}

    db = SessionLocal()
    try:
        new_count = _store_rows(db, rows, source="pull")
        _record_sync(
            db, success=True,
            message=f"Pulled {len(rows)} lead(s), {new_count} new.",
            cursor_at=end,
        )
    finally:
        db.close()

    logger.info("indiamart: pull complete fetched=%d new=%d", len(rows), new_count)
    note = (
        f" IndiaMART only serves {MAX_WINDOW_DAYS} days per call, so this covered "
        f"the most recent {MAX_WINDOW_DAYS} days; sync again to walk further back."
        if clamped and days and days > MAX_WINDOW_DAYS else ""
    )
    return {
        "ok": True, "fetched": len(rows), "new": new_count,
        "window_start": start, "window_end": end,
        "message": f"Pulled {len(rows)} enquiry(s) — {new_count} new.{note}",
    }


async def _pull_loop() -> None:
    while True:
        try:
            if configured():
                # In a thread: the cycle is synchronous MySQL and one blocking
                # HTTP call, and the event loop also serves this worker's chat
                # webhooks. A 45s IndiaMART timeout must not stall those.
                await asyncio.to_thread(run_pull_once)
        except Exception:
            logger.exception("indiamart: pull cycle failed")
        await asyncio.sleep(POLL_SECONDS)


def start_indiamart_poller() -> Optional[asyncio.Task]:
    """Backstop poller. Push is the fast path; this catches what push missed.

    Safe in every gunicorn worker: the lease in indiamart_sync means only one of
    them actually calls IndiaMART in any 5-minute window.
    """
    global _POLLER_TASK
    if not _env_bool("INDIAMART_POLLER_ENABLED", True):
        logger.info("indiamart: poller disabled by INDIAMART_POLLER_ENABLED")
        return None
    if _POLLER_TASK and not _POLLER_TASK.done():
        return _POLLER_TASK
    _POLLER_TASK = asyncio.create_task(_pull_loop())
    logger.info(
        "indiamart: backstop poller started interval=%ss (lease=%ss)",
        POLL_SECONDS, MIN_INTERVAL_SECONDS,
    )
    return _POLLER_TASK


# ── reading leads ─────────────────────────────────────────────────────────────

_LEAD_COLUMNS = (
    "id, unique_query_id, source, query_type, query_time, sender_name, "
    "sender_mobile, sender_mobile_alt, sender_phone, sender_email, "
    "sender_email_alt, sender_company, sender_address, sender_city, sender_state, "
    "sender_pincode, sender_country_iso, subject, product_name, mcat_name, "
    "query_message, call_duration, receiver_mobile, status, whatsapp_status, "
    "whatsapp_sent_at, whatsapp_product_id, whatsapp_product_name, whatsapp_error, "
    "called_at, call_count, chat_session_id, notes, created_at, updated_at"
)


def _public_lead(row: Dict[str, Any]) -> Dict[str, Any]:
    lead = dict(row)
    lead["query_type_label"] = QUERY_TYPE_LABELS.get(
        str(lead.get("query_type") or "").upper(), lead.get("query_type") or "Enquiry"
    )
    lead["whatsapp_number"] = _whatsapp_number(lead)
    lead["dial_number"] = _dial_number(lead)
    return lead


def list_leads(
    *,
    status: Optional[str] = None,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """The tab's table: newest enquiry first, with the status counts beside it."""
    if not ensure_schema():
        return {"leads": [], "total": 0, "counts": {}}

    where = ["1=1"]
    params: Dict[str, Any] = {
        "limit": max(1, min(int(limit or 50), 200)),
        "offset": max(0, int(offset or 0)),
    }
    if status and status in LEAD_STATUSES:
        where.append("status = :status")
        params["status"] = status
    search = (query or "").strip()
    if search:
        where.append(
            "(sender_name LIKE :q OR sender_mobile LIKE :q OR sender_company LIKE :q "
            "OR sender_city LIKE :q OR product_name LIKE :q OR subject LIKE :q "
            "OR query_message LIKE :q)"
        )
        params["q"] = f"%{search}%"
    clause = " AND ".join(where)

    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                f"SELECT {_LEAD_COLUMNS} FROM indiamart_leads WHERE {clause} "
                "ORDER BY query_time DESC, id DESC LIMIT :limit OFFSET :offset"
            ),
            params,
        ).mappings().all()
        total = db.execute(
            text(f"SELECT COUNT(*) FROM indiamart_leads WHERE {clause}"),
            {k: v for k, v in params.items() if k not in {"limit", "offset"}},
        ).scalar()
        count_rows = db.execute(
            text("SELECT status, COUNT(*) FROM indiamart_leads GROUP BY status")
        ).fetchall()
    finally:
        db.close()

    return {
        "leads": [_public_lead(r) for r in rows],
        "total": int(total or 0),
        "counts": {str(r[0]): int(r[1]) for r in count_rows},
    }


def get_lead(lead_id: int) -> Optional[Dict[str, Any]]:
    if not ensure_schema():
        return None
    db = SessionLocal()
    try:
        row = db.execute(
            text(f"SELECT {_LEAD_COLUMNS} FROM indiamart_leads WHERE id = :lid"),
            {"lid": lead_id},
        ).mappings().first()
    finally:
        db.close()
    return _public_lead(row) if row else None


def update_lead(
    lead_id: int, *, status: Optional[str] = None, notes: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    if not ensure_schema():
        return None
    sets, params = [], {"lid": lead_id, "now": datetime.now()}
    if status:
        if status not in LEAD_STATUSES:
            raise ValueError(f"Unknown status '{status}'")
        sets.append("status = :status")
        params["status"] = status
    if notes is not None:
        sets.append("notes = :notes")
        params["notes"] = notes[:4000]
    if not sets:
        return get_lead(lead_id)

    db = SessionLocal()
    try:
        db.execute(
            text(
                f"UPDATE indiamart_leads SET {', '.join(sets)}, updated_at = :now "
                "WHERE id = :lid"
            ),
            params,
        )
        db.commit()
    finally:
        db.close()
    return get_lead(lead_id)


def record_call(lead_id: int) -> Optional[Dict[str, Any]]:
    """Log that somebody pressed Call.

    The dial itself happens on the admin's own phone via a tel: link — this only
    records that it was attempted, which is what turns the table into a worklist
    instead of a list. A lead still sitting at 'new' is one nobody has touched.
    """
    if not ensure_schema():
        return None
    db = SessionLocal()
    try:
        db.execute(
            text(
                "UPDATE indiamart_leads "
                "SET called_at = :now, call_count = call_count + 1, "
                "    status = CASE WHEN status = 'new' THEN 'contacted' ELSE status END, "
                "    updated_at = :now "
                "WHERE id = :lid"
            ),
            {"lid": lead_id, "now": datetime.now()},
        )
        db.commit()
    finally:
        db.close()
    return get_lead(lead_id)


# ── phone numbers ─────────────────────────────────────────────────────────────


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _best_number(lead: Dict[str, Any]) -> str:
    for field in ("sender_mobile", "sender_mobile_alt", "sender_phone"):
        digits = _digits(lead.get(field))
        if len(digits) >= 8:
            return digits
    return ""


def _whatsapp_number(lead: Dict[str, Any]) -> str:
    """E.164 without the '+', the way the WhatsApp Cloud API wants it.

    Indian numbers go through chat_service.normalize_phone so an IndiaMART lead
    and the same person's WhatsApp chat resolve to one session. Everything else
    is passed through as digits: normalize_phone assumes a 10-digit Indian
    subscriber number and would truncate a foreign one into a wrong number.
    """
    raw = _best_number(lead)
    if not raw:
        return ""
    iso = str(lead.get("sender_country_iso") or "").strip().upper()
    if iso and iso != "IN":
        return raw.lstrip("0")
    from services.chat_service import normalize_phone

    return normalize_phone(raw)


def _dial_number(lead: Dict[str, Any]) -> str:
    """What a tel: link should dial — the same number, in +E.164."""
    number = _whatsapp_number(lead)
    return f"+{number}" if number else ""


# ── the WhatsApp send ─────────────────────────────────────────────────────────


def _template_safe(value: str) -> str:
    """Meta rejects template parameters carrying newlines, tabs or 4+ spaces."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _resolve_product(product_id: int) -> Optional[Dict[str, Any]]:
    """Name, price, photo and slug for the product the admin picked.

    Resolved server-side from the catalogue rather than taken from the browser,
    for the same reason the agent product picker does it: the message quotes a
    price to a customer, and the price has to be the store's, not whatever the
    tab happened to be showing.
    """
    from services.marketing import products as mkt_products
    from services.product_catalogue import format_price

    light = mkt_products.by_ids([product_id])
    if not light:
        return None
    full = mkt_products.detail([product_id])
    record = light[0]
    detail = full[0] if full else {}

    image_url = record.get("image_url") or detail.get("image_url") or ""
    price = record.get("price_inr")
    return {
        "product_id": product_id,
        "name": _template_safe(record.get("name") or detail.get("name") or ""),
        "slug": str(detail.get("slug") or "").strip().strip("/"),
        "image_url": image_url,
        "price_text": format_price(price) if price is not None else "",
    }


def _looks_like_not_on_whatsapp(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if response is None:
        return False
    try:
        error = (response.json() or {}).get("error") or {}
    except Exception:
        return False
    return error.get("code") in _NOT_ON_WHATSAPP_CODES


def _error_detail(exc: Exception) -> str:
    """Meta's own message where there is one — a bare httpx string says nothing
    the admin can act on, and there is no server-log access from the dashboard."""
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            error = (response.json() or {}).get("error") or {}
            parts = [
                f"code={error['code']}" if error.get("code") else "",
                error.get("message") or "",
                (error.get("error_data") or {}).get("details") or "",
            ]
            joined = " | ".join(str(p) for p in parts if p)
            if joined:
                return joined
        except Exception:
            pass
    return str(exc)[:400]


def _mark_whatsapp(
    db: Session,
    lead_id: int,
    status: str,
    *,
    product: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    session_id: Optional[int] = None,
) -> None:
    db.execute(
        text(
            "UPDATE indiamart_leads SET whatsapp_status = :status, "
            "    whatsapp_sent_at = :now, whatsapp_error = :err, "
            "    whatsapp_product_id = COALESCE(:pid, whatsapp_product_id), "
            "    whatsapp_product_name = COALESCE(:pname, whatsapp_product_name), "
            "    chat_session_id = COALESCE(:sid, chat_session_id), "
            "    status = CASE WHEN status = 'new' AND :status = 'sent' "
            "                  THEN 'contacted' ELSE status END, "
            "    updated_at = :now "
            "WHERE id = :lid"
        ),
        {
            "lid": lead_id, "status": status, "now": datetime.now(),
            "err": (error or None) and str(error)[:500],
            "pid": (product or {}).get("product_id"),
            "pname": (product or {}).get("name"),
            "sid": session_id,
        },
    )
    db.commit()


async def send_product_template(
    lead_id: int, product_id: int, actor: str = ""
) -> Dict[str, Any]:
    """Send the approved `shop_now` template for one product to one lead.

    Same template, same buttons and the same chat tagging as the affiliate flow
    in services/affiliate_lead_poller.py — a customer who came from IndiaMART and
    one who came from an affiliate get an identical message and land in the same
    inbox, which is the point of not inventing a second path.

    The one thing that differs: there is no affiliate lead token to thread into
    the button URLs, so they carry the product slug alone. mtm-store resolves the
    product from the slug, so the links work; what is lost is only the affiliate
    attribution, which does not apply to an IndiaMART enquiry anyway.
    """
    if not ensure_schema():
        return {"ok": False, "message": "The IndiaMART lead table is unavailable."}

    lead = get_lead(lead_id)
    if not lead:
        return {"ok": False, "message": "That lead no longer exists."}

    phone = lead.get("whatsapp_number") or ""
    if not phone:
        return {"ok": False, "message": (
            "This enquiry has no usable phone number — IndiaMART masks the "
            "buyer's number on some lead types until you respond on their platform."
        )}

    product = _resolve_product(product_id)
    if not product:
        return {"ok": False, "message": "That product is not in the visible catalogue."}
    if not product["image_url"] or not product["price_text"] or not product["slug"]:
        return {"ok": False, "message": (
            f"“{product['name'] or product_id}” cannot be sent yet — the template "
            f"needs a photo, a price and a store page "
            f"(photo={bool(product['image_url'])}, price={bool(product['price_text'])}, "
            f"page={bool(product['slug'])})."
        )}

    db = SessionLocal()
    try:
        # Claim, so a double-click cannot become two marketing templates to the
        # same buyer seconds apart — Meta's per-recipient pacing cap (131049) is
        # unforgiving about exactly that.
        now = datetime.now()
        cutoff = now - timedelta(seconds=SEND_DEBOUNCE_SECONDS)
        # A 'sending' row older than this was orphaned — the process died between
        # the claim and the result. Without the escape hatch that lead could never
        # be messaged again, and nothing on screen would say why.
        stale = now - timedelta(minutes=5)
        claimed = db.execute(
            text(
                "UPDATE indiamart_leads SET whatsapp_status = 'sending', "
                "updated_at = :now WHERE id = :lid "
                "AND (whatsapp_status <> 'sending' OR updated_at < :stale) "
                "AND (whatsapp_sent_at IS NULL OR whatsapp_sent_at < :cutoff)"
            ),
            {"lid": lead_id, "now": now, "cutoff": cutoff, "stale": stale},
        )
        db.commit()
        if claimed.rowcount != 1:
            return {"ok": False, "message": (
                "A message to this lead is already going out. Give it a few "
                "seconds before sending another."
            )}
    finally:
        db.close()

    from services.whatsapp_service import send_shop_now_template

    slug = product["slug"]
    try:
        response = await send_shop_now_template(
            to=phone,
            image_url=product["image_url"],
            product_name=product["name"] or "this product",
            offer_price=product["price_text"],
            order_now_suffix=f"{slug}?buy=1",
            view_details_suffix=slug,
        )
    except Exception as exc:
        status = "not_on_whatsapp" if _looks_like_not_on_whatsapp(exc) else "failed"
        detail = _error_detail(exc)
        logger.warning("indiamart: shop_now send failed for lead %s (%s): %s",
                       lead_id, status, detail)
        db = SessionLocal()
        try:
            _mark_whatsapp(db, lead_id, status, product=product, error=detail)
        finally:
            db.close()
        return {"ok": False, "whatsapp_status": status, "message": detail}

    # send_template_message returns {"status": "skipped"} instead of raising when
    # the WhatsApp credentials are missing. Treating that as success would report
    # a message the customer never received.
    if (response or {}).get("status") == "skipped":
        detail = f"WhatsApp is not configured on the server ({(response or {}).get('reason')})."
        db = SessionLocal()
        try:
            _mark_whatsapp(db, lead_id, "failed", product=product, error=detail)
        finally:
            db.close()
        return {"ok": False, "whatsapp_status": "failed", "message": detail}

    wa_id = (response or {}).get("messages", [{}])[0].get("id")

    from services.chat_service import (
        ensure_chat_session_columns, get_or_create_session, save_message,
    )

    session_id = None
    db = SessionLocal()
    try:
        ensure_chat_session_columns(db)
        session = get_or_create_session(db, phone, lead.get("sender_name") or "")
        session_id = session["id"]
        db.execute(
            text(
                "UPDATE chat_sessions SET lead_source = 'indiamart', "
                "indiamart_lead_id = :lid, updated_at = :now WHERE id = :sid"
            ),
            {"lid": lead_id, "now": datetime.now(), "sid": session_id},
        )
        db.commit()
        save_message(
            db, session_id, "system",
            f"[template:shop_now] {product['name']} / {product['price_text']} "
            f"(IndiaMART lead {lead['unique_query_id']})",
            wa_message_id=wa_id,
            meta={
                "flow": "indiamart_shop_now",
                "indiamart_lead_id": lead_id,
                "unique_query_id": lead["unique_query_id"],
                "product_id": product_id,
                "sent_by": actor,
            },
        )
        _mark_whatsapp(db, lead_id, "sent", product=product, session_id=session_id)
    except Exception:
        # The message HAS gone out at this point. Failing to tag the chat must not
        # report a send that happened as a send that did not.
        logger.warning("indiamart: could not tag the chat for lead %s", lead_id,
                       exc_info=True)
        db.rollback()
        try:
            _mark_whatsapp(db, lead_id, "sent", product=product)
        except Exception:
            logger.debug("indiamart: could not mark lead %s sent", lead_id, exc_info=True)
    finally:
        db.close()

    logger.info("indiamart: shop_now sent for lead %s to %s (product=%s)",
                lead_id, phone, product_id)
    return {
        "ok": True, "whatsapp_status": "sent", "wa_message_id": wa_id,
        "chat_session_id": session_id,
        "message": f"Sent “{product['name']}” to {lead.get('sender_name') or phone}.",
        "lead": get_lead(lead_id),
    }
