"""
couriers.py  —  Courier-agnostic operations across Delhivery and Ekart
----------------------------------------------------------------------
Mount alongside the per-courier routers:

    from routes.couriers import router as couriers_router
    app.include_router(couriers_router)

This is the layer the UI talks to when it doesn't care *which* courier:
  * /couriers/compare  — quote both partners side by side before pushing
  * /couriers/push     — push to the selected partner
  * /couriers/track    — track by order id, routed to whichever partner shipped it

The per-courier routers stay mounted and keep working on their own.
"""

import asyncio
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal
from models import Order

from routes import delhivery as dlv
from routes import ekart as ekt
from services import freight_sync

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/couriers", tags=["Couriers"])

# NULL courier_partner means the order shipped before Ekart existed.
DEFAULT_COURIER = "delhivery"

COURIER_LABELS = {"delhivery": "Delhivery", "ekart": "Ekart"}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class ComparePayload(BaseModel):
    order_id: str
    weight: Optional[float] = 0.5
    length: Optional[float] = 10
    breadth: Optional[float] = 10
    height: Optional[float] = 10
    payment_mode: Optional[str] = "Prepaid"
    cod_amount: Optional[float] = 0


class PushPayload(ComparePayload):
    courier: str
    hsn_code: Optional[str] = None
    e_waybill: Optional[str] = None


def _resolve_courier(order: Order) -> str:
    return (order.courier_partner or DEFAULT_COURIER).lower()


@router.post("/compare")
async def compare_couriers(payload: ComparePayload, db: Session = Depends(get_db)):
    """
    Quote both partners for the same package and return them side by side.

    One courier failing must not blank the whole screen — an unserviceable pincode
    or a courier outage is exactly when the operator needs to see the other option.
    So each quote is isolated and failures come back as a per-courier error rather
    than a 502 for the request.
    """
    dlv_payload = dlv.EstimatePayload(**payload.model_dump())
    ekt_payload = ekt.EkartEstimatePayload(**payload.model_dump())

    async def _safe(name, coro):
        try:
            return await coro
        except HTTPException as exc:
            logger.warning("%s estimate failed for %s: %s", name, payload.order_id, exc.detail)
            return {
                "courier": name,
                "serviceable": False,
                "error": str(exc.detail),
            }
        except Exception as exc:
            logger.exception("%s estimate crashed for %s", name, payload.order_id)
            return {"courier": name, "serviceable": False, "error": str(exc)}

    # Both quotes hit external APIs; run them concurrently so the compare step
    # costs one round trip rather than two.
    results = await asyncio.gather(
        _safe("delhivery", dlv.estimate_delhivery(dlv_payload, db)),
        _safe("ekart", ekt.estimate(ekt_payload, db)),
    )

    quotes = {r.get("courier"): r for r in results}

    # Recommend the cheapest serviceable option, but only when we actually have a
    # price — a 0 means "not quoted", not "free".
    priced = [
        (name, q) for name, q in quotes.items()
        if q.get("serviceable") and float(q.get("cost") or 0) > 0
    ]
    recommended = min(priced, key=lambda kv: float(kv[1]["cost"]))[0] if priced else None

    return {
        "order_id": payload.order_id,
        "quotes": quotes,
        "recommended": recommended,
    }


@router.post("/push")
async def push_to_courier(payload: PushPayload, db: Session = Depends(get_db)):
    """Push to the operator's chosen partner."""
    courier = (payload.courier or "").lower()
    if courier not in COURIER_LABELS:
        raise HTTPException(400, f"Unknown courier '{payload.courier}'")

    common = payload.model_dump(exclude={"courier"})

    # orders.frieght is deliberately not written here. It holds what the courier
    # actually billed, and at push time nothing has been billed yet — Ekart's
    # charge lands in its ledger within a day and services/freight_sync reads it
    # from there.
    if courier == "ekart":
        return await ekt.push_order_to_ekart(ekt.EkartPushPayload(**common), db)

    return await dlv.push_order_to_delhivery(dlv.PushOrderPayload(**common), db)


@router.post("/freight/sync")
async def sync_freight(days: Optional[int] = None):
    """Pull the courier charge ledgers now, instead of waiting for Monday."""
    return await freight_sync.sync_once(days=days)


