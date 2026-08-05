"""
services/marketing/store.py
───────────────────────────
MySQL persistence for the marketing agent suite — three tables, self-provisioning
on first use so a deploy needs no manual migration step.

    mkt_work            one row per thing an agent is doing or produced. It is at
                        once the approval queue, the content calendar, the
                        campaign registry, the manager's task board, the metric
                        history and the audit log — which is how four agents fit
                        in one table instead of six.
    mkt_wallet_events   the single ledger. Every LLM call, image, video, TTS and
                        (later) ad-platform charge lands here, so "what did we
                        spend and what did it earn" is one query.
    mkt_connections     ad/social accounts AND MCP servers. Same shape, same
                        screen; secrets are Fernet-encrypted in secret_enc and
                        never leave this module in the clear.

Agent configuration and wallet policy are deliberately NOT here — they live in
brain_config (see agents.py / wallet.py), which already solves cross-worker
propagation and costs no table.

Provisioning copies services/brain_db.py's locked ensure_schema(), not
services/reels/store.py's unlocked one: two gunicorn workers booting together
would otherwise race on the DDL.

Time: every datetime written here is naive IST (see now()), and every comparison
is done against a Python-supplied value rather than MySQL's NOW(), so there is
exactly one clock in play — the one the store, the server and the audience share.
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database import SessionLocal

from . import config

logger = logging.getLogger(__name__)

_schema_lock = threading.Lock()
_schema_ready = False

_DDL = (
    # ── The one polymorphic work table ────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS mkt_work (
        id            VARCHAR(36)  NOT NULL,
        kind          VARCHAR(24)  NOT NULL,
        agent         VARCHAR(24)  NOT NULL,
        parent_id     VARCHAR(36)  NULL,
        title         VARCHAR(200) NULL,
        status        VARCHAR(24)  NOT NULL DEFAULT 'draft',
        payload       LONGTEXT     NULL,
        external_ref  VARCHAR(120) NULL,
        connection_id VARCHAR(36)  NULL,
        scheduled_for DATETIME     NULL,
        claimed_by    VARCHAR(64)  NULL,
        claimed_at    DATETIME     NULL,
        approved_by   VARCHAR(64)  NULL,
        approved_at   DATETIME     NULL,
        error         TEXT         NULL,
        created_at    DATETIME     NOT NULL,
        updated_at    DATETIME     NOT NULL,
        PRIMARY KEY (id),
        KEY idx_mkt_work_queue (status, scheduled_for),
        KEY idx_mkt_work_agent (agent, kind, status),
        KEY idx_mkt_work_parent (parent_id),
        KEY idx_mkt_work_ext (external_ref),
        KEY idx_mkt_work_created (created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    # ── The single wallet ledger ──────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS mkt_wallet_events (
        id           VARCHAR(36)   NOT NULL,
        agent        VARCHAR(24)   NOT NULL,
        kind         VARCHAR(16)   NOT NULL,
        model        VARCHAR(120)  NULL,
        work_id      VARCHAR(36)   NULL,
        tokens_in    INT           NOT NULL DEFAULT 0,
        tokens_out   INT           NOT NULL DEFAULT 0,
        cost_usd     DECIMAL(12,6) NOT NULL DEFAULT 0,
        cost_inr     DECIMAL(12,4) NOT NULL DEFAULT 0,
        external_ref VARCHAR(120)  NULL,
        created_at   DATETIME      NOT NULL,
        PRIMARY KEY (id),
        KEY idx_mkt_wallet_created (created_at),
        KEY idx_mkt_wallet_agent (agent, created_at),
        KEY idx_mkt_wallet_kind (kind, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    # ── Accounts and MCP servers, one shape ───────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS mkt_connections (
        id          VARCHAR(36)  NOT NULL,
        kind        VARCHAR(24)  NOT NULL,
        label       VARCHAR(120) NOT NULL,
        status      VARCHAR(16)  NOT NULL DEFAULT 'disconnected',
        account_ref VARCHAR(120) NULL,
        config      LONGTEXT     NULL,
        secret_enc  LONGTEXT     NULL,
        expires_at  DATETIME     NULL,
        last_error  TEXT         NULL,
        created_at  DATETIME     NOT NULL,
        updated_at  DATETIME     NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uq_mkt_conn (kind, account_ref),
        KEY idx_mkt_conn_kind (kind, status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    # ── Board version, so every worker can see that something moved ───────────
    # One row. Bumped by every write to mkt_work. A dashboard cannot be told to
    # refresh by the worker that did the work, because the browser is holding a
    # socket to a *different* gunicorn worker; a counter in MySQL is the one
    # thing all of them can see. Exactly the mechanism routes/wholesale_pricing.py
    # uses for price edits, and for the same reason.
    """
    CREATE TABLE IF NOT EXISTS mkt_meta (
        id         TINYINT      NOT NULL DEFAULT 1,
        version    BIGINT       NOT NULL DEFAULT 0,
        updated_at DATETIME     NOT NULL,
        PRIMARY KEY (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
)


def ensure_schema() -> bool:
    """Create the tables if absent. Idempotent, once per process, locked.

    Returns False (and logs) when the database is unreachable so callers degrade
    instead of crashing the app — same contract as brain_db.ensure_schema().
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
                db.commit()
            finally:
                db.close()
            _schema_ready = True
            logger.info(
                "marketing: schema ready (mkt_work, mkt_wallet_events, mkt_connections)"
            )
            return True
        except Exception as exc:
            logger.error("marketing: schema provisioning failed: %s", exc)
            return False


# ── small helpers ─────────────────────────────────────────────────────────────


IST = timezone(timedelta(hours=5, minutes=30))


def now() -> datetime:
    """The suite's single clock: India Standard Time, naive.

    It used to be naive UTC, which was fine while nothing compared a stored time
    against a human-chosen one. Scheduling breaks that: an agent told to post at
    09:30 means 09:30 in Delhi, MANAGER_HOUR is server-local, and MySQL's NOW()
    is server-local too — so a UTC `created_at` sat 5h30m in the "past" against
    every one of them. A post scheduled for tomorrow morning would have gone out
    the previous evening.

    IST rather than UTC because every consumer is Indian: the store, the server's
    own clock, the admin reading the board, and the audience being posted to.
    Naive rather than aware to stay compatible with the DATETIME columns already
    written, and with services/reels/store.py.
    """
    return datetime.now(IST).replace(tzinfo=None)


def to_ist(value: datetime) -> datetime:
    """Any datetime, aware or naive, as naive IST. Naive input is assumed IST."""
    if value.tzinfo is None:
        return value
    return value.astimezone(IST).replace(tzinfo=None)


def new_id() -> str:
    return str(uuid.uuid4())


def _dumps(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return json.dumps({"_unserialisable": str(value)[:500]})


def _loads(raw: Any, default=None):
    """Never let a hand-mangled row take down the worker."""
    if raw in (None, ""):
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _row_to_work(row) -> Dict[str, Any]:
    d = dict(row._mapping)
    d["payload"] = _loads(d.get("payload"), {}) or {}
    return d


def _row_to_conn(row, *, include_secret: bool = False) -> Dict[str, Any]:
    d = dict(row._mapping)
    d["config"] = _loads(d.get("config"), {}) or {}
    if not include_secret:
        # The encrypted blob never leaves this module unless explicitly asked
        # for, so an accidental `return conn` from a route can't leak a token.
        d["has_secret"] = bool(d.pop("secret_enc", None))
    return d


# ── mkt_work ──────────────────────────────────────────────────────────────────


# ── Board version ─────────────────────────────────────────────────────────────


def board_version() -> int:
    """The current board version. 0 when the table is unreachable or empty."""
    if not ensure_schema():
        return 0
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT version FROM mkt_meta WHERE id = 1")
            ).first()
            return int(row[0]) if row else 0
        finally:
            db.close()
    except Exception:
        return 0


def _bump_version() -> int:
    """Move the board version on. Called after any write to mkt_work.

    Deliberately swallows its own failures: a version bump exists to make a
    dashboard refresh sooner, and losing one must never turn a successful write
    into a failed one. The worst case is a client that refreshes on its next
    poll instead of instantly.
    """
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "INSERT INTO mkt_meta (id, version, updated_at) "
                    "VALUES (1, 1, :ts) "
                    "ON DUPLICATE KEY UPDATE version = version + 1, updated_at = :ts"
                ),
                {"ts": now()},
            )
            db.commit()
            row = db.execute(text("SELECT version FROM mkt_meta WHERE id = 1")).first()
            version = int(row[0]) if row else 0
        finally:
            db.close()
    except Exception as exc:
        logger.debug("marketing: version bump failed (non-fatal): %s", exc)
        return 0

    # Ring this worker's own websocket clients with no delay. Other workers see
    # the counter move and ring theirs. Imported late: routes import store, so a
    # module-level import here would be circular.
    try:
        from routes.marketing import notify_board_change

        notify_board_change(version)
    except Exception:  # pragma: no cover - notification is best-effort
        pass
    return version


def create_work(
    *,
    kind: str,
    agent: str,
    title: Optional[str] = None,
    status: str = config.STATUS_DRAFT,
    payload: Optional[dict] = None,
    parent_id: Optional[str] = None,
    external_ref: Optional[str] = None,
    connection_id: Optional[str] = None,
    scheduled_for: Optional[datetime] = None,
    work_id: Optional[str] = None,
) -> Optional[str]:
    """Insert one work row and return its id (None if the DB is unreachable).

    Passing `work_id` makes the insert idempotent: `id` is the primary key, so a
    caller that derives a deterministic id ("this thing, today") gets exactly-once
    creation across every gunicorn worker for free — the loser's INSERT fails on
    the duplicate key rather than racing. See manager.queue_daily_review, where a
    check-then-insert produced two identical reports.
    """
    if not ensure_schema():
        return None
    work_id = work_id or new_id()
    ts = now()
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "INSERT INTO mkt_work (id, kind, agent, parent_id, title, status, "
                    "payload, external_ref, connection_id, scheduled_for, created_at, updated_at) "
                    "VALUES (:id, :kind, :agent, :parent_id, :title, :status, "
                    ":payload, :external_ref, :connection_id, :scheduled_for, :ts, :ts)"
                ),
                {
                    "id": work_id, "kind": kind, "agent": agent, "parent_id": parent_id,
                    "title": (title or "")[:200] or None, "status": status,
                    "payload": _dumps(payload), "external_ref": external_ref,
                    "connection_id": connection_id, "scheduled_for": scheduled_for, "ts": ts,
                },
            )
            db.commit()
        finally:
            db.close()
        _bump_version()
        return work_id
    except IntegrityError:
        # A caller-supplied id that already exists. This is the idempotency
        # mechanism working, not a fault — see the docstring — so it must not log
        # at warning level every time the schedule fires.
        logger.info("marketing: work %s already exists — not creating it twice",
                    work_id)
        return None
    except Exception as exc:
        logger.warning("marketing: create_work failed: %s", exc)
        return None


def get_work(work_id: str) -> Optional[Dict[str, Any]]:
    if not ensure_schema():
        return None
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT * FROM mkt_work WHERE id = :id"), {"id": work_id}
            ).first()
        finally:
            db.close()
        return _row_to_work(row) if row else None
    except Exception as exc:
        logger.warning("marketing: get_work(%s) failed: %s", work_id, exc)
        return None


def list_work(
    *,
    kind: Optional[str] = None,
    agent: Optional[str] = None,
    status: Optional[str] = None,
    statuses: Optional[Sequence[str]] = None,
    parent_id: Optional[str] = None,
    since: Optional[datetime] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    if not ensure_schema():
        return []
    where, params = ["1=1"], {"limit": max(1, min(int(limit or 100), 500))}
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    if agent:
        where.append("agent = :agent")
        params["agent"] = agent
    if status:
        where.append("status = :status")
        params["status"] = status
    if statuses:
        keys = []
        for i, s in enumerate(statuses):
            keys.append(f":st{i}")
            params[f"st{i}"] = s
        where.append(f"status IN ({', '.join(keys)})")
    if parent_id:
        where.append("parent_id = :parent_id")
        params["parent_id"] = parent_id
    if since:
        where.append("created_at >= :since")
        params["since"] = since
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT * FROM mkt_work WHERE " + " AND ".join(where)
                    + " ORDER BY created_at DESC LIMIT :limit"
                ),
                params,
            ).fetchall()
        finally:
            db.close()
        return [_row_to_work(r) for r in rows]
    except Exception as exc:
        logger.warning("marketing: list_work failed: %s", exc)
        return []


def update_work(work_id: str, **fields: Any) -> bool:
    """Patch a work row. `payload` is JSON-encoded; `updated_at` is automatic."""
    if not ensure_schema() or not fields:
        return False
    allowed = {
        "kind", "agent", "parent_id", "title", "status", "payload", "external_ref",
        "connection_id", "scheduled_for", "claimed_by", "claimed_at", "approved_by",
        "approved_at", "error",
    }
    sets, params = [], {"id": work_id, "ts": now()}
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = :{key}")
        params[key] = _dumps(value) if key == "payload" else value
    if not sets:
        return False
    sets.append("updated_at = :ts")
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(f"UPDATE mkt_work SET {', '.join(sets)} WHERE id = :id"), params
            )
            db.commit()
        finally:
            db.close()
        _bump_version()
        return True
    except Exception as exc:
        logger.warning("marketing: update_work(%s) failed: %s", work_id, exc)
        return False


def merge_payload(work_id: str, patch: dict) -> bool:
    """Read-modify-write the payload JSON. Callers own the (benign) race."""
    row = get_work(work_id)
    if not row:
        return False
    merged = {**(row.get("payload") or {}), **(patch or {})}
    return update_work(work_id, payload=merged)


# ── worker claim ──────────────────────────────────────────────────────────────


def due_work_ids(limit: int = 3) -> List[str]:
    """Ids the worker may attempt to claim: queued/approved and due now.

    Includes rows whose claim has gone stale, which is how a run orphaned by a
    redeploy gets picked back up — the gap that strands reels rows at
    'generating' forever today.
    """
    if not ensure_schema():
        return []
    ts = now()
    stale_cutoff = ts - timedelta(minutes=config.CLAIM_STALE_MINUTES)
    params = {
        "now": ts, "stale": stale_cutoff,
        "limit": max(1, min(int(limit or 3), 50)),
        **{f"st{i}": s for i, s in enumerate(config.CLAIMABLE_STATUSES)},
    }
    status_keys = ", ".join(f":st{i}" for i in range(len(config.CLAIMABLE_STATUSES)))
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    # The two OR'd branches are wrapped so they can't bind loosely
                    # against the scheduled_for guard — a row due tomorrow must
                    # never be offered to the claim, whatever its status.
                    "SELECT id FROM mkt_work "
                    "WHERE (scheduled_for IS NULL OR scheduled_for <= :now) "
                    "  AND ( "
                    f"        (status IN ({status_keys}) "
                    "          AND (claimed_at IS NULL OR claimed_at < :stale)) "
                    "        OR (status = 'running' AND claimed_at < :stale) "
                    "      ) "
                    "ORDER BY COALESCE(scheduled_for, created_at) ASC LIMIT :limit"
                ),
                params,
            ).fetchall()
        finally:
            db.close()
        return [str(r[0]) for r in rows]
    except Exception as exc:
        logger.warning("marketing: due_work_ids failed: %s", exc)
        return []


def claim_work(work_id: str, worker_id: str) -> bool:
    """Atomically take ownership of one row. True iff this process won it.

    The whole contract is `rowcount == 1` on a conditional UPDATE — the same
    optimistic claim services/affiliate_lead_poller.py uses, which is what makes
    the poller safe to run in every gunicorn worker at once.
    """
    if not ensure_schema():
        return False
    ts = now()
    stale_cutoff = ts - timedelta(minutes=config.CLAIM_STALE_MINUTES)
    params = {
        "id": work_id, "wid": worker_id[:64], "now": ts, "stale": stale_cutoff,
        **{f"st{i}": s for i, s in enumerate(config.CLAIMABLE_STATUSES)},
    }
    status_keys = ", ".join(f":st{i}" for i in range(len(config.CLAIMABLE_STATUSES)))
    try:
        db = SessionLocal()
        try:
            result = db.execute(
                text(
                    "UPDATE mkt_work "
                    "SET status = 'running', claimed_by = :wid, claimed_at = :now, "
                    "    updated_at = :now "
                    "WHERE id = :id "
                    "  AND (scheduled_for IS NULL OR scheduled_for <= :now) "
                    f"  AND ((status IN ({status_keys}) "
                    "        AND (claimed_at IS NULL OR claimed_at < :stale)) "
                    "       OR (status = 'running' AND claimed_at < :stale))"
                ),
                params,
            )
            db.commit()
            won = result.rowcount == 1
        finally:
            db.close()
        return won
    except Exception as exc:
        logger.warning("marketing: claim_work(%s) failed: %s", work_id, exc)
        return False


def release_claim(work_id: str, status: str = config.STATUS_QUEUED) -> bool:
    """Hand a claimed row back (transient failure) so another pass retries it."""
    return update_work(work_id, status=status, claimed_by=None, claimed_at=None)


def finish_work(work_id: str, *, status: str, error: Optional[str] = None) -> bool:
    return update_work(
        work_id,
        status=status,
        error=(error or None) and str(error)[:2000],
        claimed_by=None,
        claimed_at=None,
    )


# ── mkt_wallet_events ─────────────────────────────────────────────────────────


def record_wallet_event(
    *,
    agent: str,
    kind: str,
    cost_inr: float,
    cost_usd: float = 0.0,
    model: Optional[str] = None,
    work_id: Optional[str] = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    external_ref: Optional[str] = None,
) -> Optional[str]:
    """Append one immutable ledger row. Never raises — spend accounting must not
    be able to fail the action that earned it, only to under-report it (which is
    then visible as a gap between this ledger and OpenRouter's own credits)."""
    if not ensure_schema():
        return None
    event_id = new_id()
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "INSERT INTO mkt_wallet_events (id, agent, kind, model, work_id, "
                    "tokens_in, tokens_out, cost_usd, cost_inr, external_ref, created_at) "
                    "VALUES (:id, :agent, :kind, :model, :work_id, :ti, :to, :usd, :inr, "
                    ":ext, :ts)"
                ),
                {
                    "id": event_id, "agent": agent, "kind": kind,
                    "model": (model or "")[:120] or None, "work_id": work_id,
                    "ti": int(tokens_in or 0), "to": int(tokens_out or 0),
                    "usd": round(float(cost_usd or 0), 6),
                    "inr": round(float(cost_inr or 0), 4),
                    "ext": (external_ref or "")[:120] or None, "ts": now(),
                },
            )
            db.commit()
        finally:
            db.close()
        return event_id
    except Exception as exc:
        logger.warning("marketing: record_wallet_event failed: %s", exc)
        return None


