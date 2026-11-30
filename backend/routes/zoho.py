# routes/zoho.py

from io import BytesIO
from fastapi import APIRouter, HTTPException, Request, Depends
from fastapi.responses import RedirectResponse, StreamingResponse
import requests
import os
import time
import json
import logging
from datetime import datetime
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, text
from dotenv import load_dotenv

from auth.clerk_auth import get_current_user as require_user
from database import get_db
from models import Order
from routes.orders import notify_order_change
from services import icici_settlements, razorpay_settlements, zoho_reconciliation
from services.courier_tracking import ZOHO_DISPATCH_FIELD_ID, dispatched_via

load_dotenv()

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/zoho", tags=["Zoho Books"])

# --------------------------------------------------
# ENV
# --------------------------------------------------
ZOHO_CLIENT_ID = os.getenv("ZOHO_CLIENT_ID")
ZOHO_CLIENT_SECRET = os.getenv("ZOHO_CLIENT_SECRET")
ZOHO_ORG_ID = os.getenv("ZOHO_ORG_ID")
ZOHO_REDIRECT_URI = os.getenv(
    "ZOHO_REDIRECT_URI",
    "http://localhost:8000/zoho/oauth/callback"
)

ACCOUNTS_BASE = "https://accounts.zoho.in"
TOKEN_URL = f"{ACCOUNTS_BASE}/oauth/v2/token"
AUTH_URL = f"{ACCOUNTS_BASE}/oauth/v2/auth"
ZOHO_API_BASE = "https://www.zohoapis.in/books/v3"

TOKENS_FILE = ".zoho_tokens.json"

# --------------------------------------------------
# TOKEN STORAGE
# --------------------------------------------------
def _load_tokens():
    try:
        with open(TOKENS_FILE, "r") as f:
            return json.load(f)
    except:
        return {
            "access_token": None,
            "refresh_token": None,
            "expires_at": 0,
        }


def _save_tokens(t):
    with open(TOKENS_FILE, "w") as f:
        json.dump(t, f)


tokens = _load_tokens()

# --------------------------------------------------
# OAUTH
# --------------------------------------------------
@router.get("/auth")
def zoho_auth():
    url = (
        f"{AUTH_URL}?response_type=code"
        f"&client_id={ZOHO_CLIENT_ID}"
        f"&scope=ZohoBooks.fullaccess.all"
        f"&redirect_uri={ZOHO_REDIRECT_URI}"
        f"&access_type=offline"
        f"&prompt=consent"
    )
    return RedirectResponse(url)


@router.get("/oauth/callback")
def zoho_callback(request: Request):
    code = request.query_params.get("code")
    if not code:
        raise HTTPException(400, "Missing ?code")

    res = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": ZOHO_CLIENT_ID,
            "client_secret": ZOHO_CLIENT_SECRET,
            "redirect_uri": ZOHO_REDIRECT_URI,
            "code": code,
        },
    ).json()

    if "access_token" not in res:
        raise HTTPException(400, res)

    tokens["access_token"] = res["access_token"]
    tokens["refresh_token"] = res.get(
        "refresh_token", tokens.get("refresh_token")
    )
    tokens["expires_at"] = time.time() + res.get("expires_in", 3600)

    _save_tokens(tokens)
    return {"success": True}


# --------------------------------------------------
# TOKEN REFRESH
# --------------------------------------------------
import time
import requests

def ensure_access_token():
    logger.debug("Checking existing access token...")

    if tokens.get("access_token") and time.time() < tokens["expires_at"]:
        remaining = int(tokens["expires_at"] - time.time())
        logger.debug(f"Using cached access token (expires in {remaining}s)")
        return tokens["access_token"]

    logger.debug("Access token missing or expired. Refreshing...")

    start_time = time.time()

    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens.get("refresh_token"),
            "client_id": ZOHO_CLIENT_ID,
            "client_secret": ZOHO_CLIENT_SECRET,
        },
    )

    logger.debug(f"Token API status: {response.status_code}")

    try:
        r = response.json()
    except Exception as e:
        logger.error(f"Failed to parse token response JSON: {e}")
        logger.debug(f"Raw response: {response.text}")
        raise HTTPException(500, "Invalid token response")

    logger.debug(f"Token API response keys: {list(r.keys())}")

    if "access_token" not in r:
        logger.error(f"No access_token in response: {r}")
        raise HTTPException(401, r)

    access_token = r["access_token"]
    expires_in = r.get("expires_in", 3600)

    logger.debug(f"New access token received: {access_token[:10]}...")
    logger.debug(f"Token expires in: {expires_in}s")

    tokens["access_token"] = access_token
    tokens["expires_at"] = time.time() + expires_in

    logger.debug("Saving tokens...")
    _save_tokens(tokens)

    total_time = time.time() - start_time
    logger.debug(f"Token refresh completed in {total_time:.2f}s")

    return access_token


def zoho_headers():
    return {
        "Authorization": f"Zoho-oauthtoken {ensure_access_token()}",
        "Content-Type": "application/json",
        "X-com-zoho-books-organizationid": ZOHO_ORG_ID,
    }


# --------------------------------------------------
# ZOHO ITEM LOOKUP
# --------------------------------------------------
def normalize(s: str):
    return s.strip().lower() if s else ""


def get_zoho_item_by_sku(sku: str):
    r = requests.get(
        f"{ZOHO_API_BASE}/items",
        headers=zoho_headers(),
        params={"search_text": sku},
    ).json()

    if r.get("code") != 0:
        raise HTTPException(400, r)

    norm_sku = normalize(sku)

    for item in r.get("items", []):
        if normalize(item.get("sku")) == norm_sku:
            return item

    return None


# --------------------------------------------------
# NORMALIZE MOBILE — returns bare 10-digit number
# --------------------------------------------------
def normalize_mobile(mobile: str) -> str:
    """Strip country code prefix and return a 10-digit mobile number."""
    m = mobile.strip()
    if m.startswith("+91"):
        return m[3:]
    if m.startswith("91") and len(m) == 12:
        return m[2:]
    return m


# --------------------------------------------------
# SPLIT NAME — first two words → first_name, rest → last_name
# --------------------------------------------------
def split_name(full_name: str) -> tuple[str, str]:
    """
    Split a full name into first_name and last_name.
    - 1 word  → first_name=word, last_name=""
    - 2 words → first_name=word1, last_name=word2
    - 3+ words → first_name="word1 word2", last_name=rest
    """
    parts = full_name.strip().split()
    if len(parts) == 0:
        return ("", "")
    if len(parts) == 1:
        return (parts[0], "")
    if len(parts) == 2:
        return (parts[0], parts[1])
    return (" ".join(parts[:2]), " ".join(parts[2:]))


# --------------------------------------------------
# SPLIT ADDRESS — halve by char count, break at word boundary
# --------------------------------------------------
def split_address(address_line: str) -> tuple[str, str]:
    """
    Split address_line into two halves at the midpoint,
    walking back to the nearest space so no word is cut.
    Returns (line1, line2). line2 is empty if address is short.
    """
    s = address_line.strip()
    if not s:
        return ("", "")

    mid = len(s) // 2
    split_at = s.rfind(" ", 0, mid + 1)
    if split_at == -1:
        split_at = s.find(" ", mid)
    if split_at == -1:
        return (s, "")

    return (s[:split_at].strip(), s[split_at:].strip())


# --------------------------------------------------
# SALESPERSONS — mirrored in MySQL
#
# Every invoice dialog needs this list, so it is served from a local copy and
# Zoho is asked only to seed it and when an admin presses Sync. When the
# copy actually changes, an order-change event with action "salespersons" goes
# out on the orders socket so open browsers drop their cached list.
# Zoho answers /salespersons under "data", not "salespersons" — reading the
# wrong key is why this endpoint used to look empty and fell back to scraping
# recent invoices.
# --------------------------------------------------
def _admin_or_super(user: dict) -> bool:
    """Admin or super admin — not manager, although managers carry fol_is_admin."""
    return bool(user.get("fol_is_super_admin")
                or (user.get("fol_is_admin") and not user.get("fol_is_manager")))

