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
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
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

    if courier == "ekart":
        result = await ekt.push_order_to_ekart(ekt.EkartPushPayload(**common), db)
    else:
        result = await dlv.push_order_to_delhivery(dlv.PushOrderPayload(**common), db)

    # What this shipment costs us, priced at the dimensions it actually shipped
    # with. Ekart debits its quote at manifest, so for Ekart this is the wallet
    # deduction; Delhivery's stays a quote until services/freight_sync re-prices
    # it weekly at Delhivery's own charged weight.
    if not result.get("already_pushed"):
        result["freight"] = await freight_sync.capture_push_quote(db, courier, payload)

    return result


@router.post("/freight/sync")
async def sync_freight(limit: int = 400, days: int = 90):
    """Run the weekly freight fill now — for backfills and for checking on live."""
    return await freight_sync.sync_once(limit=limit, days=days)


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