def wallet_event_exists(external_ref: str) -> bool:
    """True if a ledger row already carries this reference.

    Ad-spend ingestion is idempotent on (platform, campaign, date) because it
    re-reads a rolling window every day — without this check, a week's spend
    would be added to the ledger seven times and ROAS would be seven times too
    pessimistic.
    """
    if not external_ref or not ensure_schema():
        return False
    try:
        db = SessionLocal()
        try:
            found = db.execute(
                text("SELECT 1 FROM mkt_wallet_events WHERE external_ref = :ref LIMIT 1"),
                {"ref": external_ref},
            ).first()
        finally:
            db.close()
        return found is not None
    except Exception as exc:
        logger.warning("marketing: wallet_event_exists failed: %s", exc)
        # Fail as "already recorded": under-counting spend once is recoverable,
        # double-counting it silently corrupts every ROAS figure downstream.
        return True


def find_work_by_external_ref(external_ref: str, kind: Optional[str] = None):
    """One work row by its platform reference, for idempotent ingestion."""
    if not external_ref or not ensure_schema():
        return None
    where = ["external_ref = :ref"]
    params: Dict[str, Any] = {"ref": external_ref}
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT * FROM mkt_work WHERE " + " AND ".join(where) + " LIMIT 1"),
                params,
            ).first()
        finally:
            db.close()
        return _row_to_work(row) if row else None
    except Exception as exc:
        logger.warning("marketing: find_work_by_external_ref failed: %s", exc)
        return None