_SALESPERSON_DDL = """
CREATE TABLE IF NOT EXISTS zoho_salespersons (
    salesperson_id VARCHAR(32) NOT NULL PRIMARY KEY,
    name VARCHAR(255) NOT NULL DEFAULT '',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    synced_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


def _sync_salespersons(db: Session) -> None:
    listed = requests.get(f"{ZOHO_API_BASE}/salespersons", headers=zoho_headers()).json()
    if listed.get("code") != 0:
        raise HTTPException(400, listed)
    fresh = {
        (s["salesperson_id"], s.get("salesperson_name") or "", 1 if s.get("is_active", True) else 0)
        for s in listed.get("data") or listed.get("salespersons") or []
    }
    old = {
        (r.salesperson_id, r.name, int(r.is_active))
        for r in db.execute(text("SELECT salesperson_id, name, is_active FROM zoho_salespersons"))
    }
    now = datetime.utcnow()
    db.execute(text("DELETE FROM zoho_salespersons"))
    for sid, name, active in fresh:
        db.execute(
            text("INSERT INTO zoho_salespersons VALUES (:sid, :name, :active, :now)"),
            {"sid": sid, "name": name, "active": active, "now": now},
        )
    db.commit()
    if fresh != old:
        notify_order_change(None, "salespersons")


@router.get("/salespersons")
def get_salespersons(
    refresh: bool = False,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """Response shape: {"salespersons": [{"salesperson_id": "...", "name": "..."}]}"""
    db.execute(text(_SALESPERSON_DDL))
    last = db.execute(text("SELECT MAX(synced_at) FROM zoho_salespersons")).scalar()
    # Zoho is read once to seed the copy, then only when an admin presses Sync.
    if not last or (refresh and _admin_or_super(user)):
        try:
            _sync_salespersons(db)
        except Exception as exc:
            db.rollback()
            if not last:
                raise
            logger.warning("Salesperson sync failed, serving cached list: %s", exc)
    rows = db.execute(
        text("SELECT salesperson_id, name FROM zoho_salespersons WHERE is_active = 1 ORDER BY name")
    ).fetchall()
    return {"salespersons": [{"salesperson_id": r.salesperson_id, "name": r.name} for r in rows]}


# --------------------------------------------------
# CREATE INVOICE — request body schema
# --------------------------------------------------
from pydantic import BaseModel
from typing import Dict, Optional

class InvoiceRequest(BaseModel):
    salesperson_id: Optional[str] = None
    # product_id -> GST-exclusive rate. Admin / super admin only (create_invoice enforces it);
    # changes what Zoho bills, never order_items or orders.total_amount.
    item_prices: Dict[int, float] = {}

DEFAULT_SALESPERSON_ID = "657895000001889087"

# --------------------------------------------------
# ORDER → ZOHO DOCUMENT PAYLOAD
#
# Invoices and estimates (quotations) take the same body in Zoho Books — same
# contact resolution, same line items, same GST-exclusive rate maths. Only the
# endpoint they get POSTed to differs, so both are built here.
# --------------------------------------------------
def _load_order(order_id: str, db: Session) -> Order:
    order_row = (
        db.query(Order)
        .filter(Order.order_id == order_id)
        .first()
    )

    if not order_row:
        raise HTTPException(404, "Order not found")

    return order_row


def _delivery_per_unit(order_row: Order, items: list) -> float:
    # DELIVERY
    # Wix (routes/wix_sync.py) already bakes delivery_per_unit into each
    # order_item's unit_price at ingestion time, so delivery_charge must be
    # zeroed here or it gets double-counted on the invoice. mtm-store.com's own
    # checkout does the same (its item prices are already delivery-inclusive —
    # same reason the affiliate shop_now price is product price + delivery_cost),
    # so it needs the same treatment; 'online'/'website' are the other raw
    # channel values mtm-store orders can carry (see routes/dashboard.py's
    # ch_case mapping to the "mTm Store" bucket).
    delivery_charge = float(order_row.delivery_charge or 0)
    if (order_row.channel or "").lower() in ("wix", "mtm-store", "online", "website"):
        delivery_charge = 0

    # AI_ASSISTANT orders are not consistent about this: some store
    # total_amount = items + delivery, others fold delivery into unit_price and
    # leave total_amount equal to the line total, while delivery_charge stays
    # populated either way. Adding it blindly billed those second ones ~₹90 over.
    # So trust the order's own arithmetic rather than its channel: if the lines
    # already add up to total_amount, delivery is inside them and adding it again
    # is double-billing. This subsumes the channel list above for every channel
    # whose prices are delivery-inclusive.
    items_sum = round(
        sum(float(i["unit_price"]) * int(i["quantity"]) for i in items), 2
    )
    order_total = round(float(order_row.total_amount or 0), 2)
    if delivery_charge and order_total and abs(items_sum - order_total) < 0.01:
        delivery_charge = 0

    total_qty = sum(int(i["quantity"]) for i in items)
    return round(delivery_charge / total_qty, 2) if total_qty else 0



def _line_rate_ex_gst(unit_price: float, delivery_per_unit: float, override: Optional[float]) -> float:
    """GST-exclusive rate for one invoice line — what Zoho's `rate` field
    actually stores. An override is taken as-is, already GST-exclusive (it's
    meant to match a purchase order, which is quoted ex-GST) — no /1.18, no
    delivery folded in, no relation to orders.total_amount. Without one, the
    order's own unit_price + delivery is divided by 1.18 as usual."""
    if override is not None:
        return round(float(override), 2)
    return round((float(unit_price) + delivery_per_unit) / 1.18, 2)


def _order_customer_row(order_row: Order, db: Session) -> dict:
    if order_row.customer_id:
        cust = db.execute(
            text("""
                SELECT name, mobile, email, gst_number
                FROM customer
                WHERE customer_id = :cid
            """),
            {"cid": order_row.customer_id},
        ).first()
    else:
        cust = db.execute(
            text("""
                SELECT name, mobile, email, gst_number
                FROM offline_customer
                WHERE customer_id = :cid
            """),
            {"cid": order_row.offline_customer_id},
        ).first()

    if not cust:
        raise HTTPException(400, "Customer not found")

    return dict(cust._mapping)