@router.get("/track/{order_id}")
async def track_order(order_id: str, db: Session = Depends(get_db)):
    """Track an order without the caller needing to know who shipped it."""
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    if not order.awb_number or order.awb_number in ("", "To be assigned"):
        raise HTTPException(400, "Order has not been pushed to a courier yet")

    courier = _resolve_courier(order)
    if courier == "ekart":
        result = await ekt.track_shipment(order.awb_number)
    else:
        result = await dlv.track_shipment(order.awb_number)
        result["courier_partner"] = "delhivery"

    result["courier_label"] = COURIER_LABELS.get(courier, courier)
    return result


# ─── Shipments board ──────────────────────────────────────────────────────────
# Reads services/shipment_tracker's one table. "delayed" is the tracker's own
# DELAYED_SQL so the list, the counts and the push alerts can never disagree.
from services import shipment_tracker as tracker  # noqa: E402

_SHIPMENT_FILTERS = {
    "all": "1=1",
    "delayed": tracker.DELAYED_SQL,
    "ndr": "s.state = 'ndr'",
    "active": "s.state IN ('in_transit','ndr')",
    "delivered": "s.state = 'delivered'",
    "rto": "s.state = 'rto'",
}

_SHIPMENTS_SQL = f"""
    SELECT s.order_id, s.courier, s.awb, s.shipped_at, s.state, s.status, s.last_scan,
           s.last_scan_at, s.edd, s.attempts, s.ndr_reason, s.delivered_at, s.handled_at,
           s.polled_at,
           {tracker.DELAYED_SQL} AS is_delayed,
           CASE WHEN s.edd IS NOT NULL THEN TIMESTAMPDIFF(MINUTE, s.edd, NOW()) END AS minutes_past_edd,
           COALESCE(NULLIF(c.name, ''), NULLIF(oc.name, ''))     AS customer_name,
           COALESCE(NULLIF(c.mobile, ''), NULLIF(oc.mobile, '')) AS customer_mobile,
           o.total_amount, o.courier_partner, o.awb_number
      FROM shipment_tracking s
      JOIN orders o ON o.order_id = s.order_id
      LEFT JOIN customer c          ON c.customer_id  = o.customer_id
      LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
     WHERE {{where}}
     ORDER BY (s.state = 'ndr') DESC, {tracker.DELAYED_SQL} DESC,
              minutes_past_edd DESC, s.last_scan_at DESC, s.shipped_at DESC
     LIMIT :lim
"""


# Delivery attempts: "0", "1", "2" exact, "3+" for three or more. Delhivery
# reports DispatchCount; Ekart's are counted from its "Out for Delivery" scans.
_ATTEMPT_FILTERS = {"0": "s.attempts = 0", "1": "s.attempts = 1", "2": "s.attempts = 2", "3+": "s.attempts >= 3"}


def _shipment_rows(db: Session, filter: str, limit: int, attempts: Optional[str] = None) -> list[dict]:
    where = _SHIPMENT_FILTERS.get(filter)
    if where is None:
        raise HTTPException(400, f"Unknown filter '{filter}'")
    if attempts:
        clause = _ATTEMPT_FILTERS.get(attempts)
        if clause is None:
            raise HTTPException(400, f"Unknown attempts filter '{attempts}'")
        where = f"({where}) AND {clause}"
    tracker.ensure_table(db)
    rows = db.execute(
        text(_SHIPMENTS_SQL.format(where=where)), {"lim": max(1, min(limit, 2000))}
    ).mappings()
    return [dict(r) for r in rows]


@router.get("/shipments")
def list_shipments(
    filter: str = "active",
    attempts: Optional[str] = None,
    limit: int = 500,
    db: Session = Depends(get_db),
):
    """Every tracked parcel for the Shipments page, worst first."""
    return {"filter": filter, "attempts": attempts, "rows": _shipment_rows(db, filter, limit, attempts)}


def shipment_status_label(row: dict) -> str:
    """The one word a client reads first — same precedence as the page."""
    if row.get("is_delayed"):
        days = int(row.get("minutes_past_edd") or 0) // 1440
        return f"Delayed {days} day{'s' if days != 1 else ''}"
    return {
        "ndr": f"Attempt failed — {row.get('ndr_reason') or 'not delivered'}",
        "delivered": "Delivered",
        "rto": "Returning to sender",
        "cancelled": "Cancelled",
        "unknown": "No tracking",
    }.get(row.get("state"), "In transit")


