"""
ekart.py  —  All Ekart Logistics (Swift/Elite) B2C API operations
------------------------------------------------------------------
Mount this router in your main FastAPI app:

    from routes.ekart import router as ekart_router
    app.include_router(ekart_router)

Required .env keys:
    EKART_CLIENT_ID          = <client id from Ekart onboarding, used in the auth path>
    EKART_USERNAME           = <api username>
    EKART_PASSWORD           = <api password>
    EKART_PICKUP_ALIAS       = <registered pickup address alias, e.g. mTmHo>
    EKART_RETURN_ALIAS       = <registered RTO alias; defaults to EKART_PICKUP_ALIAS>
    EKART_CATEGORY_OF_GOODS  = <default goods category, e.g. Electronics>
    EKART_DEFAULT_TAX_PCT    = <fallback GST %% when the order has none, e.g. 18>

Notes on the API (from the v3.8.9 OpenAPI spec):
  * Auth is a bearer token from POST /integrations/v2/auth/token/{client_id}.
    Ekart caches it server-side for ~24h and returns the same token with a
    decreasing expires_in, so we cache it here too rather than re-fetching.
  * Ekart is an aggregator. Serviceability returns an array of courier groups,
    each with its own TAT and price, and create returns the vendor it picked.
  * Weights are GRAMS here (Delhivery's API uses kg). Dimensions are cm.
  * The track endpoint is public — it takes no Authorization header.
"""

import os
import time
import asyncio
import logging
from datetime import datetime
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text

from database import SessionLocal
from models import Order

logger = logging.getLogger(__name__)

# ─── env ──────────────────────────────────────────────────────────────────────
EKART_CLIENT_ID   = os.getenv("EKART_CLIENT_ID", "")
EKART_USERNAME    = os.getenv("EKART_USERNAME", "")
EKART_PASSWORD    = os.getenv("EKART_PASSWORD", "")
PICKUP_ALIAS      = os.getenv("EKART_PICKUP_ALIAS", "mTmHo")
RETURN_ALIAS      = os.getenv("EKART_RETURN_ALIAS", "") or PICKUP_ALIAS
CATEGORY_OF_GOODS = os.getenv("EKART_CATEGORY_OF_GOODS", "Electronics")
DEFAULT_TAX_PCT   = float(os.getenv("EKART_DEFAULT_TAX_PCT", "18") or 18)

# Ekart requires consignee_alternate_phone and rejects it when it matches the
# primary, but ~81% of our orders hold no second customer number. This is the
# seller's own dispatch line, used as the alternate for those orders: when Ekart
# can't reach the customer, the non-delivery call comes to us and we chase the
# customer ourselves. Env-overridable so the desk number can change without a
# code deploy.
FALLBACK_ALT_PHONE = os.getenv("EKART_FALLBACK_ALT_PHONE", "9355754722")

# Seller identity is shared with the Delhivery integration — same warehouse.
SELLER_GST     = os.getenv("DELHIVERY_SELLER_GST", "")
SELLER_NAME    = os.getenv("DELHIVERY_SELLER_NAME", "")
SELLER_ADDRESS = os.getenv("DELHIVERY_SELLER_ADDRESS", "")

# The spec declares exactly one server. There is no Ekart sandbox: every
# create_shipment call here manifests a real, billable consignment.
BASE_URL = "https://app.elite.ekartlogistics.in"

# Public per-shipment tracking page, documented alongside create_shipment.
PUBLIC_TRACK_URL = f"{BASE_URL}/track"

