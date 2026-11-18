"""
delhivery.py  —  All Delhivery B2C API operations
--------------------------------------------------
Mount this router in your main FastAPI app:

    from delhivery import router as delhivery_router
    app.include_router(delhivery_router)

Required .env keys  (load with python-dotenv):
    DELHIVERY_TOKEN          = <your token>
    DELHIVERY_PICKUP_NAME    = <warehouse name, case-sensitive>
    DELHIVERY_SELLER_GST     = <GST TIN of seller>
    DELHIVERY_CLIENT_NAME    = <client name as registered with Delhivery>
    DELHIVERY_SELLER_NAME    = <your brand/company name>
    DELHIVERY_SELLER_ADDRESS = <your pickup address>
    DELHIVERY_SELLER_PHONE   = <your phone>
    DELHIVERY_HSN_CODE       = <default HSN code, e.g. 85171290>
    DELHIVERY_ENV            = staging | production   (default: staging)
"""

import os
import json
import httpx
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text

from database import SessionLocal
from models import Order

logger = logging.getLogger(__name__)

# ─── env ──────────────────────────────────────────────────────────────────────
DELHIVERY_TOKEN       = os.getenv("DELHIVERY_TOKEN", "")
PICKUP_NAME           = os.getenv("DELHIVERY_PICKUP_NAME", "")
SELLER_GST            = os.getenv("DELHIVERY_SELLER_GST", "")
CLIENT_NAME           = os.getenv("DELHIVERY_CLIENT_NAME", "")
SELLER_NAME           = os.getenv("DELHIVERY_SELLER_NAME", "")
SELLER_ADDRESS        = os.getenv("DELHIVERY_SELLER_ADDRESS", "")
SELLER_PHONE          = os.getenv("DELHIVERY_SELLER_PHONE", "")
DEFAULT_HSN           = os.getenv("DELHIVERY_HSN_CODE", "85171290")
DELHIVERY_ENV         = os.getenv("DELHIVERY_ENV", "staging").lower()

BASE_URL = (
    "https://track.delhivery.com"
    if DELHIVERY_ENV == "production"
    else "https://staging-express.delhivery.com"
)

HEADERS = {
    "Authorization": f"Token {DELHIVERY_TOKEN}",
    "Content-Type": "application/json",
}