def total_spend_inr(
    *, since: Optional[datetime] = None, agent: Optional[str] = None
) -> float:
    if not ensure_schema():
        return 0.0
    where, params = ["1=1"], {}
    if since:
        where.append("created_at >= :since")
        params["since"] = since
    if agent:
        where.append("agent = :agent")
        params["agent"] = agent
    try:
        db = SessionLocal()
        try:
            value = db.execute(
                text(
                    "SELECT COALESCE(SUM(cost_inr), 0) FROM mkt_wallet_events "
                    "WHERE " + " AND ".join(where)
                ),
                params,
            ).scalar()
        finally:
            db.close()
        return float(value or 0)
    except Exception as exc:
        logger.warning("marketing: total_spend_inr failed: %s", exc)
        return 0.0


def spend_for_work(work_id: str) -> float:
    """What one work row has actually cost, in rupees.

    The ledger is the only honest answer for a creative: its payload records the
    model and the prompt but not the charge, which lands in mkt_wallet_events
    keyed by work_id. Used to show a generated creative what it really cost
    beside what it was estimated at.
    """
    if not ensure_schema() or not work_id:
        return 0.0
    try:
        db = SessionLocal()
        try:
            value = db.execute(
                text(
                    "SELECT COALESCE(SUM(cost_inr), 0) FROM mkt_wallet_events "
                    "WHERE work_id = :wid"
                ),
                {"wid": str(work_id)},
            ).scalar()
        finally:
            db.close()
        return float(value or 0)
    except Exception as exc:
        logger.warning("marketing: spend_for_work failed: %s", exc)
        return 0.0