router = APIRouter(prefix="/ekart", tags=["Ekart"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ─── pydantic ─────────────────────────────────────────────────────────────────
class EkartEstimatePayload(BaseModel):
    order_id: str
    weight: Optional[float] = 0.5          # kg on the wire, converted to grams
    length: Optional[float] = 10           # cm
    breadth: Optional[float] = 10
    height: Optional[float] = 10
    payment_mode: Optional[str] = "Prepaid"
    cod_amount: Optional[float] = 0


class EkartPushPayload(EkartEstimatePayload):
    hsn_code: Optional[str] = None
    e_waybill: Optional[str] = None


class EkartCancelPayload(BaseModel):
    tracking_id: str


# ─── auth ─────────────────────────────────────────────────────────────────────
# Ekart hands back the same token for ~24h. Cache it rather than burning a round
# trip per call, and refresh a minute early to dodge the boundary.
_token_cache: dict = {"value": None, "type": "Bearer", "expires_at": 0.0}
_token_lock = asyncio.Lock()
_TOKEN_SKEW_SECONDS = 60


async def _fetch_token() -> str:
    if not (EKART_CLIENT_ID and EKART_USERNAME and EKART_PASSWORD):
        raise HTTPException(
            500,
            "Ekart is not configured. Set EKART_CLIENT_ID, EKART_USERNAME and "
            "EKART_PASSWORD in the environment.",
        )

    url = f"{BASE_URL}/integrations/v2/auth/token/{EKART_CLIENT_ID}"
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            url,
            json={"username": EKART_USERNAME, "password": EKART_PASSWORD},
        )

    if r.status_code != 200:
        raise HTTPException(502, f"Ekart auth failed ({r.status_code}): {r.text[:300]}")

    try:
        data = r.json()
    except Exception:
        raise HTTPException(502, f"Ekart auth returned invalid JSON: {r.text[:300]}")

    token = data.get("access_token")
    if not token:
        raise HTTPException(502, f"Ekart auth returned no access_token: {data}")

    expires_in = int(data.get("expires_in") or 0)
    _token_cache["value"] = token
    _token_cache["type"] = data.get("token_type") or "Bearer"
    _token_cache["expires_at"] = time.time() + max(0, expires_in - _TOKEN_SKEW_SECONDS)
    return token


async def _auth_header() -> dict:
    async with _token_lock:
        if not _token_cache["value"] or time.time() >= _token_cache["expires_at"]:
            await _fetch_token()
        return {"Authorization": f"{_token_cache['type']} {_token_cache['value']}"}


async def _request(method: str, path: str, *, json_body=None, params=None, auth=True):
    headers = {"Content-Type": "application/json"}
    if auth:
        headers.update(await _auth_header())

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.request(
            method, f"{BASE_URL}{path}", headers=headers, json=json_body, params=params
        )

    # A cached token can be revoked server-side; retry once on 401 with a fresh one.
    if r.status_code == 401 and auth:
        async with _token_lock:
            _token_cache["expires_at"] = 0.0
        headers.update(await _auth_header())
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.request(
                method, f"{BASE_URL}{path}", headers=headers, json=json_body, params=params
            )

    return r


def _ekart_error(r: httpx.Response, fallback: str) -> str:
    """Ekart's error schema is {statusCode, code, message, description, severity}."""
    try:
        data = r.json()
    except Exception:
        return f"{fallback}: {r.text[:300]}"

    if isinstance(data, dict):
        parts = [
            str(data[k]).strip()
            for k in ("message", "description", "remark")
            if data.get(k)
        ]
        # Dedupe: message and description are often identical.
        seen = []
        for p in parts:
            if p and p not in seen:
                seen.append(p)
        if seen:
            return " | ".join(seen)
    return f"{fallback}: {str(data)[:300]}"


# ─── helpers ──────────────────────────────────────────────────────────────────
def _grams(weight_kg: float) -> int:
    """Ekart wants an integer gram weight, minimum 1."""
    return max(1, int(round(float(weight_kg or 0) * 1000)))


def _cm(value: float) -> int:
    """Ekart wants integer centimetres, minimum 1."""
    return max(1, int(round(float(value or 0))))


def _normalize_phone(raw) -> Optional[int]:
    """
    Reduce whatever the DB holds to a bare 10-digit number, or None if it isn't one.

    locationV1.phone is an int64 constrained to 1000000000..9999999999, so +91 /
    leading-0 / punctuation all have to come off. Normalising through one function
    also means the primary/alternate comparison below is digit-for-digit — the same
    number stored as "+91 93557 54722" and "9355754722" must not read as distinct,
    or Ekart rejects the shipment for duplicate phones.
    """
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) > 10:
        digits = digits[-10:]          # drop country code / trunk prefix
    return int(digits) if len(digits) == 10 else None


