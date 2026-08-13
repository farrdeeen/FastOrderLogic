"""
services/freight_sync.py
────────────────────────
orders.freight — what the courier takes out of the wallet for a shipment.

It is written in two places, because the two couriers expose different things:

  * At push (routes/couriers.push): the quote the shipment is manifested
    against, priced at the exact dimensions it went out with. For Ekart this IS
    the deduction — /data/v3/serviceability is the price it debits at manifest,
    and nothing in its B2C API reports a per-shipment billed amount afterwards.
  * Weekly: Delhivery shipments are re-priced at the weight Delhivery says it
    charged (ChargedWeight, off its own tracking response). That is where a real
    deduction diverges from the quote — a reweigh or a volumetric weight is the
    whole reason the number moves.

Neither courier publishes a wallet ledger on the B2C plan, so these numbers are
the couriers' own rate cards at the couriers' own charged weight, not a
statement read. Adjustments raised after delivery (weight disputes, RTO legs)
are not visible here.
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

# Monday 03:00 by default — after the week's dispatches are all scanned and
# weighed, and outside working hours so the courier APIs aren't competing with
# the operator's compare screen.
RUN_WEEKDAY = int(os.getenv("FREIGHT_SYNC_WEEKDAY", "0"))   # 0 = Monday
RUN_HOUR = int(os.getenv("FREIGHT_SYNC_HOUR", "3"))

# Delhivery's charge API is capped at 40 requests/minute and throttles the whole
# IP for a minute once exceeded. Each order here costs three calls, so space them.
SPACING_SECONDS = float(os.getenv("FREIGHT_SYNC_SPACING", "2"))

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


def _store(db, order_id: str, amount: float) -> None:
    db.execute(
        text(f"UPDATE orders SET {_COLUMN} = :amt WHERE order_id = :oid"),
        {"amt": round(float(amount), 2), "oid": order_id},
    )
    db.commit()


# ── push-time capture ─────────────────────────────────────────────────────────
_QUOTE_FIELDS = ("order_id", "weight", "length", "breadth", "height", "payment_mode", "cod_amount")


async def capture_push_quote(db, courier: str, payload) -> Optional[float]:
    """Price the shipment we just manifested and store it against the order.

    Never raises: the parcel exists by the time this runs, so a courier hiccup
    on the quote must not turn a successful push into a failed request.
    """
    order_id = getattr(payload, "order_id", "")
    try:
        from routes import delhivery as dlv, ekart as ekt

        args = {field: getattr(payload, field) for field in _QUOTE_FIELDS}
        if courier == "ekart":
            quote = await ekt.estimate(ekt.EkartEstimatePayload(**args), db)
        else:
            quote = await dlv.estimate_delhivery(dlv.EstimatePayload(**args), db)

        cost = float(quote.get("cost") or 0)
        if cost <= 0:            # 0 means "not quoted", not "free"
            return None
        ensure_column(db)
        _store(db, order_id, cost)
        return cost
    except Exception as exc:
        logger.warning("freight: could not price %s on %s: %s", order_id, courier, exc)
        return None


# ── weekly re-price (Delhivery) ───────────────────────────────────────────────
def _charged_kg(value) -> Optional[float]:
    """Delhivery's tracking ChargedWeight, normalised to kg.

    The B2C APIs speak grams (the charge API's parameter is literally `cgm`) and
    that is what tracking returns, but a few accounts report kg. Nothing we ship
    weighs 50 kg, so anything at or above that can only be grams.
    """
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return None
    if weight <= 0:
        return None
    return weight / 1000 if weight >= 50 else weight


def _payment_mode(payment_type) -> str:
    return "COD" if "cod" in str(payment_type or "").lower() else "Prepaid"


async def _delhivery_freight(db, row) -> Optional[float]:
    """Delhivery's own price for this shipment at its own charged weight.

    Returns None when the parcel hasn't been weighed yet — the row keeps its NULL
    freight and the next weekly run picks it up.
    """
    from routes import delhivery as dlv

    track = await dlv.track_shipment(row["awb_number"])
    kg = _charged_kg((track.get("raw") or {}).get("ChargedWeight"))
    if kg is None:
        return None

    quote = await dlv.estimate_delhivery(
        dlv.EstimatePayload(
            order_id=row["order_id"],
            weight=kg,
            payment_mode=_payment_mode(row["payment_type"]),
        ),
        db,
    )
    return float(quote.get("cost") or 0) or None


# Ekart is absent from this query on purpose: its freight is captured at push
# (the quote it debits at manifest) and its API exposes no post-shipment amount
# and no charged weight to re-price against, so a weekly re-quote would only be
# able to guess at the dimensions.
_PENDING_SQL = text(f"""
    SELECT o.order_id, o.awb_number, o.payment_type
    FROM orders o
    WHERE o.{_COLUMN} IS NULL
      AND o.awb_number IS NOT NULL
      AND o.awb_number NOT IN ('', 'To be assigned')
      AND o.created_at >= :since
      AND COALESCE(o.courier_partner, 'delhivery') = 'delhivery'
    ORDER BY o.created_at DESC
    LIMIT :limit
""")


async def sync_once(*, limit: int = 400, days: int = 90) -> dict:
    """Fill in every missing Delhivery freight from the last `days` days.

    Only NULLs — the column already holds 4.5k values from before this existed
    and those are not ours to overwrite. 400 covers the standing backlog (360 on
    2026-08-13) in a single run at ~30 orders/minute.
    """
    db = SessionLocal()
    try:
        ensure_column(db)
        rows = db.execute(
            _PENDING_SQL,
            {"since": datetime.now() - timedelta(days=days), "limit": limit},
        ).mappings().all()

        filled = 0
        for row in rows:
            try:
                cost = await _delhivery_freight(db, row)
            except Exception as exc:
                logger.warning("freight: %s could not be priced: %s", row["order_id"], exc)
                cost = None
            if cost:
                _store(db, row["order_id"], cost)
                filled += 1
            await asyncio.sleep(SPACING_SECONDS)

        return {"scanned": len(rows), "filled": filled, "unpriced": len(rows) - filled}
    finally:
        db.close()


# ── weekly scheduler ──────────────────────────────────────────────────────────
@contextmanager
def _single_runner():
    """True for exactly one gunicorn worker.

    Every worker starts this scheduler, and Delhivery throttles the whole IP at
    40 charge requests a minute — four workers running the same sweep is how the
    operator loses the compare screen. GET_LOCK lives on the connection, so the
    connection is held open for the whole run rather than borrowed per query.
    """
    conn = engine.connect()
    try:
        got = conn.exec_driver_sql(f"SELECT GET_LOCK('{_LOCK_NAME}', 0)").scalar()
        yield got == 1
    finally:
        try:
            conn.exec_driver_sql(f"SELECT RELEASE_LOCK('{_LOCK_NAME}')")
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
    while True:
        await asyncio.sleep(_seconds_until_run())
        try:
            with _single_runner() as mine:
                if not mine:
                    logger.info("freight: weekly sync already running on another worker")
                else:
                    result = await sync_once()
                    logger.info("freight: weekly sync %s", result)
        except Exception:
            logger.exception("freight: weekly sync failed")


def start_weekly_freight_sync() -> None:
    global _TASK
    if _TASK and not _TASK.done():
        return
    _TASK = asyncio.create_task(_loop())
    logger.info(
        "freight: weekly sync scheduled (weekday=%s hour=%s, next run in %.1fh)",
        RUN_WEEKDAY, RUN_HOUR, _seconds_until_run() / 3600,
    )
