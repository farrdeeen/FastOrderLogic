import logging
import os
import re
from typing import Optional

import httpx
from sqlalchemy import text

from services.courier_tracking import resolve as resolve_courier, tracking_for

logger = logging.getLogger(__name__)

DELHIVERY_TOKEN = os.getenv("DELHIVERY_TOKEN", "")
DELHIVERY_ENV = os.getenv("DELHIVERY_ENV", "staging").lower()
DELHIVERY_BASE_URL = (
    "https://track.delhivery.com"
    if DELHIVERY_ENV == "production"
    else "https://staging-express.delhivery.com"
)


def _phone_tail(phone: str) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("91") and len(digits) > 10:
        digits = digits[-10:]
    elif len(digits) > 10:
        digits = digits[-10:]
    return digits


def _mapping(row) -> Optional[dict]:
    return dict(row._mapping) if row else None


def _order_select_sql(where_clause: str) -> str:
    return f"""
        SELECT
            o.order_id,
            o.payment_status,
            o.delivery_status,
            o.order_status,
            o.awb_number,
            o.courier_partner,
            o.total_amount,
            o.created_at,
            COALESCE(c.name, oc.name) AS customer_name,
            COALESCE(c.mobile, oc.mobile) AS mobile
        FROM orders o
        LEFT JOIN customer c ON c.customer_id = o.customer_id
        LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
        LEFT JOIN address a ON a.address_id = o.address_id
        WHERE {where_clause}
    """


def find_orders_by_phone(db, phone: str, limit: int = 3) -> list[dict]:
    tail = _phone_tail(phone)
    if len(tail) < 7:
        return []

    rows = db.execute(
        text(_order_select_sql(
            "(c.mobile LIKE :tail OR oc.mobile LIKE :tail OR a.mobile LIKE :tail)"
        ) + """
            ORDER BY o.created_at DESC
            LIMIT :limit
        """),
        {"tail": f"%{tail}", "limit": limit},
    ).fetchall()
    return [dict(row._mapping) for row in rows]


def find_order_by_id(db, order_id: str) -> Optional[dict]:
    candidate = (order_id or "").strip()
    if not candidate:
        return None
    row = db.execute(
        text(_order_select_sql("""
            o.order_id = :oid
            OR UPPER(o.order_id) = UPPER(:oid)
            OR REPLACE(UPPER(o.order_id), 'WIX#', '') = REPLACE(UPPER(:oid), 'WIX#', '')
        """) + " LIMIT 1"),
        {"oid": candidate},
    ).fetchone()
    return _mapping(row)


async def fetch_delhivery_status(awb_number: str) -> Optional[dict]:
    awb = str(awb_number or "").strip()
    if not awb or awb.lower() == "to be assigned":
        return None
    if not DELHIVERY_TOKEN:
        logger.warning("Delhivery token not set; using local AWB fallback for %s", awb)
        return None

    url = f"{DELHIVERY_BASE_URL}/api/v1/packages/json/"
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            resp = await client.get(
                url,
                params={"waybill": awb},
                headers={"Authorization": f"Token {DELHIVERY_TOKEN}"},
            )
        if resp.status_code != 200:
            logger.warning("Delhivery tracking HTTP %s for AWB %s: %s", resp.status_code, awb, resp.text[:200])
            return None

        data = resp.json()
        shipment = (data.get("ShipmentData") or [{}])[0].get("Shipment") or {}
        if not shipment:
            return None

        scans = shipment.get("Scans") or []
        latest_scan = {}
        if scans:
            latest_scan = (scans[-1] or {}).get("ScanDetail") or {}

        return {
            "status": (shipment.get("Status") or {}).get("Status") or "",
            "expected_date": shipment.get("ExpectedDeliveryDate") or "",
            "destination": shipment.get("DestinationCity") or "",
            "latest_scan": latest_scan.get("Scan") or "",
            "latest_location": latest_scan.get("ScannedLocation") or "",
            "latest_remark": latest_scan.get("Instructions") or "",
        }
    except Exception as exc:
        logger.warning("Delhivery tracking failed for AWB %s: %s", awb, exc)
        return None


async def fetch_ekart_status(tracking_id: str) -> Optional[dict]:
    """Ekart tracking, flattened into the same keys fetch_delhivery_status returns
    so _order_facts_block doesn't care who shipped it."""
    tid = str(tracking_id or "").strip()
    if not tid or tid.lower() == "to be assigned":
        return None
    try:
        from routes.ekart import track_shipment
        data = await track_shipment(tid)
    except Exception as exc:
        logger.warning("Ekart tracking failed for %s: %s", tid, exc)
        return None

    latest = next(iter(data.get("timeline") or []), {})
    return {
        "status": data.get("status") or "",
        "expected_date": data.get("expected_date") or "",
        "destination": data.get("destination") or "",
        "latest_scan": latest.get("status") or "",
        "latest_location": latest.get("location") or "",
        "latest_remark": latest.get("remark") or "",
    }