@router.get("/shipments/export")
def export_shipments(
    filter: str = "active",
    attempts: Optional[str] = None,
    limit: int = 2000,
    db: Session = Depends(get_db),
):
    """The open tab as .xlsx, rows filled the colours the page shows — to
    forward to a client without giving them the dashboard."""
    from fastapi import Response

    from services.courier_tracking import tracking_for
    from services.xlsx_writer import (
        STYLE_AMBER, STYLE_GREEN, STYLE_PLAIN, STYLE_RED, write_sheet,
    )

    rows = _shipment_rows(db, filter, limit, attempts)
    headers = [
        "Order ID", "Customer", "Mobile", "Courier", "AWB", "Status", "Shipped on",
        "Expected delivery", "Last update", "Updated at", "Attempts", "Delivered on",
        "Handled", "Track",
    ]
    data, styles = [], []
    for r in rows:
        label = COURIER_LABELS.get(r["courier"], r["courier"])
        data.append([
            r["order_id"], r.get("customer_name"), r.get("customer_mobile"), label,
            r["awb"], shipment_status_label(r), r.get("shipped_at"), r.get("edd"),
            r.get("last_scan"), r.get("last_scan_at"), r.get("attempts") or None,
            r.get("delivered_at"), "Yes" if r.get("handled_at") else None,
            tracking_for({"courier_partner": r["courier"], "awb_number": r["awb"]})["link"],
        ])
        styles.append(
            STYLE_RED if r.get("is_delayed")
            else STYLE_AMBER if r["state"] == "ndr"
            else STYLE_GREEN if r["state"] == "delivered"
            else STYLE_PLAIN
        )

    blob = write_sheet(
        headers, data, sheet_name=f"Shipments - {filter}",
        widths=[14, 24, 13, 10, 16, 30, 12, 15, 40, 12, 9, 12, 8, 50],
        row_styles=styles,
    )
    stamp = datetime.now().strftime("%Y-%m-%d")
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="shipments-{filter}-{stamp}.xlsx"'},
    )


@router.get("/shipments/summary")
def shipments_summary(db: Session = Depends(get_db)):
    """Counts for the tabs and the button badge."""
    tracker.ensure_table(db)
    row = db.execute(
        text(f"""
            SELECT COALESCE(SUM({tracker.DELAYED_SQL}), 0)                       AS `delayed`,  -- reserved word, hence quoted
                   COALESCE(SUM(s.state = 'ndr'), 0)                             AS ndr,
                   COALESCE(SUM(s.state IN ('in_transit','ndr')), 0)             AS active,
                   COALESCE(SUM(s.state = 'delivered'), 0)                       AS delivered,
                   COALESCE(SUM(s.state = 'rto'), 0)                             AS rto,
                   COUNT(*)                                                      AS total,
                   MAX(s.polled_at)                                              AS polled_at
              FROM shipment_tracking s
        """)
    ).mappings().first()
    return {k: (int(v) if k != "polled_at" and v is not None else v) for k, v in dict(row).items()}


@router.post("/shipments/{order_id}/handled")
def toggle_shipment_handled(order_id: str, db: Session = Depends(get_db)):
    """Staff dealt with it (ticket raised, customer called): clears the red for everyone."""
    tracker.ensure_table(db)
    updated = db.execute(
        text(
            "UPDATE shipment_tracking "
            "   SET handled_at = IF(handled_at IS NULL, NOW(), NULL) "
            " WHERE order_id = :oid"
        ),
        {"oid": order_id},
    ).rowcount
    db.commit()
    if not updated:
        raise HTTPException(404, "Shipment not tracked")
    handled_at = db.execute(
        text("SELECT handled_at FROM shipment_tracking WHERE order_id = :oid"), {"oid": order_id}
    ).scalar()
    from routes.orders import notify_order_change

    notify_order_change(None, "shipment")
    return {"order_id": order_id, "handled_at": handled_at}


@router.post("/shipments/poll")
async def poll_shipments_now():
    """Run one tracker cycle now instead of waiting for the next tick."""
    return await tracker.run_once()