def _clean_phone(raw) -> int:
    """_normalize_phone, but for fields Ekart cannot accept as missing."""
    phone = _normalize_phone(raw)
    if phone is None:
        raise HTTPException(400, f"Recipient mobile is not a valid 10-digit number: {raw!r}")
    return phone


def _split_gst(total: float, tax_percent: Optional[float]) -> tuple[float, float]:
    """
    Ekart requires total_amount == taxable_amount + tax_value.

    Our prices are GST-inclusive: total_amount = subtotal + delivery_charge, with
    no tax added on top (see ai_order_service). So we back-calculate the split out
    of the total rather than adding tax to it — otherwise we'd declare more than
    the customer was actually charged.
    """
    total = round(float(total or 0), 2)
    pct = float(tax_percent if tax_percent not in (None, 0) else DEFAULT_TAX_PCT)
    taxable = round(total / (1 + pct / 100), 2)
    tax_value = round(total - taxable, 2)
    # taxable_amount has `minimum: 1` in the spec; guard tiny/zero orders.
    if taxable < 1:
        return total, 0.0
    return taxable, tax_value


def _load_order_context(db: Session, order_id: str):
    """Gather order + customer + address + items, mirroring the Delhivery route."""
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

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
    customer = dict(row._mapping) if row else None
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
        {"oid": order_id},
    ).fetchall()
    if not items:
        raise HTTPException(400, "Order has no items")

    return order, customer, address, items


# ─── 1. SERVICEABILITY + RATE + TAT (single call) ─────────────────────────────
@router.post("/estimate")
async def estimate(payload: EkartEstimatePayload, db: Session = Depends(get_db)):
    """
    Ekart's v3 serviceability answers all three questions the compare step asks —
    serviceable?, how much?, how long? — in one request, per courier group.

    Returns the cheapest group as the headline quote, plus the full list.
    """
    order, _customer, address, _items = _load_order_context(db, payload.order_id)

    pickup_pin = os.getenv("EKART_PICKUP_PINCODE", "") or os.getenv("DELHIVERY_PICKUP_PINCODE", "110019")
    drop_pin = str(address.pincode or "").strip()
    if not drop_pin:
        raise HTTPException(400, "Delivery address has no pincode")

    is_cod = str(payload.payment_mode or "").upper() == "COD"
    body = {
        "pickupPincode": str(pickup_pin),
        "dropPincode": drop_pin,
        "length": str(_cm(payload.length)),
        "width": str(_cm(payload.breadth)),
        "height": str(_cm(payload.height)),
        "weight": str(_grams(payload.weight)),
        "paymentType": "COD" if is_cod else "Prepaid",
        "invoiceAmount": str(float(order.total_amount or 0)),
    }
    if is_cod:
        body["codAmount"] = str(float(payload.cod_amount or 0))

    r = await _request("POST", "/data/v3/serviceability", json_body=body)
    if r.status_code != 200:
        raise HTTPException(502, _ekart_error(r, "Ekart serviceability error"))

    try:
        groups = r.json() or []
    except Exception:
        raise HTTPException(502, f"Ekart returned invalid JSON: {r.text[:300]}")

    if not isinstance(groups, list) or not groups:
        return {
            "courier": "ekart",
            "serviceable": False,
            "pincode": drop_pin,
            "options": [],
            "message": "No Ekart courier partner services this pincode for these dimensions.",
        }

    def _total(group):
        charges = group.get("forwardDeliveredCharges") or {}
        try:
            return float(charges.get("totalForwardDeliveredEstimate") or 0)
        except (TypeError, ValueError):
            return 0.0

    options = []
    for g in groups:
        tat = g.get("tat") or {}
        options.append({
            "courier_group": g.get("courierGroup") or "",
            "cost": _total(g),
            "tat_min": tat.get("min"),
            "tat_max": tat.get("max"),
            "charges": g.get("forwardDeliveredCharges") or {},
        })

    # Priced options first (a 0 usually means "not quoted"), cheapest wins.
    priced = [o for o in options if o["cost"] > 0]
    best = min(priced, key=lambda o: o["cost"]) if priced else options[0]

    return {
        "courier": "ekart",
        "serviceable": True,
        "pincode": drop_pin,
        "cost": best["cost"],
        "tat_min": best["tat_min"],
        "tat_max": best["tat_max"],
        "courier_group": best["courier_group"],
        "estimate_quality": "quoted",   # real Ekart quote, not a heuristic
        "options": options,
    }