# --------------------------------------------------
# ORDER ADDRESS + PRICED LINE ITEMS
#
# Shared by the single-order flow below and the bulk-batch invoice flow
# further down. item_prices, when given, is a {product_id: rate} map — rate
# is GST-exclusive (matches how a purchase order is quoted), and any product
# in the map bills at that rate on every line for that product, in place of
# the order's own order_items.unit_price, without touching order_items or
# orders.total_amount. The packing slip keeps the original figure; only what
# Zoho bills changes, and only for listed products.
# --------------------------------------------------
def _order_address_and_items(
    order_id: str, order_row: Order, db: Session, item_prices: Optional[Dict[int, float]] = None,
) -> tuple[dict, list]:
    # ADDRESS
    # name/mobile come from the address, not the customer: on a bulk batch a
    # repeated mobile makes several consignees share one offline_customer row,
    # so the customer's name is whoever was entered first. The address carries
    # this dispatch's own consignee — the same thing the slip and the courier
    # use (see routes/bulk_orders.py._create_one).
    addr = db.execute(
        text("""
            SELECT
                a.name AS consignee_name,
                a.mobile AS consignee_mobile,
                a.address_line,
                a.city,
                a.pincode,
                s.name AS state_name,
                s.abbreviation AS state_code
            FROM address a
            JOIN state s ON s.state_id = a.state_id
            WHERE a.address_id = :aid
        """),
        {"aid": order_row.address_id},
    ).first()

    if not addr:
        raise HTTPException(400, "Address missing")

    addr = dict(addr._mapping)

    # ITEMS
    items = db.execute(
        text("""
            SELECT product_id, quantity, unit_price
            FROM order_items
            WHERE order_id = :oid
        """),
        {"oid": order_id},
    ).fetchall()

    if not items:
        raise HTTPException(400, "Order has no items")

    items = [dict(i._mapping) for i in items]

    # SERIALS
    serial_rows = db.execute(
        text("""
            SELECT device_srno, sku_id
            FROM device_transaction
            WHERE order_id = :oid AND in_out = 2
        """),
        {"oid": order_id},
    ).fetchall()

    serial_map = {}
    for r in serial_rows:
        serial_map.setdefault(r.sku_id, []).append(r.device_srno)

    delivery_per_unit = _delivery_per_unit(order_row, items)

    line_items = []
    for item in items:
        sku = db.execute(
            text("SELECT zoho_sku FROM products WHERE product_id = :pid"),
            {"pid": item["product_id"]},
        ).scalar()

        if not sku:
            raise HTTPException(
                400,
                f"Zoho SKU not linked for product_id {item['product_id']}",
            )

        z = get_zoho_item_by_sku(sku)
        if not z:
            raise HTTPException(400, f"Zoho SKU {sku} not found")

        product_name = db.execute(
            text("SELECT name FROM products WHERE product_id = :pid"),
            {"pid": item["product_id"]},
        ).scalar() or z["name"]

        device_sku = db.execute(
            text("SELECT sku_id FROM products WHERE product_id = :pid"),
            {"pid": item["product_id"]}
        ).scalar()

        serials = serial_map.get(device_sku, [])

        desc = product_name + (
            f" | Serial Numbers: {', '.join(serials)}"
            if serials else ""
        )

        rate_ex_gst = _line_rate_ex_gst(
            item["unit_price"], delivery_per_unit,
            (item_prices or {}).get(item["product_id"]),
        )

        line_items.append({
            "item_id": z["item_id"],
            "quantity": item["quantity"],
            "rate": rate_ex_gst,
            "description": desc,
        })

    return addr, line_items


def _build_document_payload(
    order_id: str, order_row: Order, db: Session, item_prices: Optional[Dict[int, float]] = None,
) -> dict:
    cust = _order_customer_row(order_row, db)
    addr, line_items = _order_address_and_items(order_id, order_row, db, item_prices=item_prices)

    # --------------------------------------------------
    # CONTACT PAYLOAD
    # --------------------------------------------------
    gst_no = cust.get("gst_number")
    gst_treatment = "business_gst" if gst_no else "consumer"

    addr_line1, addr_line2 = split_address(addr["address_line"])

    mobile_raw = cust.get("mobile", "")
    mobile_10 = normalize_mobile(mobile_raw) if mobile_raw else ""
    # Bare 10-digit number — no +91 embedded. Zoho's contact form now expects
    # the dialing code separately (org default country is being set to India in
    # Zoho Books directly, so it can auto-assign +91 without us specifying it),
    # and embedding "+91" in the string just trips its country-code parser.
    # mobile_with_code (kept for the existing-contact phone lookup below only)
    # still tries the +91-prefixed variant, since older contacts may have been
    # saved with it before this change.
    mobile_with_code = f"+91{mobile_10}" if mobile_10 else ""

    cust_first_name, cust_last_name = split_name(cust["name"])

    contact_payload = {
        "contact_name": cust["name"],
        # Zoho stores customers and vendors in the same /contacts collection.
        # Without this the new contact can be created as the wrong type, and an
        # invoice can only be raised against a contact_type=customer record.
        "contact_type": "customer",
        "first_name": cust_first_name,
        "last_name": cust_last_name,
        "email": cust.get("email", ""),
        "phone": mobile_10,
        "mobile": mobile_10,
        "gst_treatment": gst_treatment,
        **({"gst_no": gst_no} if gst_no else {}),
        "billing_address": {
            "address": addr_line1,
            "street2": addr_line2,
            "city": addr["city"],
            "state": addr["state_name"],
            "zip": addr["pincode"],
            "country": "India",
            "phone": mobile_10,
        },
        "shipping_address": {
            "address": addr_line1,
            "street2": addr_line2,
            "city": addr["city"],
            "state": addr["state_name"],
            "zip": addr["pincode"],
            "country": "India",
            "phone": mobile_10,
        },
        "contact_persons": [
            {
                "first_name": cust_first_name,
                "last_name": cust_last_name,
                "email": cust.get("email", ""),
                "phone": mobile_10,
                "mobile": mobile_10,
                "is_primary_contact": True,
            }
        ],
    }

    # --------------------------------------------------
    # CUSTOMER LOOKUP — email, then phone with/without +91
    #
    # Every search below is pinned to contact_type=customer. Zoho keeps
    # customers and vendors in one /contacts collection, so an unfiltered search
    # happily returns the vendor record for anyone who is both — a supplier who
    # also buys from us. Taking contacts[0] then hands the invoice a vendor
    # contact_id and Zoho rejects the whole POST. (Seen on order 00117#05821:
    # GreenPay Technologies exists twice under the same email, vendor first.)
    # --------------------------------------------------
    contact_id = None

    # 1a) Search by email
    if cust.get("email"):
        r = requests.get(
            f"{ZOHO_API_BASE}/contacts",
            headers=zoho_headers(),
            params={"email": cust["email"], "contact_type": "customer"},
        ).json()
        if r.get("contacts"):
            contact_id = r["contacts"][0]["contact_id"]
            logger.debug(f"Contact found by email: {contact_id}")

    # 1b) Search by phone — try both 10-digit and +91 variant
    if not contact_id and mobile_10:
        for phone_variant in (mobile_10, mobile_with_code):
            r = requests.get(
                f"{ZOHO_API_BASE}/contacts",
                headers=zoho_headers(),
                params={"phone": phone_variant, "contact_type": "customer"},
            ).json()
            if r.get("contacts"):
                contact_id = r["contacts"][0]["contact_id"]
                logger.debug(f"Contact found by phone ({phone_variant}): {contact_id}")
                break

    # 1c) Create if still not found
    if not contact_id:
        logger.debug("No existing contact found. Creating new contact...")
        created = requests.post(
            f"{ZOHO_API_BASE}/contacts",
            headers=zoho_headers(),
            json=contact_payload,
        ).json()
        logger.debug(f"Contact create response: {created}")
        contact_id = created.get("contact", {}).get("contact_id")

    if not contact_id:
        zoho_message = created.get("message") or "no message"
        zoho_code = created.get("code")
        logger.error(f"Zoho contact creation failed (code={zoho_code}): {zoho_message} | payload={contact_payload}")
        raise HTTPException(
            400,
            f"Zoho contact creation failed: {zoho_message} (code={zoho_code})",
        )

    # --------------------------------------------------
    # INVOICE
    # --------------------------------------------------
    payload = {
        "customer_id": contact_id,
        # reference_number carries the order_id on both invoices and estimates.
        # For quotations it is the only link back to the order — see
        # find_estimate_for_order(), which looks a quote up by this field so no
        # new column is needed on `orders`.
        "reference_number": order_id,
        "place_of_supply": addr["state_code"],
        "line_items": line_items,
        "salesperson_id": DEFAULT_SALESPERSON_ID,
    }

    return payload


