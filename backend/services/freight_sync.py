"""
services/freight_sync.py
────────────────────────
orders.frieght = the ACTUAL amount the courier took out of the wallet for a
shipment. Not a quote, not a rate-card calculation — what was billed.

EKART — solved. `/data/v2/shipment-charges/list` (POST, date range, paginated)
is the wallet ledger: per shipment it returns `total` plus the breakdown
(freightCharges, codCharges, taxes) and the weight Ekart actually charged, keyed
by `orderNumber` — our own order id. Verified live 2026-08-13.

DELHIVERY — not available on the credential we hold. The per-AWB wallet
transaction is `/web/api/forward_orders/sale_orders/transaction_by_awb/{awb}` on
`ucp-app-gateway.delhivery.com`; the path exists but answers 401 to
DELHIVERY_TOKEN, because the UCP gateway authenticates through Delhivery One's
Keycloak SSO, not the express API token. Its express API offers only
`/api/kinko/v1/invoice/charges`, which Delhivery's own docs call approximate —
an estimate, so it is deliberately NOT used here. Delhivery rows keep whatever
freight they already had until a UCP credential exists; wiring one in means
adding a `_delhivery_actuals()` next to `_ekart_actuals()` and nothing else.

Re-read rather than filled-once: a charge can move after the fact (weight
dispute, an RTO leg), so each run re-reads the whole window and writes the
current figure. Rows the ledger has no record of are left exactly as they are.
"""

import asyncio
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text

from database import SessionLocal, engine

logger = logging.getLogger(__name__)

# The live column is spelled "frieght" (verified on prod 2026-08-13). It is not a
# typo to fix here — renaming it would break whatever else reads that name, and
# adding a correctly-spelled twin would leave two half-filled columns. Every
# query below uses the DB spelling; the API, the ORM attribute and the UI all say
# freight.
_COLUMN = "frieght"

# Monday 03:00 by default — a full week of charges have settled by then, and it
# is outside working hours.
RUN_WEEKDAY = int(os.getenv("FREIGHT_SYNC_WEEKDAY", "0"))   # 0 = Monday
RUN_HOUR = int(os.getenv("FREIGHT_SYNC_HOUR", "3"))

# How far back each run re-reads. Wider than a week on purpose: a charge raised
# late (dispute, RTO) still lands on the right order.
LOOKBACK_DAYS = int(os.getenv("FREIGHT_SYNC_DAYS", "45"))

EKART_CHARGES_PATH = "/data/v2/shipment-charges/list"
_PAGE_SIZE = 100

_LOCK_NAME = "fol_freight_sync"
_TASK: Optional[asyncio.Task] = None
_COLUMN_READY = False


# ── schema ────────────────────────────────────────────────────────────────────
def _order_columns(db) -> set:
    return {row[0] for row in db.execute(text("SHOW COLUMNS FROM orders")).fetchall()}


def ensure_column(db=None) -> None:
    """orders.frieght must exist before the orders list SELECTs it.

    A missing column doesn't degrade this feature, it 500s every /orders call —
    so provision it here rather than trust that the migration was applied. The
    ALTER is allowed to lose the race with another gunicorn worker and is then
    re-checked, same as routes/bulk_orders.ensure_schema.
    """
    global _COLUMN_READY
    if _COLUMN_READY:
        return
    own = db is None
    db = db or SessionLocal()
    try:
        if _COLUMN not in _order_columns(db):
            try:
                db.execute(text(f"ALTER TABLE orders ADD COLUMN {_COLUMN} DECIMAL(10,2) NULL"))
                db.commit()
            except Exception as exc:
                db.rollback()
                if _COLUMN not in _order_columns(db):
                    raise
                logger.info("freight: column added by another worker (%s)", exc)
        _COLUMN_READY = True
    finally:
        if own:
            db.close()


# ── Ekart's wallet ledger ─────────────────────────────────────────────────────
def parse_charge_records(records) -> dict:
    """`{order_id or waybill: billed amount}` from a shipment-charges page.

    Split out so the field names Ekart bills on are pinned by a test rather than
    discovered again in production. A record with no total is a shipment Ekart
    has not charged for yet, which is not the same as a zero charge — it is
    skipped, and the next run picks it up once it is billed.
    """
    out = {}
    for record in records or []:
        try:
            total = float(record.get("total") or 0)
        except (TypeError, ValueError):
            continue
        if total <= 0:
            continue
        # orderNumber is our own order_id; wbn is the fallback when a shipment
        # was manifested outside this system.
        for key in (record.get("orderNumber"), record.get("wbn")):
            key = str(key or "").strip()
            if key:
                out[key] = total
    return out