def spend_breakdown(since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Spend grouped by agent and kind — what the Wallet tab renders."""
    if not ensure_schema():
        return []
    where, params = ["1=1"], {}
    if since:
        where.append("created_at >= :since")
        params["since"] = since
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT agent, kind, COUNT(*) AS events, "
                    "       COALESCE(SUM(cost_inr), 0) AS inr, "
                    "       COALESCE(SUM(cost_usd), 0) AS usd, "
                    "       COALESCE(SUM(tokens_in), 0) AS tokens_in, "
                    "       COALESCE(SUM(tokens_out), 0) AS tokens_out "
                    "FROM mkt_wallet_events WHERE " + " AND ".join(where)
                    + " GROUP BY agent, kind ORDER BY inr DESC"
                ),
                params,
            ).fetchall()
        finally:
            db.close()
        return [
            {
                "agent": r[0], "kind": r[1], "events": int(r[2] or 0),
                "cost_inr": float(r[3] or 0), "cost_usd": float(r[4] or 0),
                "tokens_in": int(r[5] or 0), "tokens_out": int(r[6] or 0),
            }
            for r in rows
        ]
    except Exception as exc:
        logger.warning("marketing: spend_breakdown failed: %s", exc)
        return []


# ── mkt_connections ───────────────────────────────────────────────────────────


def upsert_connection(
    *,
    kind: str,
    label: str,
    account_ref: Optional[str] = None,
    conf: Optional[dict] = None,
    secret_enc: Optional[str] = None,
    status: str = "disconnected",
    expires_at: Optional[datetime] = None,
    connection_id: Optional[str] = None,
) -> Optional[str]:
    """Create or update a connection. `secret_enc` of None leaves any existing
    secret untouched, so a label edit can't silently wipe a token."""
    if not ensure_schema():
        return None
    ts = now()
    existing = None
    if connection_id:
        existing = get_connection(connection_id, include_secret=False)
    elif account_ref:
        existing = find_connection(kind, account_ref)
    try:
        db = SessionLocal()
        try:
            if existing:
                sets = [
                    "label = :label", "status = :status", "config = :config",
                    "expires_at = :expires_at", "updated_at = :ts",
                ]
                params = {
                    "id": existing["id"], "label": label[:120], "status": status,
                    "config": _dumps(conf or {}), "expires_at": expires_at, "ts": ts,
                }
                if secret_enc is not None:
                    sets.append("secret_enc = :secret_enc")
                    params["secret_enc"] = secret_enc
                db.execute(
                    text(f"UPDATE mkt_connections SET {', '.join(sets)} WHERE id = :id"),
                    params,
                )
                db.commit()
                return existing["id"]
            conn_id = connection_id or new_id()
            db.execute(
                text(
                    "INSERT INTO mkt_connections (id, kind, label, status, account_ref, "
                    "config, secret_enc, expires_at, created_at, updated_at) "
                    "VALUES (:id, :kind, :label, :status, :account_ref, :config, "
                    ":secret_enc, :expires_at, :ts, :ts)"
                ),
                {
                    "id": conn_id, "kind": kind, "label": label[:120], "status": status,
                    "account_ref": (account_ref or "")[:120] or None,
                    "config": _dumps(conf or {}), "secret_enc": secret_enc,
                    "expires_at": expires_at, "ts": ts,
                },
            )
            db.commit()
            return conn_id
        finally:
            db.close()
    except Exception as exc:
        logger.warning("marketing: upsert_connection failed: %s", exc)
        return None


def get_connection(
    connection_id: str, *, include_secret: bool = False
) -> Optional[Dict[str, Any]]:
    if not ensure_schema():
        return None
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT * FROM mkt_connections WHERE id = :id"), {"id": connection_id}
            ).first()
        finally:
            db.close()
        return _row_to_conn(row, include_secret=include_secret) if row else None
    except Exception as exc:
        logger.warning("marketing: get_connection failed: %s", exc)
        return None