# --------------------------------------------------
# CREATE INVOICE
# --------------------------------------------------
def _post_invoice(payload: dict) -> dict:
    """POST an invoice. A rejected Dispatched Through value (an option that is
    not in the Zoho dropdown yet) must not cost the invoice, so one retry
    goes out without the custom field."""
    res = requests.post(f"{ZOHO_API_BASE}/invoices", headers=zoho_headers(), json=payload).json()
    if "invoice" not in res and payload.get("custom_fields"):
        logger.warning("Zoho rejected invoice with custom_fields %s: %s — retrying without",
                       payload["custom_fields"], res.get("message"))
        payload = {k: v for k, v in payload.items() if k != "custom_fields"}
        res = requests.post(f"{ZOHO_API_BASE}/invoices", headers=zoho_headers(), json=payload).json()
    return res


def _dispatch_custom_fields(order_row: Order) -> list:
    via = dispatched_via(getattr(order_row, "awb_number", None), getattr(order_row, "courier_partner", None))
    return [{"customfield_id": ZOHO_DISPATCH_FIELD_ID, "value": via}] if via else []


@router.get("/invoice/{order_id}/preview")
def invoice_preview(order_id: str, db: Session = Depends(get_db), _=Depends(require_user)):
    """What the invoice dialog shows before anything reaches Zoho: each line's
    GST-exclusive rate, computed exactly as create_invoice will. DB only."""
    order_row = _load_order(order_id, db)
    items = [dict(r._mapping) for r in db.execute(
        text("""
            SELECT oi.product_id, oi.quantity, oi.unit_price, p.name AS product_name
            FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.order_id = :oid
        """),
        {"oid": order_id},
    )]
    dpu = _delivery_per_unit(order_row, items)
    return {
        "order_id": order_id,
        "dispatched_via": dispatched_via(order_row.awb_number, getattr(order_row, "courier_partner", None)),
        "default_salesperson_id": DEFAULT_SALESPERSON_ID,
        "lines": [
            {
                "product_id": i["product_id"],
                "product_name": i["product_name"],
                "quantity": int(i["quantity"]),
                "unit_price": float(i["unit_price"]),
                "rate_ex_gst": _line_rate_ex_gst(i["unit_price"], dpu, None),
            }
            for i in items
        ],
    }