# ─── 2. PINCODE SERVICEABILITY (lightweight, no dimensions) ───────────────────
@router.get("/serviceability/{pincode}")
async def check_serviceability(pincode: str):
    """Simple pincode check — mirrors the Delhivery serviceability response shape."""
    r = await _request("GET", f"/api/v2/serviceability/{pincode}")
    if r.status_code != 200:
        raise HTTPException(502, _ekart_error(r, "Ekart serviceability error"))

    data = r.json()
    details = data.get("details") or {}
    return {
        "serviceable": bool(data.get("status")),
        "pincode": pincode,
        "cod": details.get("cod"),
        "max_cod_amount": details.get("max_cod_amount"),
        "pickup": details.get("forward_pickup"),
        "city": details.get("city", ""),
        "state": details.get("state", ""),
        "remark": data.get("remark", ""),
    }


# ─── 3. PUSH ORDER TO EKART ───────────────────────────────────────────────────
@router.post("/push-order")
async def push_order_to_ekart(payload: EkartPushPayload, db: Session = Depends(get_db)):
    """
    Create a real Ekart shipment and store the returned tracking id.

    On success: orders.awb_number = Ekart tracking_id, courier_partner = 'ekart',
    courier_wbn = the vendor waybill the label barcode must encode.
    """
    order, customer, address, items = _load_order_context(db, payload.order_id)

    if order.awb_number and order.awb_number not in ("", "To be assigned"):
        return {
            "success": True,
            "already_pushed": True,
            "tracking_id": order.awb_number,
            "courier_partner": order.courier_partner or "delhivery",
            "message": "Order already pushed to a courier",
        }

    address_map = dict(address._mapping)
    consignee_name = str(address_map.get("name") or customer.get("name") or "").strip()
    if not consignee_name:
        raise HTTPException(400, "Delivery address is missing recipient name")
    consignee_phone = _clean_phone(address_map.get("mobile") or customer.get("mobile"))

    # Ekart rejects the shipment (SWIFT_VALIDATION_EXCEPTION) if the alternate phone
    # equals the primary, so send the first candidate that is genuinely different:
    # the customer's own second number where we have one, else the seller dispatch
    # line. Comparing against consignee_phone at every step also covers the case
    # where the delivery contact IS the dispatch line (test orders), which would
    # otherwise trip the same rejection.
    alternate_phone = next(
        (
            candidate
            for candidate in (
                _normalize_phone(address_map.get("alternate_phone")),
                _normalize_phone(customer.get("mobile")),
                _normalize_phone(FALLBACK_ALT_PHONE),
            )
            if candidate is not None and candidate != consignee_phone
        ),
        None,
    )

    addr_line = str(address.address_line or "").strip()
    locality = str(address.locality or "").strip()
    full_address = f"{addr_line}, {locality}" if locality else addr_line
    if not full_address:
        raise HTTPException(400, "Delivery address is empty")

    is_cod = str(payload.payment_mode or "").upper() == "COD"
    cod_amount = float(payload.cod_amount or 0) if is_cod else 0.0
    # cod_amount has `maximum: 49999` in the spec — fail clearly rather than let
    # Ekart reject the whole manifest with a generic validation error.
    if cod_amount > 49999:
        raise HTTPException(400, f"COD amount ₹{cod_amount:,.0f} exceeds Ekart's ₹49,999 limit")

    total_amount = float(order.total_amount or 0)
    taxable_amount, tax_value = _split_gst(total_amount, order.tax_percent)

    # invoice_number/invoice_date are required by the shipment schema, but orders
    # are routinely shipped before the Zoho invoice exists. Fall back to the order
    # id exactly as the Delhivery route already does for seller_inv.
    invoice_number = (
        order.invoice_number
        if order.invoice_number not in ("NA", "", None)
        else payload.order_id
    )

    products_desc = ", ".join(f"{it.product_name} x{it.quantity}" for it in items)

    shipment = {
        "seller_name":    SELLER_NAME,
        "seller_address": SELLER_ADDRESS,
        "seller_gst_tin": SELLER_GST,
        # We don't split GST by CGST/SGST/IGST per consignee, so declare 0 here and
        # carry the whole levy in tax_value, which is what reconciles to the total.
        "consignee_gst_amount": 0,
        "order_number":   payload.order_id,
        "invoice_number": invoice_number,
        "invoice_date":   datetime.now().strftime("%Y-%m-%d"),
        "consignee_name": consignee_name,
        "payment_mode":   "COD" if is_cod else "Prepaid",
        "category_of_goods": CATEGORY_OF_GOODS,
        "products_desc":  products_desc,
        "total_amount":   round(total_amount, 2),
        "tax_value":      tax_value,
        "taxable_amount": taxable_amount,
        "commodity_value": str(taxable_amount),
        "cod_amount":     cod_amount,
        # Required by the schema, but the docs say it's only meaningful for reverse
        # (Pickup) shipments. Forward shipments send it empty.
        "return_reason":  "",
        "quantity":       int(sum(it.quantity for it in items)),
        "weight":         _grams(payload.weight),
        "length":         _cm(payload.length),
        "height":         _cm(payload.height),
        "width":          _cm(payload.breadth),
        "drop_location": {
            "location_type": "Home",
            "address": full_address,
            "city":    str(address.city or "").strip(),
            "state":   str(getattr(address, "state_name", "") or "").strip(),
            "country": "India",
            "name":    consignee_name,
            "phone":   consignee_phone,
            "pin":     int(str(address.pincode).strip()),
        },
        # Addresses are pre-registered with Ekart, so the docs let us send just the
        # alias instead of the full location object.
        "pickup_location": {"name": PICKUP_ALIAS},
        "return_location": {"name": RETURN_ALIAS},
    }

    if alternate_phone is not None:
        shipment["consignee_alternate_phone"] = str(alternate_phone)
    if payload.hsn_code:
        shipment["hsn_code"] = payload.hsn_code
    if payload.e_waybill:
        shipment["ewbn"] = payload.e_waybill

    r = await _request("PUT", "/api/v1/package/create", json_body=shipment)
    if r.status_code not in (200, 201):
        message = _ekart_error(r, f"Ekart API error {r.status_code}")
        # We only omit the alternate phone when even the dispatch-line fallback
        # matches the primary — i.e. the order is being delivered to our own number.
        # Ekart requires the field, so name the actual cause rather than let the
        # operator retry a push that cannot succeed.
        if alternate_phone is None and "alternate" in message.lower():
            message += (
                f" — no alternate phone could be sent: this order's delivery number "
                f"is {consignee_phone}, which matches the fallback alternate. Add a "
                f"different alternate phone to the delivery address and push again."
            )
        raise HTTPException(502, message)

    try:
        result = r.json()
    except Exception:
        raise HTTPException(502, f"Ekart returned invalid JSON: {r.text[:300]}")

    if not result.get("status"):
        raise HTTPException(502, result.get("remark") or "Ekart rejected this shipment")

    tracking_id = result.get("tracking_id") or ""
    if not tracking_id:
        raise HTTPException(502, f"No tracking_id in Ekart response: {result}")

    barcodes = result.get("barcodes") or {}

    order.awb_number      = tracking_id
    order.courier_partner = "ekart"
    order.courier_wbn     = barcodes.get("wbn") or None
    order.courier_vendor  = result.get("vendor") or None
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
        "success":         True,
        "courier_partner": "ekart",
        "tracking_id":     tracking_id,
        "waybill":         tracking_id,   # keep the Delhivery-shaped key for callers
        "vendor":          result.get("vendor", ""),
        "barcodes":        barcodes,
        "order_id":        payload.order_id,
        "remark":          result.get("remark", ""),
        "track_url":       f"{PUBLIC_TRACK_URL}/{tracking_id}",
        "dispatch_notify": dispatch_notify,
        "raw":             result,
    }