async def _ekart_actuals(days: int) -> tuple[dict, int]:
    """Every Ekart charge raised in the last `days` days, and how many shipments
    that was — the map holds two keys per shipment, so its length is not a count
    of anything a human would recognise."""
    from routes import ekart as ekt

    now = datetime.now()
    body = {
        "from": (now - timedelta(days=days)).strftime("%Y-%m-%d"),
        "to": now.strftime("%Y-%m-%d"),
        "pageSize": _PAGE_SIZE,
    }

    charges, shipments, page, pages = {}, 0, 1, 1
    while page <= pages:
        response = await ekt._request(
            "POST", EKART_CHARGES_PATH, json_body={**body, "page": page}
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"Ekart charges HTTP {response.status_code}: {response.text[:200]}"
            )
        payload = response.json() or {}
        records = payload.get("data") or []
        charges.update(parse_charge_records(records))
        shipments += len(records)
        pages = int(payload.get("totalPages") or 1)
        page += 1
    return charges, shipments


# ── writing ───────────────────────────────────────────────────────────────────
def _apply(db, charges: dict) -> int:
    """Store each billed amount against its order. Returns rows actually changed.

    Matched on order_id OR awb_number in one statement, and only written when the
    figure differs, so a re-read of an unchanged window is free and the 4.5k
    values already in the column are never churned.
    """
    changed = 0
    for key, amount in charges.items():
        result = db.execute(
            text(f"""
                UPDATE orders
                   SET {_COLUMN} = :amt
                 WHERE (order_id = :key OR awb_number = :key)
                   AND ({_COLUMN} IS NULL OR {_COLUMN} <> :amt)
            """),
            {"amt": round(amount, 2), "key": key},
        )
        changed += result.rowcount or 0
    db.commit()
    return changed


async def sync_once(*, days: Optional[int] = None) -> dict:
    """Pull the courier ledgers and write what was actually charged."""
    days = days or LOOKBACK_DAYS
    db = SessionLocal()
    try:
        ensure_column(db)
        try:
            charges, shipments = await _ekart_actuals(days)
        except Exception as exc:
            logger.warning("freight: Ekart charge ledger unavailable: %s", exc)
            return {"days": days, "error": str(exc)[:200], "ekart_billed": 0, "updated": 0}

        updated = _apply(db, charges)
        # Delhivery contributes nothing until a UCP credential exists — see the
        # module docstring. Reported explicitly so a zero here is not read as a
        # silent failure.
        return {
            "days": days,
            "ekart_billed": shipments,
            "updated": updated,
            "delhivery": "unavailable — needs Delhivery One (UCP) credentials",
        }
    finally:
        db.close()


# ── weekly scheduler ──────────────────────────────────────────────────────────
@contextmanager
def _single_runner(name: str = _LOCK_NAME):
    """True for exactly one gunicorn worker.

    Every worker starts this scheduler, so without a lock the ledger would be
    paged through once per worker. GET_LOCK lives on the connection, so the
    connection is held open for the whole run rather than borrowed per query.
    Shared with services/shipment_tracker under its own lock name.
    """
    conn = engine.connect()
    try:
        got = conn.exec_driver_sql(f"SELECT GET_LOCK('{name}', 0)").scalar()
        yield got == 1
    finally:
        try:
            conn.exec_driver_sql(f"SELECT RELEASE_LOCK('{name}')")
        finally:
            conn.close()


def _seconds_until_run(now: Optional[datetime] = None) -> float:
    now = now or datetime.now()
    run_at = now.replace(hour=RUN_HOUR, minute=0, second=0, microsecond=0)
    run_at += timedelta(days=(RUN_WEEKDAY - now.weekday()) % 7)
    if run_at <= now:
        run_at += timedelta(days=7)
    return (run_at - now).total_seconds()


async def _loop() -> None:
    # Runs once immediately (not just on the weekly countdown) because this app
    # redeploys far more often than weekly — every restart used to reset the
    # "wait until next Monday 3am" timer, so the window was frequently missed
    # for weeks at a stretch. The lock still keeps it to one worker per pass.
    first = True
    while True:
        if not first:
            await asyncio.sleep(_seconds_until_run())
        first = False
        try:
            with _single_runner() as mine:
                if not mine:
                    logger.info("freight: sync already running on another worker")
                else:
                    logger.info("freight: sync %s", await sync_once())
        except Exception:
            logger.exception("freight: sync failed")


def start_weekly_freight_sync() -> None:
    global _TASK
    if _TASK and not _TASK.done():
        return
    _TASK = asyncio.create_task(_loop())
    logger.info(
        "freight: sync scheduled (runs now, then weekday=%s hour=%s, ~every 7d)",
        RUN_WEEKDAY, RUN_HOUR,
    )