@router.post("/invoice/{order_id}")
def create_invoice(
    order_id: str,
    body: Optional[InvoiceRequest] = None,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    body = body or InvoiceRequest()
    if body.item_prices and not _admin_or_super(user):
        raise HTTPException(403, "Only an admin can change invoice prices")
    order_row = _load_order(order_id, db)

    if order_row.invoice_id:
        # Announce here too. Two staffers pressing Invoice on the same order is
        # routine, and the second press is the only signal the OTHER browsers get
        # — without it they sit on an empty Invoice column until a reload.
        notify_order_change(order_id, "updated")
        return {
            "message": "Invoice already created",
            "invoice_id": order_row.invoice_id,
            "invoice_number": order_row.invoice_number,
        }

    invoice_payload = _build_document_payload(
        order_id, order_row, db, item_prices=body.item_prices,
    )
    invoice_payload["salesperson_id"] = body.salesperson_id or DEFAULT_SALESPERSON_ID
    invoice_payload["custom_fields"] = _dispatch_custom_fields(order_row)

    res = _post_invoice(invoice_payload)

    if "invoice" not in res:
        # Log it — the HTTPException body reaches the browser but nothing else,
        # so a failed invoice used to leave no trace at all in journalctl.
        logger.error(
            "Zoho invoice creation failed for order %s (code=%s): %s | payload=%s",
            order_id, res.get("code"), res.get("message"), invoice_payload,
        )
        raise HTTPException(400, res)

    inv = res["invoice"]

    db.execute(
        text("""
            UPDATE orders
            SET invoice_number = :inv_no,
                invoice_id = :inv_id
            WHERE order_id = :oid
        """),
        {
            "inv_no": inv["invoice_number"],
            "inv_id": inv["invoice_id"],
            "oid": order_id,
        },
    )
    db.commit()
    # Writing invoice_number is an order change like any other — without this the
    # table's live socket never hears about it and the Invoice column stays empty
    # until a reload.
    notify_order_change(order_id, "updated")

    # If this order was quoted first, close the quotation off in Zoho so it does
    # not sit in the open-estimates list forever. Best effort only — the invoice
    # is already created and committed, and a stale estimate status must never
    # turn a successful invoice into an error.
    try:
        est = find_estimate_for_order(order_id)
        if est and est.get("status") not in ("accepted", "invoiced", "declined"):
            requests.post(
                f"{ZOHO_API_BASE}/estimates/{est['estimate_id']}/status/accepted",
                headers=zoho_headers(),
            )
    except Exception as exc:
        logger.warning("Could not close estimate for order %s: %s", order_id, exc)

    # Lifted out of res["invoice"] so the caller can patch its row immediately
    # rather than waiting for the change event to come back round.
    return {**res, "invoice_number": inv["invoice_number"]}


# --------------------------------------------------
# BULK-BATCH INDIVIDUAL BILLING
#
# A bulk-order batch (routes/bulk_orders.py) is a stack of offline_customer
# rows, one per consignee mobile — none of them carry an email. The per-order
# flow above would search Zoho by phone and, failing that, create a brand new
# throwaway contact per consignee. That is wrong for a wholesale batch: there
# is one paying customer (the party typed at upload), and every order should
# bill *that* Zoho contact while shipping to its own address from the sheet.
#
# So the contact is matched once, up front, by an email the operator supplies
# (find_customer_by_email), and every subsequent invoice call takes that
# contact_id directly rather than resolving it again. Invoices are still
# created one order at a time from the browser — same reasoning as the courier
# push above: looping 50+ Zoho calls inside a single request risks the gateway
# timeout, and a one-at-a-time loop shows live progress and resumes cleanly.
# --------------------------------------------------
def _find_zoho_contact_by_email(email: str) -> Optional[dict]:
    r = requests.get(
        f"{ZOHO_API_BASE}/contacts",
        headers=zoho_headers(),
        params={"email": email, "contact_type": "customer"},
    ).json()
    if r.get("code") != 0:
        raise HTTPException(400, r)
    contacts = r.get("contacts") or []
    return contacts[0] if contacts else None


@router.get("/contacts/by-email")
def find_customer_by_email(email: str, _=Depends(require_user)):
    """The one Zoho customer a bulk batch bills to. Matched once here, then the
    returned contact_id is passed to every /bulk-batch/.../invoice/{order_id}
    call for that batch — see the note above."""
    email = (email or "").strip()
    if not email:
        raise HTTPException(400, "Email is required")

    contact = _find_zoho_contact_by_email(email)
    if not contact:
        raise HTTPException(
            404,
            f"No Zoho customer contact found for {email}. Create that contact "
            "in Zoho Books first, then retry.",
        )

    # The id of the customer's default billing address, resolved once here and
    # then sent on every invoice in the batch. Zoho leaves an invoice's bill-to
    # EMPTY when given neither a billing_address nor a billing_address_id — it
    # does not fall back to the contact — but it also rejects the address
    # inlined ("billing_address has less than 100 characters", thrown against
    # this customer's own 64-character address). Referencing it by id sends no
    # string for Zoho to validate. The contact search omits addresses, so this
    # is a second call, made once per batch rather than once per order.
    billing_address_id = None
    try:
        detail = requests.get(
            f"{ZOHO_API_BASE}/contacts/{contact['contact_id']}", headers=zoho_headers(),
        ).json()
        billing_address_id = (
            (detail.get("contact") or {}).get("billing_address") or {}
        ).get("address_id")
    except Exception as exc:
        logger.warning("Could not read billing address for %s: %s", email, exc)

    return {
        "contact_id": contact["contact_id"],
        "contact_name": contact.get("contact_name"),
        "billing_address_id": billing_address_id,
    }


class BulkBatchInvoiceRequest(BaseModel):
    contact_id: str
    # product_id -> GST-exclusive rate to bill in Zoho (matches a purchase
    # order), set once for the whole batch in the summary. orders.total_amount
    # (the packing slip) is never touched; a product missing from this map
    # bills the order's own unit_price, same maths as the single-order Invoice
    # button above.
    item_prices: Dict[int, float] = {}
    # What lands in the invoice's reference_number. Defaults to the batch's
    # bulk_po; the operator can type the fuller "074/07-08-2026" form. The path
    # param stays the real bulk_po — it is what the batch lookup matches on.
    reference: Optional[str] = None
    # Chosen from /zoho/salespersons. Falls back to the same default the
    # single-order flow uses when the operator picks nothing.
    salesperson_id: Optional[str] = None
    # The customer's default billing address, by id (see /contacts/by-email).
    # Sent by reference because Zoho rejects the address inlined.
    billing_address_id: Optional[str] = None


@router.post("/bulk-batch/{po_number}/invoice/{order_id}")
def create_bulk_batch_invoice(
    po_number: str,
    order_id: str,
    body: BulkBatchInvoiceRequest,
    db: Session = Depends(get_db),
    _=Depends(require_user),
):
    """One Zoho invoice for one order in a bulk batch, billed to body.contact_id
    (matched once for the whole batch by /contacts/by-email) and shipped to this
    order's own address — not the contact's address on file in Zoho."""
    from routes.bulk_orders import _batch_order_ids  # local import: avoids a
    # module-load-order dependency between the two route modules

    if order_id not in _batch_order_ids(db, po_number):
        raise HTTPException(404, f"Order {order_id} is not in batch {po_number}")

    order_row = _load_order(order_id, db)
    if order_row.invoice_id:
        return {
            "order_id": order_id,
            "message": "Invoice already created",
            "invoice_id": order_row.invoice_id,
            "invoice_number": order_row.invoice_number,
        }

    addr, line_items = _order_address_and_items(
        order_id, order_row, db, item_prices=body.item_prices,
    )
    cust = _order_customer_row(order_row, db)
    addr_line1, addr_line2 = split_address(addr["address_line"])
    # The address owns this dispatch's consignee; the customer row is only a
    # fallback for older rows that predate a name/mobile being stored on it.
    ship_name = addr.get("consignee_name") or cust.get("name") or ""
    ship_mobile = addr.get("consignee_mobile") or cust.get("mobile") or ""
    mobile_10 = normalize_mobile(ship_mobile) if ship_mobile else ""

    invoice_payload = {
        "customer_id": body.contact_id,
        # po_number, not order_id — every invoice in a batch must carry the
        # same reference so they group under one PO in Zoho. The single-order
        # flow above keeps order_id; that's a different reference scheme this
        # must not touch.
        "reference_number": (body.reference or "").strip() or po_number,
        # The consignee's state, not the customer's — this is what makes Zoho
        # charge IGST outside the org's own state instead of falling back to
        # the customer's registered (Maharashtra) place of contact.
        "place_of_supply": addr["state_code"],
        "line_items": line_items,
        "salesperson_id": body.salesperson_id or DEFAULT_SALESPERSON_ID,
        # Billed to the matched contact, shipped to this order's own address
        # and consignee. The matched contact's own shipping address in Zoho is
        # the billing party's, not this consignee's, and is left alone.
        "shipping_address": {
            "attention": ship_name,
            "address": addr_line1,
            "street2": addr_line2,
            "city": addr["city"],
            "state": addr["state_name"],
            "zip": addr["pincode"],
            "country": "India",
            "phone": mobile_10,
        },
    }
    # Bill-to by reference, never inlined. Zoho rejects the address as a value
    # ("billing_address has less than 100 characters", against the customer's
    # own 64-character address — it failed all 17 attempted orders of PO 075),
    # and omitting it entirely leaves the bill-to blank rather than falling back
    # to the contact. The id sends nothing for Zoho to validate.
    if body.billing_address_id:
        invoice_payload["billing_address_id"] = body.billing_address_id
    invoice_payload["custom_fields"] = _dispatch_custom_fields(order_row)

    res = _post_invoice(invoice_payload)

    if "invoice" not in res:
        logger.error(
            "Zoho bulk-batch invoice failed for order %s (code=%s): %s | payload=%s",
            order_id, res.get("code"), res.get("message"), invoice_payload,
        )
        raise HTTPException(400, res)

    inv = res["invoice"]
    db.execute(
        text("""
            UPDATE orders
            SET invoice_number = :inv_no,
                invoice_id = :inv_id
            WHERE order_id = :oid
        """),
        {"inv_no": inv["invoice_number"], "inv_id": inv["invoice_id"], "oid": order_id},
    )
    db.commit()
    notify_order_change(order_id, "updated")

    return {
        "order_id": order_id,
        "invoice_id": inv["invoice_id"],
        "invoice_number": inv["invoice_number"],
        "total": inv.get("total"),
    }


# --------------------------------------------------
# PRINT INVOICE
# --------------------------------------------------
@router.get("/orders/{order_id:path}/invoice/print")
def print_invoice(order_id: str, db: Session = Depends(get_db)):
    logger.debug(f"Incoming request for order_id: {order_id}")

    order = (
        db.query(Order)
        .filter(Order.order_id == order_id)
        .first()
    )

    logger.debug(f"DB Query Result: {order}")

    if not order:
        logger.error("Order not found in DB")
        raise HTTPException(404, "Order not found")

    if not order.invoice_id:
        logger.error("Invoice ID missing in order")
        raise HTTPException(404, "Invoice not found")

    logger.debug(f"Found invoice_id: {order.invoice_id}")

    token = ensure_access_token()
    logger.debug(f"Access token fetched: {token[:10]}...")

    url = f"{ZOHO_API_BASE}/invoices/{order.invoice_id}?accept=pdf"
    logger.debug(f"Calling Zoho API: {url}")

    res = requests.get(
        url,
        headers={
            "Authorization": f"Zoho-oauthtoken {token}",
            "X-com-zoho-books-organizationid": ZOHO_ORG_ID,
        },
    )

    logger.debug(f"Zoho response status: {res.status_code}")
    logger.debug(f"Zoho response headers: {res.headers}")

    if res.status_code != 200:
        logger.error(f"Failed to fetch invoice. Response: {res.text}")
        raise HTTPException(400, "Failed to fetch invoice PDF")

    logger.debug(f"PDF size: {len(res.content)} bytes")

    return StreamingResponse(
        BytesIO(res.content),
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f"inline; filename=invoice_{order.invoice_id}.pdf"
        },
    )


# --------------------------------------------------
# QUOTATIONS (Zoho estimates)
#
# Deliberately no new column on `orders`. A quotation is found by asking Zoho
# for the estimate whose reference_number is the order_id — the same field
# invoices already carry, and one Zoho honours as an exact filter. So the flow
# is: raise an order (channel 'offline' is fine), quote it, edit it as the deal
# moves, then press the existing Invoice button when it is won — which writes
# into the invoice_id / invoice_number columns exactly as it does today.
# --------------------------------------------------
QUOTE_STATUSES = {"sent", "accepted", "declined"}

# Zoho refuses edits to an estimate once it has been accepted or turned into an
# invoice, so we reject those locally with a message staff can act on rather
# than passing Zoho's raw error to the browser.
QUOTE_LOCKED_STATUSES = {"accepted", "invoiced"}


class QuoteRequest(BaseModel):
    expiry_date: Optional[str] = None   # YYYY-MM-DD
    notes: Optional[str] = None