# ─── 4. TRACK ─────────────────────────────────────────────────────────────────
@router.get("/track/{tracking_id}")
async def track_shipment(tracking_id: str):
    """
    Fetch tracking for an Ekart tracking id and normalise it into the same shape
    the Delhivery route returns, so the frontend timeline renders either one.

    This endpoint is public on Ekart's side — no bearer token needed.
    """
    r = await _request("GET", f"/api/v1/track/{tracking_id}", auth=False)
    if r.status_code != 200:
        raise HTTPException(502, _ekart_error(r, "Ekart tracking error"))

    data = r.json() or {}
    track = data.get("track") or {}

    def _iso(ms):
        if not ms:
            return ""
        try:
            return datetime.fromtimestamp(int(ms) / 1000).isoformat()
        except (TypeError, ValueError, OSError):
            return ""

    # track.details holds every status update; fall back to the top-level scan when
    # a shipment is new enough to have no detail array yet.
    details = track.get("details") or []
    if not details and track.get("status"):
        details = [track]

    timeline = [
        {
            "date":     _iso(d.get("ctime")),
            "status":   d.get("status", ""),
            "location": d.get("location", "") or "",
            "remark":   d.get("desc", "") or "",
        }
        for d in details
    ]
    # Ekart returns oldest-first; the UI highlights index 0 as the latest event.
    timeline.reverse()

    return {
        "courier_partner": "ekart",
        "waybill":         tracking_id,
        "status":          track.get("status", ""),
        "expected_date":   _iso(data.get("edd")),
        "consignee":       "",
        "destination":     "",
        "origin":          "",
        "ndr_status":      track.get("ndrStatus", ""),
        "attempts":        track.get("attempts"),
        "track_url":       f"{PUBLIC_TRACK_URL}/{tracking_id}",
        "timeline":        timeline,
        "raw":             data,
    }


