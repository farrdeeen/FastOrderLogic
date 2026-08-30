"""
services/calling/store.py
─────────────────────────
MySQL persistence and the authoritative call state machine.

WHY MYSQL AND NOT MEMORY
    The backend runs under `gunicorn --workers 2`. A call held in one worker's
    process memory is invisible to the other, so a staff browser connected to
    worker B would never see the call that arrived on worker A — roughly half the
    time, at random. Every live surface in this app already learned that
    (services/marketing/store.py, routes/orders.py). So the call row IS the state,
    and every worker reads the same row.

WHY THAT ALSO GIVES FIRST-ANSWER-WINS FOR FREE
    `transition()` is one statement:

        UPDATE calls SET status = :to WHERE id = :id AND status IN (:from...)

    InnoDB serialises the row. Exactly one of N concurrent answer attempts gets
    rowcount 1; every other gets 0 and is told REJECTED_ALREADY_ANSWERED. No
    locks to acquire, no leader to elect, no lease to expire — and it is correct
    across workers, across processes and across machines. The same statement is
    what makes takeover single-winner.

FOUR TABLES
    calls                 one row per call: state machine, timings, recording
                          metadata, summary/intent/outcome.
    call_events           append-only log — transcript lines, tool calls, device
                          ring/silence/answer, takeover, latency marks, WhatsApp
                          sends. This is both the live feed and the history, which
                          is why there is no separate transcript table or file.
    calling_devices       staff presence (web/android/desktop).
    calling_integrations  SIM gateways AND Asterisk, one shape; secrets Fernet-
                          encrypted through the existing services/marketing/crypto.

Self-provisioning behind a lock, copied from services/brain_db.py — two workers
booting together would otherwise race on the DDL.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import bindparam, text

from database import SessionLocal

logger = logging.getLogger(__name__)

# ── State machine ─────────────────────────────────────────────────────────────

INCOMING = "INCOMING"
AI_ANSWERING = "AI_ANSWERING"
AI_ACTIVE = "AI_ACTIVE"
HUMAN_REQUESTED = "HUMAN_REQUESTED"
HUMAN_RINGING = "HUMAN_RINGING"
HUMAN_ACTIVE = "HUMAN_ACTIVE"
ENDED = "ENDED"
MISSED = "MISSED"
DECLINED = "DECLINED"
FAILED = "FAILED"
TRANSFERRED = "TRANSFERRED"
DISCONNECTED = "DISCONNECTED"

TERMINAL = {ENDED, MISSED, DECLINED, FAILED, DISCONNECTED}

#: The complete, documented transition table. `transition()` refuses anything not
#: listed here, so an illegal move is a 409 rather than a corrupted call.
ALLOWED: Dict[str, set] = {
    INCOMING:        {AI_ANSWERING, HUMAN_REQUESTED, MISSED, FAILED, ENDED},
    AI_ANSWERING:    {AI_ACTIVE, FAILED, ENDED, DISCONNECTED},
    AI_ACTIVE:       {HUMAN_REQUESTED, HUMAN_ACTIVE, ENDED, DISCONNECTED, FAILED},
    # HUMAN_ACTIVE is reachable here as well as from HUMAN_RINGING: a staff member
    # watching the monitor may hit TAKE OVER in the moment between the request and
    # the devices ringing, and that should work rather than 409.
    HUMAN_REQUESTED: {HUMAN_RINGING, HUMAN_ACTIVE, AI_ACTIVE, DECLINED, ENDED, DISCONNECTED},
    HUMAN_RINGING:   {HUMAN_ACTIVE, DECLINED, MISSED, ENDED, DISCONNECTED},
    HUMAN_ACTIVE:    {ENDED, TRANSFERRED, DISCONNECTED, AI_ACTIVE},
    TRANSFERRED:     {ENDED, DISCONNECTED},
    ENDED:           set(),
    MISSED:          set(),
    DECLINED:        set(),
    FAILED:          set(),
    DISCONNECTED:    set(),
}

#: Presence states. Only AVAILABLE devices are rung.
ONLINE, AVAILABLE, BUSY, OFFLINE = "ONLINE", "AVAILABLE", "BUSY", "OFFLINE"

#: A device that has not heartbeat within this many seconds is treated as gone.
DEVICE_STALE_SECONDS = 45


# ── Schema ────────────────────────────────────────────────────────────────────

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS calls (
        id                VARCHAR(36)  NOT NULL,
        external_call_id  VARCHAR(120) NULL,
        provider          VARCHAR(24)  NOT NULL DEFAULT 'test',
        direction         VARCHAR(12)  NOT NULL DEFAULT 'inbound',
        mode              VARCHAR(12)  NOT NULL DEFAULT 'test',
        caller_number     VARCHAR(24)  NULL,
        customer_id       INT          NULL,
        customer_name     VARCHAR(160) NULL,
        status            VARCHAR(24)  NOT NULL DEFAULT 'INCOMING',
        scenario          VARCHAR(40)  NULL,
        language          VARCHAR(8)   NULL,
        intent            VARCHAR(80)  NULL,
        outcome           VARCHAR(40)  NULL,
        summary           TEXT         NULL,
        order_id          VARCHAR(64)  NULL,
        answered_by       VARCHAR(64)  NULL,
        answered_by_name  VARCHAR(160) NULL,
        answered_device   VARCHAR(64)  NULL,
        takeover_reason   VARCHAR(400) NULL,
        created_at        DATETIME     NOT NULL,
        ai_started_at     DATETIME     NULL,
        human_requested_at DATETIME    NULL,
        human_answered_at DATETIME     NULL,
        ended_at          DATETIME     NULL,
        duration_sec      INT          NULL,
        recording_path    VARCHAR(400) NULL,
        recording_bytes   INT          NULL,
        recording_mime    VARCHAR(60)  NULL,
        recording_sha256  CHAR(64)     NULL,
        recording_seconds INT          NULL,
        audio_token       VARCHAR(64)  NULL,
        bridge_id         VARCHAR(64)  NULL,
        updated_at        DATETIME     NOT NULL,
        PRIMARY KEY (id),
        KEY idx_calls_status (status),
        KEY idx_calls_created (created_at),
        KEY idx_calls_phone (caller_number)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS call_events (
        id          BIGINT       NOT NULL AUTO_INCREMENT,
        call_id     VARCHAR(36)  NOT NULL,
        event_type  VARCHAR(32)  NOT NULL,
        speaker     VARCHAR(16)  NULL,
        text        MEDIUMTEXT   NULL,
        staff_id    VARCHAR(64)  NULL,
        device_id   VARCHAR(64)  NULL,
        latency_ms  INT          NULL,
        meta        LONGTEXT     NULL,
        created_at  DATETIME(3)  NOT NULL,
        PRIMARY KEY (id),
        KEY idx_call_events_call (call_id, id),
        KEY idx_call_events_type (event_type, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS calling_devices (
        device_id   VARCHAR(64)  NOT NULL,
        staff_id    VARCHAR(64)  NOT NULL,
        staff_name  VARCHAR(160) NULL,
        device_type VARCHAR(16)  NOT NULL DEFAULT 'web',
        platform    VARCHAR(120) NULL,
        push_token  VARCHAR(400) NULL,
        status      VARCHAR(16)  NOT NULL DEFAULT 'ONLINE',
        sip_extension VARCHAR(32) NULL,
        last_seen   DATETIME     NOT NULL,
        created_at  DATETIME     NOT NULL,
        PRIMARY KEY (device_id),
        KEY idx_calling_devices_staff (staff_id),
        KEY idx_calling_devices_live (status, last_seen)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS calling_integrations (
        id             VARCHAR(36)  NOT NULL,
        kind           VARCHAR(16)  NOT NULL,
        ext_id         VARCHAR(120) NULL,
        name           VARCHAR(120) NOT NULL,
        enabled        TINYINT(1)   NOT NULL DEFAULT 1,
        config         LONGTEXT     NULL,
        secret_enc     LONGTEXT     NULL,
        status         VARCHAR(24)  NOT NULL DEFAULT 'DISCONNECTED',
        telemetry      LONGTEXT     NULL,
        last_seen      DATETIME     NULL,
        last_tested_at DATETIME     NULL,
        last_error     VARCHAR(500) NULL,
        created_at     DATETIME     NOT NULL,
        updated_at     DATETIME     NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uq_calling_integrations_ext (kind, ext_id),
        KEY idx_calling_integrations_kind (kind, enabled)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
)

#: Columns added to `calls` after the table first shipped. CREATE TABLE IF NOT
#: EXISTS is a no-op on an existing table, so a new column needs its own
#: idempotent ALTER — the same pattern services/freight_sync.ensure_column() uses.
#: Adding a name here is the whole migration.
_ADDED_COLUMNS = (
    ("calls", "language", "VARCHAR(8) NULL"),
    # The staff member's softphone extension. Real call audio goes to a
    # softphone, not the browser — see services/calling/asterisk.py.
    ("calling_devices", "sip_extension", "VARCHAR(32) NULL"),
    # The AudioSocket handshake token. In a dict it was invisible to the OTHER
    # gunicorn worker, and Asterisk's connection lands on whichever the kernel
    # picks — so roughly half of all calls would have been dropped as "unknown
    # token". Same reason everything else here is in MySQL.
    ("calls", "audio_token", "VARCHAR(64) NULL"),
    # The Asterisk bridge both legs must join. It lived in a per-process dict, so
    # the worker that answered the staff leg could not see the bridge the worker
    # that answered the caller had made — and each leg ended up alone in its own
    # bridge, connected to nothing.
    ("calls", "bridge_id", "VARCHAR(64) NULL"),
)

_schema_lock = threading.Lock()
_schema_ready = False


def _add_missing_columns(db) -> None:
    for table, column, spec in _ADDED_COLUMNS:
        try:
            exists = db.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
                ),
                {"t": table, "c": column},
            ).scalar()
            if not exists:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {spec}"))
                logger.info("calling: added %s.%s", table, column)
        except Exception as exc:
            logger.warning("calling: could not add %s.%s: %s", table, column, exc)


def ensure_schema() -> bool:
    """Create the four tables if absent (idempotent, once per process).

    Returns False and logs rather than raising: the calling module must degrade,
    never take the rest of the app down with it."""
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
                _add_missing_columns(db)
                db.commit()
            finally:
                db.close()
            _schema_ready = True
            logger.info("calling: schema ready (calls, call_events, calling_devices, calling_integrations)")
            return True
        except Exception as exc:
            logger.error("calling: schema provisioning failed: %s", exc)
            return False


def now() -> datetime:
    """One clock for the whole module — server local time, same as routes/chat.py."""
    return datetime.now()


def _json(value, default=None):
    if not value:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def _row(row) -> Optional[dict]:
    return dict(row._mapping) if row is not None else None


# ── Version stamp (what the websocket carries) ────────────────────────────────

def version(db=None) -> int:
    """A monotonic number that moves whenever anything happens on a call.

    It is `MAX(call_events.id)` — every state change, transcript line, tool call
    and device action writes an event, so there is nothing to keep in step and no
    extra table. MySQL answers MAX() on an auto-increment primary key from the
    index, so this is one seek.

    Pass `db` when the caller already holds a session. The engine runs with
    pool_pre_ping, so every checkout costs an extra SELECT 1 — on the endpoints
    that return the version alongside other data, borrowing the open session
    halves the round trips."""
    if not ensure_schema():
        return 0
    own = db is None
    try:
        db = db or SessionLocal()
        try:
            row = db.execute(text("SELECT COALESCE(MAX(id), 0) FROM call_events")).first()
            return int(row[0] or 0)
        finally:
            if own:
                db.close()
    except Exception as exc:
        logger.debug("calling: version probe failed: %s", exc)
        return 0


# ── Events ────────────────────────────────────────────────────────────────────

def add_event(
    call_id: str,
    event_type: str,
    *,
    speaker: Optional[str] = None,
    body: Optional[str] = None,
    staff_id: Optional[str] = None,
    device_id: Optional[str] = None,
    latency_ms: Optional[int] = None,
    meta: Optional[dict] = None,
    db=None,
) -> int:
    """Append one event. Returns its id (which is also the new version)."""
    ensure_schema()
    own = db is None
    db = db or SessionLocal()
    try:
        result = db.execute(
            text(
                "INSERT INTO call_events "
                "(call_id, event_type, speaker, text, staff_id, device_id, latency_ms, meta, created_at) "
                "VALUES (:cid, :et, :sp, :tx, :sid, :did, :lat, :meta, :now)"
            ),
            {
                "cid": call_id,
                "et": event_type,
                "sp": speaker,
                "tx": body,
                "sid": staff_id,
                "did": device_id,
                "lat": latency_ms,
                "meta": json.dumps(meta, ensure_ascii=False, default=str) if meta else None,
                "now": now(),
            },
        )
        if own:
            db.commit()
        return int(result.lastrowid or 0)
    except Exception as exc:
        logger.warning("calling: add_event(%s/%s) failed: %s", call_id, event_type, exc)
        return 0
    finally:
        if own:
            db.close()


def events_with_version(call_id: str, after_id: int = 0, limit: int = 500) -> tuple:
    """The feed AND the version stamp, on one connection.

    Every open call panel calls this on every change, so it is the hottest
    per-call path there is; two separate sessions meant two pool pre-pings for
    what is two index reads."""
    ensure_schema()
    db = SessionLocal()
    try:
        return events(call_id, after_id, limit, db=db), version(db)
    finally:
        db.close()


def events(call_id: str, after_id: int = 0, limit: int = 500, db=None) -> List[dict]:
    ensure_schema()
    own = db is None
    db = db or SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT * FROM call_events WHERE call_id = :cid AND id > :after "
                "ORDER BY id ASC LIMIT :lim"
            ),
            {"cid": call_id, "after": after_id, "lim": limit},
        ).fetchall()
    finally:
        if own:
            db.close()
    out = []
    for row in rows:
        item = dict(row._mapping)
        item["meta"] = _json(item.get("meta"), {})
        out.append(item)
    return out


def transcript(call_id: str) -> List[dict]:
    """The call transcript — the `transcript` events, in order.

    There is no transcript file and no transcript table on purpose: a second copy
    is a second thing that can disagree with the first."""
    return [
        {"speaker": e["speaker"], "text": e["text"], "at": e["created_at"]}
        for e in events(call_id, limit=2000)
        if e["event_type"] == "transcript"
    ]


# ── Calls ─────────────────────────────────────────────────────────────────────

def create_call(
    *,
    caller_number: str,
    provider: str = "test",
    mode: str = "test",
    direction: str = "inbound",
    external_call_id: Optional[str] = None,
    scenario: Optional[str] = None,
    customer_id: Optional[int] = None,
    customer_name: Optional[str] = None,
    language: Optional[str] = None,
) -> dict:
    ensure_schema()
    call_id = uuid.uuid4().hex
    stamp = now()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO calls (id, external_call_id, provider, direction, mode, "
                "caller_number, customer_id, customer_name, status, scenario, language, "
                "created_at, updated_at) "
                "VALUES (:id, :ext, :prov, :dir, :mode, :num, :cid, :cname, :st, :scen, :lang, "
                ":now, :now)"
            ),
            {
                "id": call_id, "ext": external_call_id, "prov": provider, "dir": direction,
                "mode": mode, "num": caller_number, "cid": customer_id, "cname": customer_name,
                "st": INCOMING, "scen": scenario, "lang": language, "now": stamp,
            },
        )
        db.commit()
        add_event(call_id, "call.incoming", meta={"caller_number": caller_number, "mode": mode}, db=db)
        db.commit()
    finally:
        db.close()
    return get_call(call_id)


def get_call(call_id: str) -> Optional[dict]:
    ensure_schema()
    db = SessionLocal()
    try:
        return _row(db.execute(text("SELECT * FROM calls WHERE id = :id"), {"id": call_id}).first())
    finally:
        db.close()


def transition(call_id: str, to: str, frm: Optional[Sequence[str]] = None) -> bool:
    """Atomically move a call. Returns True only for the caller that won.

    `frm` defaults to every state from which `to` is reachable. This ONE statement
    is what makes first-answer-wins and single-takeover race-safe: InnoDB
    serialises the row update, so of N simultaneous callers exactly one sees
    rowcount 1 and the rest see 0.
    """
    ensure_schema()
    candidates = list(frm) if frm else list(ALLOWED)
    # ALLOWED is authoritative even when the caller names its own sources, so an
    # illegal move cannot be smuggled in by passing `frm`.
    sources = [s for s in candidates if to in ALLOWED.get(s, set())]
    if not sources:
        return False
    stamp = now()
    sets = ["status = :to", "updated_at = :now"]
    params: Dict[str, Any] = {"id": call_id, "to": to, "now": stamp}
    if to == AI_ANSWERING:
        sets.append("ai_started_at = COALESCE(ai_started_at, :now)")
    elif to == HUMAN_REQUESTED:
        sets.append("human_requested_at = COALESCE(human_requested_at, :now)")
    elif to == HUMAN_ACTIVE:
        sets.append("human_answered_at = COALESCE(human_answered_at, :now)")
    elif to in TERMINAL:
        sets.append("ended_at = COALESCE(ended_at, :now)")
        sets.append("duration_sec = COALESCE(duration_sec, TIMESTAMPDIFF(SECOND, created_at, :now))")

    placeholders = ", ".join(f":s{i}" for i in range(len(sources)))
    for i, source in enumerate(sources):
        params[f"s{i}"] = source

    db = SessionLocal()
    try:
        result = db.execute(
            text(
                f"UPDATE calls SET {', '.join(sets)} "
                f"WHERE id = :id AND status IN ({placeholders})"
            ),
            params,
        )
        won = result.rowcount == 1
        db.commit()
    except Exception as exc:
        logger.warning("calling: transition(%s -> %s) failed: %s", call_id, to, exc)
        return False
    finally:
        db.close()
    return won


def update_call(call_id: str, **fields) -> None:
    """Set non-state columns. Deliberately cannot write `status` — every status
    change goes through transition()."""
    fields.pop("status", None)
    if not fields:
        return
    ensure_schema()
    fields["updated_at"] = now()
    assignments = ", ".join(f"{k} = :{k}" for k in fields)
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE calls SET {assignments} WHERE id = :id"), {**fields, "id": call_id})
        db.commit()
    except Exception as exc:
        logger.warning("calling: update_call(%s) failed: %s", call_id, exc)
    finally:
        db.close()


def ari_lease(worker: str, ttl_seconds: int = 45) -> bool:
    """True for the ONE worker that owns the ARI event stream.

    Asterisk delivers every Stasis event to every subscribed websocket, and both
    gunicorn workers subscribe. So each event was handled twice: two call rows
    raced, two bridges were built for one call, and the legs were split between
    them. A lease makes exactly one worker act on events; the other stays
    connected and idle, ready to take over within a TTL if it dies.

    Same shape as the other schedulers in this app — a claim row with a watermark,
    not GET_LOCK, because a pooled connection can drop a lock without noticing."""
    ensure_schema()
    from services import brain_db

    key = "calling_ari_owner"
    now_ts = now()
    try:
        current = brain_db.get_json(key, None) or {}
        held_by = current.get("worker")
        since = current.get("at")
        fresh = False
        if since:
            try:
                fresh = (now_ts - datetime.fromisoformat(since)).total_seconds() < ttl_seconds
            except Exception:
                fresh = False
        if fresh and held_by != worker:
            return False
        brain_db.set_json(key, {"worker": worker, "at": now_ts.isoformat()}, bump=False)
        return True
    except Exception as exc:
        logger.warning("calling: ARI lease check failed (%s) — standing down", exc)
        return False


def call_by_audio_token(token: str) -> Optional[dict]:
    """Which call an incoming AudioSocket connection belongs to."""
    ensure_schema()
    db = SessionLocal()
    try:
        return _row(db.execute(
            text("SELECT * FROM calls WHERE audio_token = :t LIMIT 1"), {"t": token}
        ).first())
    finally:
        db.close()


def active_calls() -> List[dict]:
    ensure_schema()
    live = [INCOMING, AI_ANSWERING, AI_ACTIVE, HUMAN_REQUESTED, HUMAN_RINGING, HUMAN_ACTIVE, TRANSFERRED]
    placeholders = ", ".join(f":s{i}" for i in range(len(live)))
    params = {f"s{i}": s for i, s in enumerate(live)}
    db = SessionLocal()
    try:
        rows = db.execute(
            text(f"SELECT * FROM calls WHERE status IN ({placeholders}) ORDER BY created_at DESC LIMIT 50"),
            params,
        ).fetchall()
        return [dict(r._mapping) for r in rows]
    finally:
        db.close()


#: What the History table actually renders. get_call() still returns the row in
#: full for the detail dialog.
_CALL_LIST_COLUMNS = (
    "id, caller_number, customer_name, created_at, duration_sec, language, "
    "answered_by, answered_by_name, order_id, recording_path, outcome, status, mode, provider"
)


def list_calls(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    phone: Optional[str] = None,
    customer: Optional[str] = None,
    handled_by: Optional[str] = None,      # ai | human
    outcome: Optional[str] = None,
    answered: Optional[str] = None,        # answered | missed
    takeover: Optional[bool] = None,
    with_order: Optional[bool] = None,
    mode: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> List[dict]:
    ensure_schema()
    where = ["1 = 1"]
    params: Dict[str, Any] = {"lim": max(1, min(int(limit or 100), 500)), "off": max(0, int(offset or 0))}
    if date_from:
        where.append("created_at >= :dfrom"); params["dfrom"] = date_from
    if date_to:
        where.append("created_at < DATE_ADD(:dto, INTERVAL 1 DAY)"); params["dto"] = date_to
    if phone:
        where.append("caller_number LIKE :phone"); params["phone"] = f"%{phone.strip()}%"
    if customer:
        where.append("customer_name LIKE :cust"); params["cust"] = f"%{customer.strip()}%"
    if handled_by == "human":
        where.append("human_answered_at IS NOT NULL")
    elif handled_by == "ai":
        where.append("human_answered_at IS NULL AND ai_started_at IS NOT NULL")
    if outcome:
        where.append("outcome = :outcome"); params["outcome"] = outcome
    if answered == "missed":
        where.append("status IN ('MISSED', 'DECLINED')")
    elif answered == "answered":
        where.append("status NOT IN ('MISSED', 'DECLINED', 'FAILED')")
    if takeover is True:
        where.append("human_answered_at IS NOT NULL")
    elif takeover is False:
        where.append("human_answered_at IS NULL")
    if with_order is True:
        where.append("order_id IS NOT NULL AND order_id <> ''")
    elif with_order is False:
        where.append("(order_id IS NULL OR order_id = '')")
    if mode:
        where.append("mode = :mode"); params["mode"] = mode

    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                # Named columns, not SELECT * : this is a 100-row list and the
                # star dragged `summary` (TEXT) across the wire for every row plus
                # audio_token and recording_sha256, none of which the table
                # renders and the last two of which have no business in a browser.
                f"SELECT {_CALL_LIST_COLUMNS} FROM calls WHERE {' AND '.join(where)} "
                "ORDER BY created_at DESC LIMIT :lim OFFSET :off"
            ),
            params,
        ).fetchall()
        return [dict(r._mapping) for r in rows]
    finally:
        db.close()


# ── Devices / presence ────────────────────────────────────────────────────────

def upsert_device(
    device_id: str,
    staff_id: str,
    *,
    staff_name: str = "",
    device_type: str = "web",
    platform: str = "",
    push_token: str = "",
    status: str = ONLINE,
    sip_extension: str = "",
) -> None:
    ensure_schema()
    stamp = now()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO calling_devices "
                "(device_id, staff_id, staff_name, device_type, platform, push_token, status, "
                "sip_extension, last_seen, created_at) "
                "VALUES (:did, :sid, :name, :dtype, :plat, :tok, :st, :ext, :now, :now) "
                "ON DUPLICATE KEY UPDATE staff_id = VALUES(staff_id), staff_name = VALUES(staff_name), "
                "device_type = VALUES(device_type), platform = VALUES(platform), "
                "push_token = COALESCE(NULLIF(VALUES(push_token), ''), push_token), "
                "status = VALUES(status), "
                "sip_extension = COALESCE(NULLIF(VALUES(sip_extension), ''), sip_extension), "
                "last_seen = VALUES(last_seen)"
            ),
            {
                "did": device_id, "sid": staff_id, "name": staff_name or None,
                "dtype": device_type, "plat": platform or None, "tok": push_token or "",
                "st": status, "ext": sip_extension or "", "now": stamp,
            },
        )
        db.commit()
    except Exception as exc:
        logger.warning("calling: upsert_device(%s) failed: %s", device_id, exc)
    finally:
        db.close()


def available_devices() -> List[dict]:
    """Devices eligible to be rung: AVAILABLE and heartbeating.

    The staleness cut is what "detect dead connections" means here — a browser
    that was closed without a clean unregister stops heartbeating and drops out
    on its own, so a dead tab can never swallow a call."""
    ensure_schema()
    cutoff = now() - timedelta(seconds=DEVICE_STALE_SECONDS)
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT * FROM calling_devices WHERE status = :st AND last_seen >= :cut "
                "ORDER BY last_seen DESC"
            ),
            {"st": AVAILABLE, "cut": cutoff},
        ).fetchall()
        return [dict(r._mapping) for r in rows]
    finally:
        db.close()


def list_devices() -> List[dict]:
    """Every known device, with dead ones reported as OFFLINE rather than stale."""
    ensure_schema()
    cutoff = now() - timedelta(seconds=DEVICE_STALE_SECONDS)
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT * FROM calling_devices ORDER BY last_seen DESC LIMIT 200")
        ).fetchall()
    finally:
        db.close()
    out = []
    for row in rows:
        item = dict(row._mapping)
        if item["last_seen"] < cutoff:
            item["status"] = OFFLINE
        out.append(item)
    return out


def claim_extension(staff_id: str, candidates: List[str]) -> Optional[str]:
    """Give this staff member a softphone extension, reusing theirs if they have one.

    Making people type an extension was friction with a silent failure at the end
    of it: leave it blank and the softphone simply never registers, with a button
    greyed out and no explanation. The server knows every extension and every
    staff member, so it hands one out.

    ponytail: last-write-wins on a tie. Two staff claiming their FIRST extension in
    the same instant could land on the same number; with max_contacts=3 both still
    register and both ring, which is degraded rather than broken. Worth a real lock
    only if there are ever more staff than extensions to go round.
    """
    ensure_schema()
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT staff_id, sip_extension FROM calling_devices "
                 "WHERE sip_extension IS NOT NULL AND sip_extension <> ''")
        ).fetchall()
        mine = sorted({r[1] for r in rows if r[0] == staff_id})
        chosen = mine[0] if mine else None
        if not chosen:
            taken = {r[1] for r in rows}
            chosen = next((c for c in candidates if c not in taken), None)
        if not chosen:
            return None

        # ALWAYS write it back, even when this staff member already had one.
        # Returning early here is what broke every call: a browser reload mints a
        # NEW device row with a blank extension, that row is the one the ring
        # logic reads, and a blank extension means dial_staff is never called at
        # all. The UI rang — that is only a database event — while no SIP leg was
        # ever created, so there was nothing to put in the bridge and nothing to
        # hear. Cheap statement, and it keeps every device this person owns in
        # step.
        db.execute(
            text("UPDATE calling_devices SET sip_extension = :ext WHERE staff_id = :sid"),
            {"ext": chosen, "sid": staff_id},
        )
        db.commit()
        return chosen
    except Exception as exc:
        logger.warning("calling: claim_extension(%s) failed: %s", staff_id, exc)
        return None
    finally:
        db.close()


def drop_device(device_id: str) -> None:
    ensure_schema()
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM calling_devices WHERE device_id = :did"), {"did": device_id})
        db.commit()
    except Exception as exc:
        logger.warning("calling: drop_device(%s) failed: %s", device_id, exc)
    finally:
        db.close()


def device_call_state(call_id: str) -> Dict[str, str]:
    """Per-device ring state for a call, folded from its events.

    ringing → silenced / declined / answered. Later events win, which is exactly
    the ordering the events table already gives us."""
    state: Dict[str, str] = {}
    for event in events(call_id, limit=2000):
        did = event.get("device_id")
        if not did:
            continue
        kind = event["event_type"]
        if kind == "call.device_ringing":
            state[did] = "ringing"
        elif kind == "call.device_silenced":
            state[did] = "silenced"
        elif kind == "call.device_declined":
            state[did] = "declined"
        elif kind == "call.device_answered":
            state[did] = "answered"
    return state


# ── Integrations (SIM gateways + Asterisk) ────────────────────────────────────

def save_integration(
    *,
    kind: str,
    name: str,
    config: dict,
    secret: Optional[dict] = None,
    ext_id: Optional[str] = None,
    enabled: bool = True,
    integration_id: Optional[str] = None,
) -> str:
    """Create or update one integration. Secrets go through Fernet, never plaintext."""
    ensure_schema()
    from services.marketing import crypto

    secret_enc = crypto.encrypt(secret) if secret else None
    stamp = now()
    iid = integration_id or uuid.uuid4().hex
    db = SessionLocal()
    try:
        if integration_id:
            sets = [
                "name = :name", "config = :cfg", "enabled = :en",
                "ext_id = :ext", "updated_at = :now",
            ]
            params = {
                "id": iid, "name": name, "cfg": json.dumps(config, ensure_ascii=False),
                "en": 1 if enabled else 0, "ext": ext_id, "now": stamp,
            }
            # An update that carries no new secret keeps the stored one — the UI
            # never round-trips a password back to the browser, so a blank field
            # means "unchanged", not "erase".
            if secret_enc:
                sets.append("secret_enc = :sec")
                params["sec"] = secret_enc
            db.execute(text(f"UPDATE calling_integrations SET {', '.join(sets)} WHERE id = :id"), params)
        else:
            db.execute(
                text(
                    "INSERT INTO calling_integrations "
                    "(id, kind, ext_id, name, enabled, config, secret_enc, status, created_at, updated_at) "
                    "VALUES (:id, :kind, :ext, :name, :en, :cfg, :sec, :st, :now, :now)"
                ),
                {
                    "id": iid, "kind": kind, "ext": ext_id, "name": name,
                    "en": 1 if enabled else 0,
                    "cfg": json.dumps(config, ensure_ascii=False),
                    "sec": secret_enc, "st": "DISCONNECTED", "now": stamp,
                },
            )
        db.commit()
    finally:
        db.close()
    return iid


def list_integrations(kind: Optional[str] = None, *, include_secrets: bool = False) -> List[dict]:
    """Integrations for the UI. `secret_enc` is stripped unless explicitly asked
    for by server-side code — it must never reach a browser or a log."""
    ensure_schema()
    db = SessionLocal()
    try:
        if kind:
            rows = db.execute(
                text("SELECT * FROM calling_integrations WHERE kind = :k ORDER BY created_at"),
                {"k": kind},
            ).fetchall()
        else:
            rows = db.execute(
                text("SELECT * FROM calling_integrations ORDER BY kind, created_at")
            ).fetchall()
    finally:
        db.close()

    return [_integration_row(row, include_secrets) for row in rows]


def _integration_row(row, include_secrets: bool = False) -> dict:
    item = dict(row._mapping)
    item["config"] = _json(item.get("config"), {})
    item["telemetry"] = _json(item.get("telemetry"), {})
    item["enabled"] = bool(item.get("enabled"))
    if not include_secrets:
        item.pop("secret_enc", None)
    return item


def get_integration(integration_id: str, *, include_secrets: bool = False) -> Optional[dict]:
    for item in list_integrations(include_secrets=include_secrets):
        if item["id"] == integration_id:
            return item
    return None


def integration_secret(integration_id: str) -> dict:
    from services.marketing import crypto

    row = get_integration(integration_id, include_secrets=True)
    if not row:
        return {}
    return crypto.decrypt(row.get("secret_enc"), {}) or {}


def delete_integration(integration_id: str) -> None:
    ensure_schema()
    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM calling_integrations WHERE id = :id"), {"id": integration_id})
        db.commit()
    finally:
        db.close()


def integration_status(integration_id: str, status: str, *, error: str = "", tested: bool = False) -> None:
    ensure_schema()
    stamp = now()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "UPDATE calling_integrations SET status = :st, last_error = :err, "
                "last_tested_at = CASE WHEN :tested THEN :now ELSE last_tested_at END, "
                "updated_at = :now WHERE id = :id"
            ),
            {"id": integration_id, "st": status, "err": (error or "")[:500] or None,
             "tested": 1 if tested else 0, "now": stamp},
        )
        db.commit()
    finally:
        db.close()


def gateway_heartbeat(ext_id: str, telemetry: dict) -> Optional[str]:
    """Record a SIM gateway's heartbeat. Returns the integration id, or None when
    the gateway has never registered — an unknown gateway is refused, not created."""
    ensure_schema()
    stamp = now()
    db = SessionLocal()
    try:
        result = db.execute(
            text(
                "UPDATE calling_integrations SET telemetry = :tel, status = :st, "
                "last_seen = :now, updated_at = :now, last_error = :err "
                "WHERE kind = 'gateway' AND ext_id = :ext"
            ),
            {
                "tel": json.dumps(telemetry, ensure_ascii=False, default=str),
                "st": "CONNECTED", "now": stamp, "ext": ext_id,
                "err": (str(telemetry.get("error") or "") or None),
            },
        )
        db.commit()
        if result.rowcount != 1:
            return None
        row = db.execute(
            text("SELECT id FROM calling_integrations WHERE kind = 'gateway' AND ext_id = :ext"),
            {"ext": ext_id},
        ).first()
        return row[0] if row else None
    finally:
        db.close()


def live_snapshot() -> dict:
    """Everything GET /calling/live needs, on ONE connection.

    This is the module's busiest query by a wide margin — every signed-in browser
    holds a poller, and since the ring bar went sitewide that poller runs on every
    page, not just this one. It used to be six calls that each opened their own
    session (active_calls, list_devices, three kind-filtered list_integrations,
    and a stale-gateway sweep), so a single page view cost six connections and,
    worse, an UPDATE plus a COMMIT — a write on a pure read path.

    Now: one session, one query per table, integrations grouped in Python, and the
    stale-gateway write issued only when a row actually needs flipping, which on a
    healthy install is never.
    """
    if not ensure_schema():
        return {"calls": [], "devices": [], "integrations": {}, "version": 0}

    live = [INCOMING, AI_ANSWERING, AI_ACTIVE, HUMAN_REQUESTED, HUMAN_RINGING, HUMAN_ACTIVE, TRANSFERRED]
    placeholders = ", ".join(f":s{i}" for i in range(len(live)))
    params = {f"s{i}": status for i, status in enumerate(live)}
    device_cutoff = now() - timedelta(seconds=DEVICE_STALE_SECONDS)
    gateway_cutoff = now() - timedelta(seconds=DEVICE_STALE_SECONDS * 2)

    db = SessionLocal()
    try:
        calls = [
            dict(r._mapping)
            for r in db.execute(
                text(f"SELECT * FROM calls WHERE status IN ({placeholders}) ORDER BY created_at DESC LIMIT 50"),
                params,
            ).fetchall()
        ]

        devices = []
        for row in db.execute(
            text("SELECT * FROM calling_devices ORDER BY last_seen DESC LIMIT 200")
        ).fetchall():
            item = dict(row._mapping)
            if item["last_seen"] < device_cutoff:
                item["status"] = OFFLINE
            devices.append(item)

        integrations: Dict[str, List[dict]] = {}
        stale_gateways = []
        for row in db.execute(
            text("SELECT * FROM calling_integrations ORDER BY kind, created_at")
        ).fetchall():
            item = _integration_row(row)
            if (
                item.get("kind") == "gateway"
                and item.get("status") == "CONNECTED"
                and (item.get("last_seen") is None or item["last_seen"] < gateway_cutoff)
            ):
                # A gateway that stopped heartbeating is DISCONNECTED, not still
                # CONNECTED. Corrected in the response either way; the write only
                # happens because the next reader should not have to redo it.
                item["status"] = "DISCONNECTED"
                stale_gateways.append(item["id"])
            integrations.setdefault(item["kind"], []).append(item)

        if stale_gateways:
            db.execute(
                text("UPDATE calling_integrations SET status = 'DISCONNECTED' WHERE id IN :ids").bindparams(
                    bindparam("ids", expanding=True)
                ),
                {"ids": stale_gateways},
            )
            db.commit()

        return {
            "calls": calls,
            "devices": devices,
            "integrations": integrations,
            "version": version(db),
        }
    except Exception as exc:
        logger.error("calling: live snapshot failed: %s", exc)
        return {"calls": [], "devices": [], "integrations": {}, "version": 0}
    finally:
        db.close()


def mark_stale_gateways() -> None:
    """A gateway that stopped heartbeating is DISCONNECTED, not still CONNECTED.

    Called on read rather than by a scheduler — the Integrations page is the only
    place it matters, so a background thread would be burning cycles to keep a
    column fresh that nobody is looking at."""
    ensure_schema()
    cutoff = now() - timedelta(seconds=DEVICE_STALE_SECONDS * 2)
    db = SessionLocal()
    try:
        db.execute(
            text(
                "UPDATE calling_integrations SET status = 'DISCONNECTED' "
                "WHERE kind = 'gateway' AND status = 'CONNECTED' "
                "AND (last_seen IS NULL OR last_seen < :cut)"
            ),
            {"cut": cutoff},
        )
        db.commit()
    except Exception as exc:
        logger.debug("calling: stale gateway sweep failed: %s", exc)
    finally:
        db.close()