def find_estimate_for_order(order_id: str) -> Optional[dict]:
    """The estimate whose reference_number is this order_id, or None."""
    r = requests.get(
        f"{ZOHO_API_BASE}/estimates",
        headers=zoho_headers(),
        params={"reference_number": order_id},
    ).json()

    if r.get("code") != 0:
        raise HTTPException(400, r)

    estimates = r.get("estimates") or []
    return estimates[0] if estimates else None


def _quote_summary(e: dict) -> dict:
    return {
        "estimate_id": e.get("estimate_id"),
        "estimate_number": e.get("estimate_number"),
        "reference_number": e.get("reference_number"),
        "status": e.get("status"),
        "customer_name": e.get("customer_name"),
        "total": e.get("total"),
        "date": e.get("date"),
        "expiry_date": e.get("expiry_date"),
    }


def _quote_extras(body: Optional[QuoteRequest]) -> dict:
    if not body:
        return {}
    extras = {}
    if body.expiry_date:
        extras["expiry_date"] = body.expiry_date
    if body.notes:
        extras["notes"] = body.notes
    return extras


@router.get("/quote/{order_id}")
def get_quote(
    order_id: str,
    db: Session = Depends(get_db),
    _=Depends(require_user),
):
    """Whether this order has a quotation, and its current state."""
    _load_order(order_id, db)

    est = find_estimate_for_order(order_id)
    if not est:
        return {"exists": False}

    summary = _quote_summary(est)
    summary["exists"] = True
    summary["editable"] = est.get("status") not in QUOTE_LOCKED_STATUSES
    return summary


@router.post("/quote/{order_id}")
def create_quote(
    order_id: str,
    body: Optional[QuoteRequest] = None,
    db: Session = Depends(get_db),
    _=Depends(require_user),
):
    order_row = _load_order(order_id, db)

    existing = find_estimate_for_order(order_id)
    if existing:
        summary = _quote_summary(existing)
        summary["message"] = "Quotation already created"
        return summary

    payload = _build_document_payload(order_id, order_row, db)
    payload.update(_quote_extras(body))

    res = requests.post(
        f"{ZOHO_API_BASE}/estimates",
        headers=zoho_headers(),
        json=payload,
    ).json()

    if "estimate" not in res:
        logger.error(
            "Zoho quotation creation failed for order %s (code=%s): %s | payload=%s",
            order_id, res.get("code"), res.get("message"), payload,
        )
        raise HTTPException(400, res)

    return _quote_summary(res["estimate"])


@router.put("/quote/{order_id}")
def update_quote(
    order_id: str,
    body: Optional[QuoteRequest] = None,
    db: Session = Depends(get_db),
    _=Depends(require_user),
):
    """Re-sync the quotation from the order — edit the order, then press this."""
    order_row = _load_order(order_id, db)

    existing = find_estimate_for_order(order_id)
    if not existing:
        raise HTTPException(404, "No quotation exists for this order")

    if existing.get("status") in QUOTE_LOCKED_STATUSES:
        raise HTTPException(
            409,
            f"Quotation {existing.get('estimate_number')} is "
            f"{existing.get('status')} and can no longer be edited in Zoho.",
        )

    payload = _build_document_payload(order_id, order_row, db)
    payload.update(_quote_extras(body))

    res = requests.put(
        f"{ZOHO_API_BASE}/estimates/{existing['estimate_id']}",
        headers=zoho_headers(),
        json=payload,
    ).json()

    if "estimate" not in res:
        logger.error(
            "Zoho quotation update failed for order %s (code=%s): %s | payload=%s",
            order_id, res.get("code"), res.get("message"), payload,
        )
        raise HTTPException(400, res)

    return _quote_summary(res["estimate"])


@router.post("/quote/{order_id}/status/{new_status}")
def set_quote_status(
    order_id: str,
    new_status: str,
    db: Session = Depends(get_db),
    _=Depends(require_user),
):
    if new_status not in QUOTE_STATUSES:
        raise HTTPException(
            400,
            f"Status must be one of {', '.join(sorted(QUOTE_STATUSES))}",
        )

    _load_order(order_id, db)

    existing = find_estimate_for_order(order_id)
    if not existing:
        raise HTTPException(404, "No quotation exists for this order")

    res = requests.post(
        f"{ZOHO_API_BASE}/estimates/{existing['estimate_id']}/status/{new_status}",
        headers=zoho_headers(),
    ).json()

    if res.get("code") != 0:
        logger.error(
            "Zoho quotation status change failed for order %s -> %s: %s",
            order_id, new_status, res,
        )
        raise HTTPException(400, res)

    return {"order_id": order_id, "status": new_status, "message": res.get("message")}


@router.get("/orders/{order_id:path}/quote/print")
def print_quote(order_id: str, db: Session = Depends(get_db)):
    # Ungated like print_invoice — it is opened as a plain <a href> from the
    # orders table, which carries no Clerk bearer token.
    _load_order(order_id, db)

    est = find_estimate_for_order(order_id)
    if not est:
        raise HTTPException(404, "No quotation exists for this order")

    res = requests.get(
        f"{ZOHO_API_BASE}/estimates/{est['estimate_id']}",
        headers={
            "Authorization": f"Zoho-oauthtoken {ensure_access_token()}",
            "X-com-zoho-books-organizationid": ZOHO_ORG_ID,
        },
        params={"accept": "pdf"},
    )

    if res.status_code != 200:
        logger.error("Failed to fetch quotation PDF for %s: %s", order_id, res.text)
        raise HTTPException(400, "Failed to fetch quotation PDF")

    return StreamingResponse(
        BytesIO(res.content),
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f"inline; filename=quotation_{est['estimate_number']}.pdf"
        },
    )


# --------------------------------------------------
# PAYMENT RECONCILIATION
#
# Two steps on purpose. /scan reads the feeds and proposes matches without
# touching anything; /apply writes only the rows the operator ticked. A wrong
# match has to be unpicked by hand inside Zoho, so there is no single button
# that scans and applies in one go.
# --------------------------------------------------
class ReconcileSelection(BaseModel):
    transaction_id: str
    invoice_id: str
    amount: float
    date: Optional[str] = None
    reference_number: Optional[str] = None
    account_id: Optional[str] = None


class ReconcileApplyRequest(BaseModel):
    selections: list[ReconcileSelection]
    # Opt-in: every invoice we create starts as a draft, and Zoho refuses to
    # apply a payment to a draft. Ticking this marks them sent first.
    mark_sent: bool = False


# --------------------------------------------------
# INVOICE LINE EDITING
#
# Reconciliation turns up invoices that are simply wrong — the wrong item, or an
# amount that does not match what the customer actually paid. Rather than send
# staff into Zoho and back, the recon row opens these.
#
# Zoho stores `rate` NET of GST with the tax as a separate per-line percentage
# (is_inclusive_tax is False on our invoices). Staff think in the gross figure,
# because that is what landed in the bank, so the API speaks gross and converts
# using each line's OWN tax_percentage rather than a hardcoded 1.18 — lines can
# be IGST18 or GST18 or, for that matter, untaxed.
# --------------------------------------------------
INVOICE_UNEDITABLE_STATUSES = {"paid", "void"}


class InvoiceLineInput(BaseModel):
    # Present for an existing line; omitted when adding one.
    line_item_id: Optional[str] = None
    item_id: str
    # The item's name. Zoho KEEPS the line's existing name when a request does
    # not carry one, so swapping item_id on an existing line changed the item
    # underneath while the invoice still printed the old product — verified
    # against live Zoho: it answers code 0 "Invoice information has been
    # updated" either way, which is why this failed silently.
    name: Optional[str] = None
    quantity: float
    # Gross, GST inclusive — what the customer is being asked to pay.
    amount: float
    description: Optional[str] = None


class InvoiceLinesRequest(BaseModel):
    line_items: list[InvoiceLineInput]