@router.get("/track-order/{order_id}")
async def track_by_order_id(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    if not order.awb_number or order.awb_number == "To be assigned":
        raise HTTPException(400, "Order has not been pushed to Ekart yet")
    return await track_shipment(order.awb_number)


# ─── 5. CANCEL SHIPMENT ───────────────────────────────────────────────────────
@router.post("/cancel")
async def cancel_shipment(payload: EkartCancelPayload, db: Session = Depends(get_db)):
    r = await _request(
        "DELETE", "/api/v1/package/cancel", params={"tracking_id": payload.tracking_id}
    )
    if r.status_code != 200:
        raise HTTPException(502, _ekart_error(r, "Ekart cancel error"))

    db.execute(
        text("""
            UPDATE orders
               SET delivery_status='NOT_SHIPPED', awb_number=NULL,
                   courier_partner=NULL, courier_wbn=NULL, courier_vendor=NULL
             WHERE awb_number=:awb
        """),
        {"awb": payload.tracking_id},
    )
    db.commit()
    return {"success": True, "tracking_id": payload.tracking_id, "response": r.json()}


# ─── 6. DOWNLOAD EKART'S OWN LABEL PDF ────────────────────────────────────────
@router.post("/label")
async def download_label(payload: EkartCancelPayload):
    """
    Ekart renders its own compliant shipping label. Our POD slip is the packing
    document; this is here for when the vendor requires their label on the box.
    """
    r = await _request(
        "POST", "/api/v1/package/label", json_body={"ids": [payload.tracking_id]}
    )
    if r.status_code != 200:
        raise HTTPException(502, _ekart_error(r, "Ekart label error"))

    from fastapi.responses import Response

    return Response(
        content=r.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="ekart-{payload.tracking_id}.pdf"'
        },
    )