def find_connection(kind: str, account_ref: str) -> Optional[Dict[str, Any]]:
    if not ensure_schema():
        return None
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text(
                    "SELECT * FROM mkt_connections WHERE kind = :kind AND account_ref = :ref"
                ),
                {"kind": kind, "ref": account_ref},
            ).first()
        finally:
            db.close()
        return _row_to_conn(row) if row else None
    except Exception as exc:
        logger.warning("marketing: find_connection failed: %s", exc)
        return None


def list_connections(
    kind: Optional[str] = None, *, status: Optional[str] = None
) -> List[Dict[str, Any]]:
    if not ensure_schema():
        return []
    where, params = ["1=1"], {}
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    if status:
        where.append("status = :status")
        params["status"] = status
    try:
        db = SessionLocal()
        try:
            rows = db.execute(
                text(
                    "SELECT * FROM mkt_connections WHERE " + " AND ".join(where)
                    + " ORDER BY kind, label"
                ),
                params,
            ).fetchall()
        finally:
            db.close()
        return [_row_to_conn(r) for r in rows]
    except Exception as exc:
        logger.warning("marketing: list_connections failed: %s", exc)
        return []


def set_connection_status(
    connection_id: str, status: str, error: Optional[str] = None
) -> bool:
    if not ensure_schema():
        return False
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "UPDATE mkt_connections SET status = :status, last_error = :err, "
                    "updated_at = :ts WHERE id = :id"
                ),
                {
                    "id": connection_id, "status": status,
                    "err": (str(error)[:2000] if error else None), "ts": now(),
                },
            )
            db.commit()
        finally:
            db.close()
        return True
    except Exception as exc:
        logger.warning("marketing: set_connection_status failed: %s", exc)
        return False


def delete_connection(connection_id: str) -> bool:
    if not ensure_schema():
        return False
    try:
        db = SessionLocal()
        try:
            db.execute(
                text("DELETE FROM mkt_connections WHERE id = :id"), {"id": connection_id}
            )
            db.commit()
        finally:
            db.close()
        return True
    except Exception as exc:
        logger.warning("marketing: delete_connection failed: %s", exc)
        return False