def _gross(rate: float, quantity: float, tax_percentage: float) -> float:
    return round(rate * quantity * (1 + (tax_percentage or 0) / 100), 2)


def _rate_from_gross(amount: float, quantity: float, tax_percentage: float) -> float:
    if not quantity:
        raise HTTPException(400, "Quantity must be greater than zero")
    return round(amount / quantity / (1 + (tax_percentage or 0) / 100), 2)


@router.get("/items")
def list_zoho_items(
    search: str = "",
    page: int = 1,
    _=Depends(require_user),
):
    """Active Zoho items for the line-item picker. Search is server-side —
    the catalogue is longer than one page."""
    # 200 is Zoho's maximum and the whole active catalogue is 165 items, so this
    # returns everything in one 0.24s call. At the previous 50 the picker showed
    # only the first page and looked like it was missing items.
    params = {"filter_by": "Status.Active", "per_page": 200, "page": page}
    if search.strip():
        params["search_text"] = search.strip()

    r = requests.get(
        f"{ZOHO_API_BASE}/items",
        headers=zoho_headers(),
        params=params,
    ).json()

    if r.get("code") != 0:
        raise HTTPException(400, r)

    return {
        "items": [
            {
                "item_id": i.get("item_id"),
                "name": i.get("name"),
                "sku": i.get("sku"),
                "rate": i.get("rate"),
                "unit": i.get("unit"),
            }
            for i in r.get("items", [])
        ],
        "has_more": (r.get("page_context") or {}).get("has_more_page", False),
        "page": page,
    }


def _invoice_lines_payload(invoice_id: str) -> dict:
    r = requests.get(
        f"{ZOHO_API_BASE}/invoices/{invoice_id}",
        headers=zoho_headers(),
    ).json()

    if r.get("code") != 0 or "invoice" not in r:
        raise HTTPException(400, r)

    inv = r["invoice"]
    status = inv.get("status")

    return {
        "invoice_id": inv.get("invoice_id"),
        "invoice_number": inv.get("invoice_number"),
        "reference_number": inv.get("reference_number"),
        "customer_name": inv.get("customer_name"),
        "status": status,
        "total": inv.get("total"),
        "balance": inv.get("balance"),
        "sub_total": inv.get("sub_total"),
        # Zoho blocks edits to a paid or void invoice outright. A partially paid
        # one is editable, but not below what has already been settled — so the
        # UI warns rather than pretending it is a clean slate.
        "editable": status not in INVOICE_UNEDITABLE_STATUSES,
        "uneditable_reason": (
            f"This invoice is {status} — Zoho will not allow line changes."
            if status in INVOICE_UNEDITABLE_STATUSES else None
        ),
        "partially_paid": (
            float(inv.get("total") or 0) != float(inv.get("balance") or 0)
            and float(inv.get("balance") or 0) > 0
        ),
        "line_items": [
            {
                "line_item_id": li.get("line_item_id"),
                "item_id": li.get("item_id"),
                "name": li.get("name"),
                "description": li.get("description"),
                "quantity": li.get("quantity"),
                "rate": li.get("rate"),
                "tax_percentage": li.get("tax_percentage"),
                "tax_name": li.get("tax_name"),
                "amount": _gross(
                    float(li.get("rate") or 0),
                    float(li.get("quantity") or 0),
                    float(li.get("tax_percentage") or 0),
                ),
            }
            for li in inv.get("line_items", [])
        ],
    }


@router.get("/invoice-lines/{invoice_id}")
def get_invoice_lines(invoice_id: str, _=Depends(require_user)):
    return _invoice_lines_payload(invoice_id)


@router.put("/invoice-lines/{invoice_id}")
def update_invoice_lines(
    invoice_id: str,
    body: InvoiceLinesRequest,
    _=Depends(require_user),
):
    if not body.line_items:
        raise HTTPException(400, "An invoice needs at least one line item")

    current = requests.get(
        f"{ZOHO_API_BASE}/invoices/{invoice_id}",
        headers=zoho_headers(),
    ).json()

    if current.get("code") != 0 or "invoice" not in current:
        raise HTTPException(400, current)

    inv = current["invoice"]
    if inv.get("status") in INVOICE_UNEDITABLE_STATUSES:
        raise HTTPException(
            409,
            f"Invoice {inv.get('invoice_number')} is {inv.get('status')} — "
            "Zoho will not allow its lines to be changed.",
        )

    # Tax lives on the line, not on the item, and it depends on place of supply
    # (IGST18 inter-state, GST18 within). Reuse the rate already on the line, and
    # for a brand new line inherit from an existing one rather than guessing.
    existing_tax = {
        li.get("line_item_id"): li.get("tax_percentage")
        for li in inv.get("line_items", [])
    }
    fallback_tax = next(
        (li.get("tax_percentage") for li in inv.get("line_items", [])), 0
    )

    payload_lines = []
    for line in body.line_items:
        tax_pct = float(
            existing_tax.get(line.line_item_id, fallback_tax) or 0
        )
        entry = {
            "item_id": line.item_id,
            "quantity": line.quantity,
            "rate": _rate_from_gross(line.amount, line.quantity, tax_pct),
        }
        if line.name:
            entry["name"] = line.name
        if line.line_item_id:
            entry["line_item_id"] = line.line_item_id
        if line.description is not None:
            entry["description"] = line.description
        payload_lines.append(entry)

    res = requests.put(
        f"{ZOHO_API_BASE}/invoices/{invoice_id}",
        headers=zoho_headers(),
        json={"line_items": payload_lines},
    ).json()

    if "invoice" not in res:
        logger.error(
            "Zoho invoice line update failed for %s (code=%s): %s | lines=%s",
            invoice_id, res.get("code"), res.get("message"), payload_lines,
        )
        raise HTTPException(400, res)

    updated = res["invoice"]
    logger.info(
        "Invoice %s lines updated: total now %s",
        updated.get("invoice_number"), updated.get("total"),
    )

    # Zoho answers code 0 even when it quietly kept part of the old line — that
    # is how a changed item shipped for a week showing the previous product. So
    # trust the read-back, not the reply: if what came back is not what was
    # asked for, put the original lines back rather than returning a success
    # that leaves the invoice half-edited.
    drift = _line_drift(payload_lines, updated.get("line_items") or [])
    if drift:
        restored = _restore_lines(invoice_id, inv.get("line_items") or [])
        logger.error(
            "Invoice %s did not apply as requested (%s); rollback %s",
            invoice_id, "; ".join(drift), "ok" if restored else "FAILED",
        )
        raise HTTPException(409, {
            "message": (
                "Zoho did not apply the change. The invoice was put back as it "
                "was — nothing was half-changed."
                if restored else
                "Zoho did not apply the change AND could not be rolled back. "
                f"Check invoice {updated.get('invoice_number')} in Zoho by hand."
            ),
            "differences": drift,
            "rolled_back": restored,
        })

    return _invoice_lines_payload(invoice_id)


def _line_drift(requested: list[dict], applied: list[dict]) -> list[str]:
    """Human-readable list of ways the invoice differs from what was asked."""
    if len(requested) != len(applied):
        return [f"sent {len(requested)} line(s), Zoho kept {len(applied)}"]

    diffs = []
    for want, got in zip(requested, applied):
        for field in ("item_id", "name"):
            if field in want and str(want[field]) != str(got.get(field) or ""):
                diffs.append(
                    f"{field}: asked {want[field]!r}, Zoho has {got.get(field)!r}"
                )
        if abs(float(want["quantity"]) - float(got.get("quantity") or 0)) > 0.001:
            diffs.append(f"quantity: asked {want['quantity']}, Zoho has {got.get('quantity')}")
        # Rate is money — compare at paise, the precision Zoho stores.
        if abs(float(want["rate"]) - float(got.get("rate") or 0)) > 0.01:
            diffs.append(f"rate: asked {want['rate']}, Zoho has {got.get('rate')}")
    return diffs