# ─── router ───────────────────────────────────────────────────────────────────
router = APIRouter(prefix="/delhivery", tags=["Delhivery"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ─── pydantic ─────────────────────────────────────────────────────────────────
class PushOrderPayload(BaseModel):
    order_id: str
    weight: Optional[float] = 0.5          # kg
    length: Optional[float] = 10           # cm
    breadth: Optional[float] = 10
    height: Optional[float] = 10
    payment_mode: Optional[str] = "Prepaid"  # "Prepaid" or "COD"
    cod_amount: Optional[float] = 0
    hsn_code: Optional[str] = None
    e_waybill: Optional[str] = None


class EstimatePayload(BaseModel):
    order_id: str
    weight: Optional[float] = 0.5          # kg
    length: Optional[float] = 10           # cm
    breadth: Optional[float] = 10
    height: Optional[float] = 10
    payment_mode: Optional[str] = "Prepaid"
    cod_amount: Optional[float] = 0


class CancelPayload(BaseModel):
    waybill: str


class PickupPayload(BaseModel):
    pickup_date: str               # "YYYY-MM-DD"
    expected_package_count: int = 1


# ─── helpers ──────────────────────────────────────────────────────────────────
def _headers():
    return {
        "Authorization": f"Token {DELHIVERY_TOKEN}",
        "Content-Type": "application/json",
    }


def _flatten_error_text(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.strip()
        return [value] if value else []
    if isinstance(value, (int, float, bool)):
        return [str(value)]
    if isinstance(value, list):
        parts = []
        for item in value:
            parts.extend(_flatten_error_text(item))
        return parts
    if isinstance(value, dict):
        parts = []
        preferred = (
            "error",
            "errors",
            "message",
            "msg",
            "detail",
            "remarks",
            "remark",
            "rmk",
            "status",
            "error_message",
            "client_message",
        )
        for key in preferred:
            if key in value:
                parts.extend(_flatten_error_text(value.get(key)))
        if not parts:
            for nested in value.values():
                parts.extend(_flatten_error_text(nested))
        return parts
    return []


def _delhivery_error_message(data, fallback: str = "Delhivery rejected this shipment") -> str:
    parts = []
    for text_value in _flatten_error_text(data):
        text_value = " ".join(str(text_value).split())
        if text_value and text_value.lower() not in {"false", "none", "null"}:
            parts.append(text_value)

    unique = []
    for part in parts:
        if part not in unique:
            unique.append(part)

    if unique:
        return " | ".join(unique[:6])
    return fallback


async def _get(url: str, params: dict = None):
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(url, headers=_headers(), params=params)
        return r


async def _post(url: str, body_data: dict):
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            url,
            headers={
                "Authorization": f"Token {DELHIVERY_TOKEN}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={
                "format": "json",
                "data": json.dumps(body_data),
            },
        )
        return r


# ─── 1. PINCODE SERVICEABILITY ────────────────────────────────────────────────
@router.get("/serviceability/{pincode}")
async def check_serviceability(pincode: str):
    """Check if a pincode is serviceable by Delhivery."""
    url = f"{BASE_URL}/c/api/pin-codes/json/"
    r = await _get(url, params={"filter_codes": pincode})
    if r.status_code != 200:
        raise HTTPException(502, f"Delhivery error: {r.text}")
    data = r.json()
    delivery_codes = data.get("delivery_codes", [])
    if not delivery_codes:
        return {"serviceable": False, "pincode": pincode, "data": None}
    pin_data = delivery_codes[0].get("postal_code", {})
    return {
        "serviceable": True,
        "pincode": pincode,
        "cod": pin_data.get("cod", ""),
        "pre_paid": pin_data.get("pre_paid", ""),
        "pickup": pin_data.get("pickup", ""),
        "repl": pin_data.get("repl", ""),
        "city": pin_data.get("district", ""),
        "state": pin_data.get("state_code", ""),
    }


# ─── 1b. COST + TAT ESTIMATE ──────────────────────────────────────────────────
# Delhivery has no pre-shipment TAT endpoint on the standard B2C plan — its
# ExpectedDeliveryDate only appears in tracking, i.e. after the parcel exists.
# So transit time here is a zone heuristic off the destination pincode, keyed to
# our Delhi origin. It is an estimate and is labelled as such in the UI; Ekart's
# TAT, by contrast, is a real quote. Bands are (min_days, max_days).
_PIN_PREFIX_TAT = {
    "110": (1, 2),   # Delhi — same city
    "201": (1, 3),   # Noida / Ghaziabad
    "121": (1, 3),   # Faridabad
    "122": (1, 3),   # Gurugram
    "124": (2, 3),   # Rohtak / Haryana near-NCR
}
_PIN_REGION_TAT = {
    "1": (2, 4),     # Delhi, Haryana, Punjab, HP, J&K
    "2": (2, 4),     # UP, Uttarakhand
    "3": (3, 5),     # Rajasthan, Gujarat
    "4": (3, 5),     # Maharashtra, MP, Chhattisgarh, Goa
    "5": (4, 6),     # Telangana, AP, Karnataka
    "6": (4, 6),     # Tamil Nadu, Kerala
    "7": (5, 8),     # West Bengal, Odisha, North-East
    "8": (4, 7),     # Bihar, Jharkhand
}
_TAT_FALLBACK = (4, 7)


def _estimate_tat(dest_pin: str) -> tuple[int, int]:
    pin = str(dest_pin or "").strip()
    if len(pin) != 6 or not pin.isdigit():
        return _TAT_FALLBACK
    if pin[:3] in _PIN_PREFIX_TAT:
        return _PIN_PREFIX_TAT[pin[:3]]
    return _PIN_REGION_TAT.get(pin[0], _TAT_FALLBACK)


# The charges API is capped at 40 requests/minute and throttles the whole IP for a
# minute once exceeded. The compare step refires on every dimension tweak, so cache
# identical quotes briefly rather than risk locking ourselves out.
_charge_cache: dict = {}
_CHARGE_TTL_SECONDS = 300


@router.post("/estimate")
async def estimate_delhivery(payload: EstimatePayload, db: Session = Depends(get_db)):
    """Serviceability + approximate cost + heuristic TAT for the compare step."""
    order = db.query(Order).filter(Order.order_id == payload.order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

    address = db.execute(
        text("SELECT pincode FROM address WHERE address_id = :aid"),
        {"aid": order.address_id},
    ).first()
    if not address or not address.pincode:
        raise HTTPException(400, "Delivery address has no pincode")

    dest_pin = str(address.pincode).strip()
    origin_pin = os.getenv("DELHIVERY_PICKUP_PINCODE", "110019")

    # Serviceability first — a cost for an unserviceable pin is meaningless.
    try:
        srv = await check_serviceability(dest_pin)
    except HTTPException:
        srv = {"serviceable": False, "city": "", "state": ""}

    if not srv.get("serviceable"):
        return {
            "courier": "delhivery",
            "serviceable": False,
            "pincode": dest_pin,
            "message": "Pincode not serviceable by Delhivery.",
        }

    is_cod = str(payload.payment_mode or "").upper() == "COD"
    grams = max(1, int(round(float(payload.weight or 0) * 1000)))
    params = {
        "md": "S",             # Surface — matches shipping_mode on push
        "cgm": grams,
        "o_pin": origin_pin,
        "d_pin": dest_pin,
        "ss": "Delivered",
    }
    if is_cod:
        params["pt"] = "COD"

    cache_key = tuple(sorted(params.items()))
    cached = _charge_cache.get(cache_key)
    now = datetime.now().timestamp()
    if cached and cached["expires_at"] > now:
        cost = cached["cost"]
    else:
        r = await _get(f"{BASE_URL}/api/kinko/v1/invoice/charges/.json", params=params)
        if r.status_code != 200:
            raise HTTPException(502, f"Delhivery charges error: {r.text[:300]}")
        try:
            data = r.json()
        except Exception:
            raise HTTPException(502, f"Delhivery returned invalid JSON: {r.text[:300]}")

        # The endpoint answers with a single-element list of charge breakdowns.
        entry = data[0] if isinstance(data, list) and data else (data or {})
        try:
            cost = float(entry.get("total_amount") or 0)
        except (TypeError, ValueError):
            cost = 0.0
        _charge_cache[cache_key] = {"cost": cost, "expires_at": now + _CHARGE_TTL_SECONDS}

    tat_min, tat_max = _estimate_tat(dest_pin)
    return {
        "courier": "delhivery",
        "serviceable": True,
        "pincode": dest_pin,
        "cost": cost,
        "tat_min": tat_min,
        "tat_max": tat_max,
        "city": srv.get("city", ""),
        "state": srv.get("state", ""),
        "cod_available": srv.get("cod") in ("Y", "y", True),
        # Delhivery's own docs call total_amount approximate, and the transit days
        # are our heuristic — the UI must not present these as firm quotes.
        "estimate_quality": "approximate",
    }


# ─── 2. FETCH WAYBILL ─────────────────────────────────────────────────────────
@router.get("/waybill/fetch")
async def fetch_waybill(count: int = Query(1, ge=1, le=100)):
    """Fetch one or more waybill numbers from Delhivery."""
    url = f"{BASE_URL}/waybill/api/bulk/json/"
    r = await _get(url, params={"count": count})
    if r.status_code != 200:
        raise HTTPException(502, f"Delhivery error: {r.text}")
    data = r.json()
    waybills = data.get("data", [])
    return {"waybills": waybills, "count": len(waybills)}


# ─── 3. PUSH ORDER TO DELHIVERY ───────────────────────────────────────────────
@router.post("/push-order")
async def push_order_to_delhivery(
    payload: PushOrderPayload,
    db: Session = Depends(get_db),
):
    """
    Push an order from the DB to Delhivery and store the returned waybill.
    On success, updates orders.awb_number and orders.delivery_status = 'SHIPPED'.
    """
    order = db.query(Order).filter(Order.order_id == payload.order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

    if order.awb_number and order.awb_number not in ("", "To be assigned"):
        return {
            "success": True,
            "already_pushed": True,
            "waybill": order.awb_number,
            "message": "Order already pushed to Delhivery",
        }

    # ── gather order details ──────────────────────────────────────────────────
    customer = None
    row = None
    if order.customer_id:
        row = db.execute(
            text("SELECT name, mobile, email FROM customer WHERE customer_id=:cid"),
            {"cid": order.customer_id},
        ).first()
    elif order.offline_customer_id:
        row = db.execute(
            text("SELECT name, mobile, email FROM offline_customer WHERE customer_id=:cid"),
            {"cid": order.offline_customer_id},
        ).first()
    if row:
        customer = dict(row._mapping)

    if not customer:
        raise HTTPException(400, "No customer associated with this order")

    address = db.execute(
        text("""
            SELECT a.*, s.name AS state_name
            FROM address a LEFT JOIN state s ON s.state_id = a.state_id
            WHERE a.address_id = :aid
        """),
        {"aid": order.address_id},
    ).first()
    if not address:
        raise HTTPException(400, "No delivery address for this order")

    items = db.execute(
        text("""
            SELECT oi.item_id, oi.product_id, p.name AS product_name,
                   p.sku_id, oi.quantity, oi.unit_price, oi.total_price
            FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.order_id = :oid
        """),
        {"oid": payload.order_id},
    ).fetchall()

    if not items:
        raise HTTPException(400, "Order has no items")

    # ── build product summary ─────────────────────────────────────────────────
    product_desc = ", ".join(
        f"{it.product_name} x{it.quantity}" for it in items
    )
    hsn = payload.hsn_code or DEFAULT_HSN

    # ── build Delhivery payload ───────────────────────────────────────────────
    address_map = dict(address._mapping)
    consignee_phone = str(address_map.get("mobile") or customer.get("mobile", "")).strip()
    consignee_name  = str(address_map.get("name") or customer.get("name", "")).strip()
    addr_line       = str(address.address_line or "").replace("&", "and").replace("#", "").replace("%", "").strip()
    city            = str(address.city or "").strip()
    state           = str(getattr(address, "state_name", "") or "").strip()
    pincode         = str(address.pincode or "").strip()
    locality = str(address.locality or "").strip()
    full_address = f"{addr_line}, {locality}" if locality else addr_line

    if not consignee_name:
        raise HTTPException(400, "Delivery address is missing recipient name")
    if not consignee_phone:
        raise HTTPException(400, "Delivery address is missing recipient mobile number")

    delhivery_order = {
        "name":            consignee_name,
        "add":             full_address,
        "pin":             pincode,
        "city":            city,
        "state":           state,
        "country":         "India",
        "phone":           consignee_phone,
        "order":           payload.order_id,
        "payment_mode":    payload.payment_mode,
        "return_pin":      "110019",
        "return_city":     "Delhi",
        "return_phone":    SELLER_PHONE,
        "return_add":      SELLER_ADDRESS,
        "return_state":    "Delhi",
        "return_country":  "India",
        "products_desc":   product_desc,
        "hsn_code":        hsn,
        "cod_amount":      str(payload.cod_amount) if payload.payment_mode == "COD" else "0",
        "order_date":      datetime.now().strftime("%Y-%m-%d"),
        "total_amount":    str(float(order.total_amount)),
        "seller_add":      SELLER_ADDRESS,
        "seller_name":     SELLER_NAME,
        "seller_inv":      order.invoice_number if order.invoice_number not in ("NA", "", None) else payload.order_id,
        "quantity":        str(sum(it.quantity for it in items)),
        "shipment_width":  str(payload.breadth),
        "shipment_height": str(payload.height),
        "weight":          str(payload.weight),
        "shipment_length": str(payload.length),
        "seller_gst_tin":  SELLER_GST,
        "shipping_mode":   "Surface",
        "address_type":    str(address_map.get("address_type") or "home").lower(),
    }

    if payload.e_waybill:
        # ponytail: Delhivery's public docs don't name the create-API key, and
        # e_waybill_id alone got >₹50k pushes rejected; "ewbn" is the key their
        # e-waybill APIs use. Unknown keys are ignored, so send both until the
        # logged reply below shows which one sticks, then drop the other.
        ewb = payload.e_waybill.strip()
        delhivery_order["ewbn"] = ewb
        delhivery_order["e_waybill_id"] = ewb

    body_data = {
        "shipments": [delhivery_order],
        "pickup_location": {
            "name": PICKUP_NAME,
            "add": SELLER_ADDRESS,
            "city": "Delhi",
            "state": "Delhi",
            "country": "India",
            "pin": "110019",   # <-- IMPORTANT: match your address
            "phone": SELLER_PHONE
        }
    }


    url = f"{BASE_URL}/api/cmu/create.json"
    r = await _post(url, body_data)
    # Delhivery rejects with HTTP 200 + a reason only in the body; without this
    # line the reason reaches the browser and nowhere else.
    logger.info("Delhivery create %s (ewb=%s) -> %s %s",
                payload.order_id, payload.e_waybill or "-", r.status_code, r.text[:1000])

    if r.status_code not in (200, 201):
        try:
            error_data = r.json()
        except Exception:
            error_data = r.text
        raise HTTPException(
            502,
            f"Delhivery API error {r.status_code}: {_delhivery_error_message(error_data, r.text[:500])}",
        )

    try:
        result = r.json()
    except Exception:
        raise HTTPException(502, f"Delhivery returned invalid JSON: {r.text[:500]}")

    # ── parse response ────────────────────────────────────────────────────────
    if result.get("success") is False:
        raise HTTPException(502, _delhivery_error_message(result, "Delhivery rejected this shipment"))

    packages = result.get("packages", [])
    if not packages:
        raise HTTPException(502, _delhivery_error_message(result, f"Delhivery returned no package data: {result}"))

    pkg = packages[0]
    pkg_status = str(pkg.get("status") or "").strip().lower()
    if pkg_status in {"fail", "failed", "failure", "error", "rejected"}:
        raise HTTPException(502, _delhivery_error_message(pkg, "Delhivery rejected this shipment"))

    waybill = pkg.get("waybill") or pkg.get("refnum") or ""

    if not waybill:
        raise HTTPException(502, _delhivery_error_message(result, f"No waybill in Delhivery response: {result}"))

    # ── persist to DB ─────────────────────────────────────────────────────────
    order.awb_number      = waybill
    order.courier_partner = "delhivery"
    order.delivery_status = "SHIPPED"
    order.updated_at      = datetime.now()
    db.commit()

    dispatch_notify = None
    try:
        from services.dispatch_slip_service import send_order_dispatch_update

        dispatch_notify = await send_order_dispatch_update(db, payload.order_id)
    except Exception as exc:
        logger.exception("Failed to send dispatch chat update for %s", payload.order_id)
        dispatch_notify = {"success": False, "error": str(exc)}

    return {
        "success":    True,
        "courier_partner": "delhivery",
        "waybill":    waybill,
        "order_id":   payload.order_id,
        "status":     pkg.get("status", ""),
        "remark":     pkg.get("remark", ""),
        "sort_code":  pkg.get("sort_code", ""),
        "dispatch_notify": dispatch_notify,
        "raw":        result,
    }


# ─── 4. TRACK ORDER ───────────────────────────────────────────────────────────
@router.get("/track/{waybill}")
async def track_shipment(waybill: str):
    """Fetch real-time tracking details for a waybill."""
    url = f"{BASE_URL}/api/v1/packages/json/"
    r = await _get(url, params={"waybill": waybill})
    if r.status_code != 200:
        raise HTTPException(502, f"Delhivery tracking error: {r.text}")
    data = r.json()
    ship_detail = data.get("ShipmentData", [{}])[0].get("Shipment", {})
    scans = ship_detail.get("Scans", [])

    timeline = []
    for s in scans:
        scan_detail = s.get("ScanDetail", {})
        timeline.append({
            "date":     scan_detail.get("ScanDateTime", ""),
            "status":   scan_detail.get("Scan", ""),
            "location": scan_detail.get("ScannedLocation", ""),
            "remark":   scan_detail.get("Instructions", ""),
        })
    # Delhivery lists scans oldest-first; the UI highlights index 0 as the latest
    # event (Ekart's route already flips for the same reason).
    timeline.reverse()

    return {
        "waybill":         waybill,
        "status":          ship_detail.get("Status", {}).get("Status", ""),
        "expected_date":   ship_detail.get("ExpectedDeliveryDate", ""),
        "consignee":       ship_detail.get("Consignee", ""),
        "destination":     ship_detail.get("DestinationCity", ""),
        "origin":          ship_detail.get("OriginCity", ""),
        "timeline":        timeline,
        "raw":             ship_detail,
    }


# ─── 5. TRACK BY ORDER_ID (convenience — looks up awb from DB) ───────────────
@router.get("/track-order/{order_id}")
async def track_by_order_id(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    if not order.awb_number or order.awb_number == "To be assigned":
        raise HTTPException(400, "Order has not been pushed to Delhivery yet")
    return await track_shipment(order.awb_number)


# ─── 6. CANCEL SHIPMENT ───────────────────────────────────────────────────────
@router.post("/cancel")
async def cancel_shipment(payload: CancelPayload, db: Session = Depends(get_db)):
    url = f"{BASE_URL}/api/p/edit"
    body = json.dumps({"waybill": payload.waybill, "cancellation": True})
    encoded = f"format=json&data={body}"
    r = await _post(url, encoded)
    if r.status_code != 200:
        raise HTTPException(502, f"Delhivery cancel error: {r.text}")

    # Update DB
    db.execute(
        text("""
            UPDATE orders
               SET delivery_status='NOT_SHIPPED', awb_number=NULL, courier_partner=NULL
             WHERE awb_number=:awb
        """),
        {"awb": payload.waybill},
    )
    db.commit()
    return {"success": True, "waybill": payload.waybill, "response": r.json()}


# ─── 7. SCHEDULE PICKUP ───────────────────────────────────────────────────────
@router.post("/pickup/schedule")
async def schedule_pickup(payload: PickupPayload):
    url = f"{BASE_URL}/fm/request/new/"
    body = {
        "pickup_location":        PICKUP_NAME,
        "expected_package_count": payload.expected_package_count,
        "pickup_date":            payload.pickup_date,
        "pickup_time":            "10:00:00",
    }
    encoded = f"format=json&data={json.dumps(body)}"
    r = await _post(url, encoded)
    if r.status_code != 200:
        raise HTTPException(502, f"Delhivery pickup error: {r.text}")
    return {"success": True, "response": r.json()}


# ─── 8. GET ORDER POD DATA (for offline print) ───────────────────────────────
def build_pod_payload(db: Session, order_id: str) -> Optional[dict]:
    """Everything needed to render a shipping label, or None if no such order.

    Split out of the route so the bulk-slip endpoint can build a whole batch of
    labels in one request instead of one HTTP call per order — the printed
    output must stay byte-identical between the two, so they share this.
    """
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        return None

    customer = None
    row = None
    if order.customer_id:
        row = db.execute(
            text("SELECT name, mobile, email FROM customer WHERE customer_id=:cid"),
            {"cid": order.customer_id},
        ).first()
    elif order.offline_customer_id:
        row = db.execute(
            text("SELECT name, mobile, email FROM offline_customer WHERE customer_id=:cid"),
            {"cid": order.offline_customer_id},
        ).first()
    if row:
        customer = dict(row._mapping)

    address = db.execute(
        text("""
            SELECT a.*, s.name AS state_name
            FROM address a LEFT JOIN state s ON s.state_id = a.state_id
            WHERE a.address_id = :aid
        """),
        {"aid": order.address_id},
    ).first()

    items = db.execute(
        text("""
            SELECT oi.item_id, p.name AS product_name, p.sku_id,
                   oi.quantity, oi.unit_price, oi.total_price
            FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.order_id = :oid
        """),
        {"oid": order_id},
    ).fetchall()

    return {
        "order_id":       order_id,
        "created_at":     str(order.created_at),
        "invoice_number": order.invoice_number,
        "payment_type":   order.payment_type,
        "payment_status": order.payment_status,
        "total_amount":   float(order.total_amount),
        "awb_number":     order.awb_number,
        # Drives the slip's colour coding and which number the barcode encodes.
        # NULL means the order predates multi-courier, so it's Delhivery.
        "courier_partner": order.courier_partner or ("delhivery" if order.awb_number else None),
        "courier_wbn":    order.courier_wbn,
        "courier_vendor": order.courier_vendor,
        "channel":        order.channel,
        "utr_number":     order.utr_number,
        "seller": {
            "name":    SELLER_NAME,
            "address": SELLER_ADDRESS,
            "phone":   "9355754722",
            "email":   "orders@mtm-store.com",
            "website": "www.mtm-store.com",
            "gst":     SELLER_GST,
        },
        "customer":  customer,
        "address":   dict(address._mapping) if address else None,
        "items":     [dict(row._mapping) for row in items],
    }


@router.get("/pod-data/{order_id}")
async def get_pod_data(order_id: str, db: Session = Depends(get_db)):
    """Return all data needed to render an offline POD / shipping label."""
    payload = build_pod_payload(db, order_id)
    if not payload:
        raise HTTPException(404, "Order not found")
    return payload