async def fetch_tracking_status(order: dict) -> Optional[dict]:
    """Carrier status for an order, routed by orders.courier_partner. NULL means the
    order shipped before Ekart existed → Delhivery. Previously every order was sent
    to Delhivery's API, so an Ekart AWB (which is an Ekart tracking_id and unknown
    to Delhivery) always came back empty and the AI told the customer tracking was
    unavailable."""
    awb = order.get("awb_number") or ""
    if resolve_courier(order.get("courier_partner")) == "ekart":
        return await fetch_ekart_status(awb)
    return await fetch_delhivery_status(awb)


def _money(value) -> str:
    try:
        return f"₹{float(value):,.0f}"
    except (TypeError, ValueError):
        return "—"


_PAID_STATUSES = {"paid", "success", "accepted"}


# The ORDER FACTS block is ground truth — every value in it comes from the orders
# row and stays in code. The few lines that tell the model what NOT to do with a
# missing value are rules, so they live in the Brain Map (Core Rules → Order facts).

def _rule(block_id: str) -> str:
    try:
        from services import core_rules
        return core_rules.text_for(block_id)
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("order-facts rule %s unavailable (%s)", block_id, exc)
        return ""


def _append_rule(lines: list, block_id: str) -> None:
    """Add a rule as its own '- ' bullet, or nothing when it is switched off."""
    value = _rule(block_id)
    if value:
        lines.append(f"- {value}")


def _join_rule(fact: str, block_id: str) -> str:
    value = _rule(block_id)
    return f"{fact} {value}" if value else fact


def _order_facts_block(order: dict, tracking: Optional[dict], index: int, total: int) -> str:
    """One order's ground-truth facts for generate_reply()'s extra_context — NOT a
    customer-facing string. The AI composes the actual reply from this; it never
    sees a pre-written sentence, so it can't fall back to a hardcoded dead-end."""
    oid = order.get("order_id") or "—"
    pay_status = (order.get("payment_status") or "pending").lower().strip()
    amount = _money(order.get("total_amount"))
    awb = order.get("awb_number") or ""
    delivery_status = (order.get("delivery_status") or "NOT_SHIPPED").upper()
    dispatched = delivery_status in ("SHIPPED", "READY", "COMPLETED") or bool(awb)
    must_nudge = pay_status not in _PAID_STATUSES

    lines = [f"ORDER FACTS (order {index} of {total} — ground truth, do not alter, invent, or omit any value below):"]
    lines.append(f"- Order ID: {oid}")
    lines.append(f"- Payment status: {pay_status} ({amount})")
    lines.append(f"- Delivery status: {delivery_status}" + (f", AWB {awb}" if awb else " (not dispatched yet)"))
    # Courier + its own tracking link, so the AI quotes the right carrier and can
    # share a link that actually resolves (an Ekart AWB on Delhivery's site is a
    # dead page).
    if awb:
        carrier = tracking_for(order)
        lines.append(f"- Courier: {carrier['label']}")
        if carrier["link"]:
            lines.append(f"- Tracking link (share this exact URL if asked): {carrier['link']}")
    if tracking and tracking.get("status"):
        lines.append(f"- Carrier tracking status: {tracking['status']}")
        if tracking.get("expected_date"):
            lines.append(f"- Carrier expected delivery date: {tracking['expected_date']}")
        if tracking.get("latest_location"):
            lines.append(f"- Last scan: {tracking.get('latest_scan') or 'update'} at {tracking['latest_location']}")
    elif dispatched:
        _append_rule(lines, "ord_no_tracking")
    else:
        _append_rule(lines, "ord_not_dispatched")
    lines.append(f"- MUST remind customer payment is pending: {'yes' if must_nudge else 'no'}")
    return "\n".join(lines)


async def build_order_facts_for_phone(db, phone: str) -> str:
    """Ground-truth ORDER FACTS for this customer's phone number, for injection into
    generate_reply()'s extra_context. Always returns an explicit fact — including
    the no-match case — so the AI never has to guess whether data was omitted."""
    orders = find_orders_by_phone(db, phone)
    if not orders:
        tail = _phone_tail(phone)
        return _join_rule(
            f"ORDER FACTS: No order found for phone number ending {tail or 'unknown'}.",
            "ord_no_order_phone",
        )
    parts = []
    for i, order in enumerate(orders, start=1):
        tracking = await fetch_tracking_status(order)
        parts.append(_order_facts_block(order, tracking, index=i, total=len(orders)))
    return "\n\n".join(parts)


async def build_order_facts_for_id(db, order_id: str) -> str:
    """Ground-truth ORDER FACTS for a specific Order ID. Always returns an explicit
    fact, including the no-match case."""
    order = find_order_by_id(db, order_id)
    if not order:
        return _join_rule(
            f"ORDER FACTS: No order found matching Order ID '{order_id}'.",
            "ord_no_order_id",
        )
    tracking = await fetch_tracking_status(order)
    return _order_facts_block(order, tracking, index=1, total=1)