def _restore_lines(invoice_id: str, original: list[dict]) -> bool:
    """Put an invoice's lines back exactly as they were. True if Zoho took it."""
    if not original:
        return False
    try:
        res = requests.put(
            f"{ZOHO_API_BASE}/invoices/{invoice_id}",
            headers=zoho_headers(),
            json={"line_items": [
                {
                    "line_item_id": li.get("line_item_id"),
                    "item_id": li.get("item_id"),
                    "name": li.get("name"),
                    "description": li.get("description") or "",
                    "quantity": li.get("quantity"),
                    "rate": li.get("rate"),
                }
                for li in original
            ]},
        ).json()
        return "invoice" in res
    except Exception:
        logger.exception("Rollback of invoice %s lines failed", invoice_id)
        return False


def _require_super_admin(user: dict):
    if not (
        user.get("fol_is_super_admin")
        or "payment-recon" in (user.get("fol_features") or [])
    ):
        raise HTTPException(403, "Super admin access required")


@router.post("/reconcile/scan")
def reconcile_scan(
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    _require_super_admin(user)

    with requests.Session() as session:
        return zoho_reconciliation.scan(db, session, zoho_headers())


@router.post("/reconcile/apply")
def reconcile_apply(
    body: ReconcileApplyRequest,
    user=Depends(require_user),
):
    _require_super_admin(user)

    if not body.selections:
        raise HTTPException(400, "No matches selected")

    logger.info(
        "Reconciliation apply by %s: %d selection(s), mark_sent=%s",
        user.get("sub") or user.get("email"), len(body.selections), body.mark_sent,
    )

    with requests.Session() as session:
        return zoho_reconciliation.apply_matches(
            session,
            zoho_headers(),
            [s.model_dump() for s in body.selections],
            mark_sent=body.mark_sent,
        )


# --------------------------------------------------
# RAZORPAY SETTLEMENTS
#
# Same two-step shape as the bank reconciliation above, but the source is
# Razorpay's own recon report rather than a Zoho feed, and applying posts a
# customer payment into the Razorpay gateway account instead of matching an
# uncategorized line. See services/razorpay_settlements.py for why.
# --------------------------------------------------
def _razorpay_auth() -> tuple:
    key = os.getenv("RAZORPAY_API_KEY")
    secret = os.getenv("RAZORPAY_API_SECRET")
    if not key or not secret:
        raise HTTPException(500, "Razorpay API credentials are not configured")
    return (key, secret)


class RazorpaySelection(BaseModel):
    payment_id: str
    invoice_id: str
    credited: float
    settled_on: Optional[str] = None
    settlement_utr: Optional[str] = None
    # ICICI only: what the gateway kept, booked as Zoho bank charges.
    bank_charges: float = 0


class RazorpayApplyRequest(BaseModel):
    selections: list[RazorpaySelection]
    mark_sent: bool = False


@router.get("/draft-invoices")
def draft_invoices(
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """
    Invoices still sitting as drafts.

    Zoho will not apply a payment to a draft, so these are exactly the invoices
    that block reconciliation — worth seeing as a worklist rather than
    discovering one at a time as blocked rows in a scan.

    The list endpoint omits line items, so the full invoice is fetched for each;
    there are ~10 of these, and concurrently that is one round trip's worth.
    """
    _require_super_admin(user)

    listing = requests.get(
        f"{ZOHO_API_BASE}/invoices",
        headers=zoho_headers(),
        params={"filter_by": "Status.Draft", "per_page": 200},
    ).json()

    if listing.get("code") != 0:
        raise HTTPException(400, listing)

    drafts = listing.get("invoices") or []
    if not drafts:
        return {"drafts": [], "count": 0}

    cache: dict = {}
    with requests.Session() as session:
        zoho_reconciliation.prefetch_invoices(
            session, zoho_headers(), [d["invoice_id"] for d in drafts], cache
        )

    # Mobile is ours, not Zoho's — the invoice's reference_number is the order id.
    refs = [d.get("reference_number") for d in drafts if d.get("reference_number")]
    mobiles: dict = {}
    if refs:
        rows = db.execute(
            text("""
                SELECT o.order_id,
                       COALESCE(c.mobile, oc.mobile) AS mobile
                FROM orders o
                LEFT JOIN customer c          ON c.customer_id = o.customer_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                WHERE o.order_id IN :refs
            """).bindparams(bindparam("refs", expanding=True)),
            {"refs": refs},
        ).fetchall()
        mobiles = {r.order_id: r.mobile for r in rows}

    out = []
    for d in drafts:
        full = cache.get(d["invoice_id"]) or {}
        out.append({
            "invoice_id": d.get("invoice_id"),
            "invoice_number": d.get("invoice_number"),
            "order_id": d.get("reference_number"),
            "customer_name": d.get("customer_name"),
            "mobile": mobiles.get(d.get("reference_number")),
            "total": d.get("total"),
            "date": d.get("date"),
            "items": [
                {"name": li.get("name"), "quantity": li.get("quantity")}
                for li in (full.get("line_items") or [])
            ],
        })

    out.sort(key=lambda d: d["date"] or "", reverse=True)
    return {"drafts": out, "count": len(out)}


@router.post("/razorpay/scan")
def razorpay_scan(
    months: int = 2,
    from_date: Optional[str] = None,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    _require_super_admin(user)

    with requests.Session() as session:
        return razorpay_settlements.scan(
            db, session, _razorpay_auth(), zoho_headers(),
            months=max(1, min(months, 6)),
            from_date=(from_date or None),
        )


@router.post("/razorpay/apply")
def razorpay_apply(
    body: RazorpayApplyRequest,
    user=Depends(require_user),
):
    _require_super_admin(user)

    if not body.selections:
        raise HTTPException(400, "No settlements selected")

    logger.info(
        "Razorpay settlement apply by %s: %d selection(s), mark_sent=%s",
        user.get("sub") or user.get("email"), len(body.selections), body.mark_sent,
    )

    with requests.Session() as session:
        return razorpay_settlements.apply_payments(
            session,
            zoho_headers(),
            [s.model_dump() for s in body.selections],
            mark_sent=body.mark_sent,
        )


# --------------------------------------------------
# ICICI SETTLEMENTS — same scan/apply shape as Razorpay above, posting into the
# Zoho "ICICI mTm Store" account. See services/icici_settlements.py.
# --------------------------------------------------
def _icici_creds() -> dict:
    creds = icici_settlements.credentials()
    if not creds:
        raise HTTPException(500, "ICICI gateway credentials are not configured")
    return creds


@router.post("/icici/scan")
def icici_scan(
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    _require_super_admin(user)

    with requests.Session() as session:
        return icici_settlements.scan(
            db, session, _icici_creds(), zoho_headers(),
            from_date=(from_date or None), to_date=(to_date or None),
        )


@router.post("/icici/apply")
def icici_apply(
    body: RazorpayApplyRequest,
    user=Depends(require_user),
):
    _require_super_admin(user)

    if not body.selections:
        raise HTTPException(400, "No settlements selected")

    logger.info(
        "ICICI settlement apply by %s: %d selection(s), mark_sent=%s",
        user.get("sub") or user.get("email"), len(body.selections), body.mark_sent,
    )

    with requests.Session() as session:
        return razorpay_settlements.apply_payments(
            session,
            zoho_headers(),
            [s.model_dump() for s in body.selections],
            mark_sent=body.mark_sent,
            account_id=icici_settlements.ICICI_ZOHO_ACCOUNT_ID,
            label="ICICI PG",
        )
