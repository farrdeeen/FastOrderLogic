"""
services/ai_order_service.py
─────────────────────────────
Creates orders from AI WhatsApp chat, matching the OFFLINE create-order flow
(routes/orders.py create_order): same order_id format "{ocid:05d}#{suffix:05d}",
order_index = unix timestamp, gst = 18% of subtotal, and
order_status/fulfillment_status/delivery_method/tax_percent left NULL.
payment_status stays 'pending' and payment_type='online' until Razorpay confirms
payment (the webhook flips it to 'paid') — AI orders are NEVER auto-marked paid.
channel = "AI_ASSISTANT" (for attribution).

Schema facts (from actual CREATE TABLE):
- offline_customer cols: customer_id, name, mobile, email (NO address/city/state/pincode)
- orders.address_id    : NOT NULL (FK → address.address_id) — must always create an address row
- orders.order_index   : NOT NULL UNIQUE INT
- order_items cols     : item_id, order_id, product_id, model_id, color_id,
                         quantity, unit_price, total_price, extra_item_discount_percent
                         (NO sku, NO product_name)
- products SKU column  : sku_id  (NOT sku)
- address requires     : customer_id OR offline_customer_id (CHECK constraint)
"""

from __future__ import annotations

import os
import re
import json
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional, Dict, List

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

AI_CHANNEL = "AI_ASSISTANT"
_STORE_URL = (os.getenv("MTM_STORE_URL") or os.getenv("STORE_BASE_URL") or "https://mtm-store.com").rstrip("/")

# How long an UNPAID order for the same product blocks a duplicate. Tunable from
# the Brain Map (Settings → "Same item re-order block"); the env var is only its
# default, same contract as every other knob in brain_settings.
_UNPAID_DEDUP_DAYS_DEFAULT = 7

# The two duplicate-order messages. Defaults live here, admins edit them in the
# Brain Map under Fixed messages — a customer-visible string that nobody can see
# or change is exactly what the map exists to eliminate.
_DUP_ORDER_PAID = (
    "Aapne aaj hi ye order {order_id} place kiya hai (payment ho chuka hai) ✅ "
    "Agar aapko ek aur chahiye to hamari team aapse confirm kar legi 🙏"
)
_DUP_ORDER_UNPAID = (
    "Aapka order {order_id} pehle se placed hai aur {amount} ka payment pending hai. "
    "Payment complete kar dein to hum turant dispatch kar denge 🙏"
)
_OUT_OF_STOCK = (
    "Sorry 🙏 {product} abhi stock me nahi hai. Stock aate hi hum aapko turant update "
    "kar denge — tab tak koi aur model dekhna chahein to bataiye 🙂"
)

# Has this customer already got this exact product on a recent order? Keyed on the
# PHONE across BOTH identity tables — the same way customer_rag resolves a caller
# for the chat context. Cutoffs are bound params rather than NOW() - INTERVAL so
# the real query runs under SQLite in tests/test_ai_order_dedup.py.
DEDUP_SQL = """
    SELECT o.order_id, o.total_amount, o.payment_status
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
    LEFT JOIN customer c          ON c.customer_id  = o.customer_id
    WHERE (oc.mobile LIKE :tail OR c.mobile LIKE :tail)
      AND oi.product_id = :pid
      AND LOWER(COALESCE(o.order_status,'')) <> 'rejected'
      AND (
            o.created_at >= :recent_cutoff
         OR (LOWER(COALESCE(o.payment_status,'')) NOT IN ('paid','success','accepted')
             AND o.created_at >= :unpaid_cutoff)
      )
    ORDER BY o.created_at DESC
    LIMIT 1
"""


# Stock lives in the storefront's product_colors, one row per colour, so a
# product's real stock is the SUM over its colour rows — a product with a Silver
# row at 0 and a White row at 4 is IN stock. (Verified against live
# n_mtm_store_db 2026-09-04: this sum equals the `stock` the store's
# /api/products returns, for all 88 catalogue products.)
STOCK_SQL = """
    SELECT COALESCE(SUM(stock_quantity), 0) AS on_hand,
           COUNT(*)                         AS colour_rows
    FROM product_colors
    WHERE product_id = :pid
"""


def stock_for_product(product_id, db: Session) -> Optional[int]:
    """Units on hand for one catalogue product, read LIVE from product_colors.

    Returns 0 for out of stock, and None when the product has no colour row at
    all. None means *unknown*, never zero: the misc/legacy products that have
    never had a colour row would otherwise become unsellable, which is a worse
    failure than selling one unit we have to back-order.

    Deliberately live rather than the catalogue's cached `in_stock` flag — that
    copy is refreshed hourly, and placing an order is the moment stock has to be
    right. Never raises; an unreadable stock table must not cost us an order."""
    try:
        row = db.execute(text(STOCK_SQL), {"pid": product_id}).fetchone()
    except Exception:
        logger.warning("stock lookup failed for product_id=%s", product_id, exc_info=True)
        return None
    if not row or not row.colour_rows:
        return None
    return int(row.on_hand or 0)


def _unpaid_dedup_days() -> int:
    try:
        from services import brain_settings
        value = brain_settings.get("unpaid_reorder_block_days")
        if value is not None:
            return int(value)
    except Exception as exc:
        logger.debug("unpaid dedup window unavailable (%s) — using default", exc)
    try:
        return int(os.getenv("UNPAID_REORDER_BLOCK_DAYS", _UNPAID_DEDUP_DAYS_DEFAULT))
    except (TypeError, ValueError):
        return _UNPAID_DEDUP_DAYS_DEFAULT


def _msg(block_id: str, fallback: str, **subs) -> str:
    """One customer-visible message as the admin currently has it, with the code
    constant as the fallback. Never raises — an unreachable brain must not stop an
    order reply from going out."""
    try:
        from services import core_rules
        text_value = core_rules.text_for(block_id, **subs) or ""
    except Exception as exc:
        logger.warning("ai_order_service: block %s unavailable (%s) — using default", block_id, exc)
        text_value = ""
    if not text_value:
        text_value = fallback.format(**subs) if subs else fallback
    return " ".join(text_value.split())


# ─── Public entry point ───────────────────────────────────────────────────────

def price_order(order_data: dict, db: Session, wholesale: Optional[dict] = None) -> dict:
    """Every line of an order and what it costs — the ONE pricing path.

    Shared by place_ai_order (what the customer is billed) and the chat's order
    cart (services/order_cart.py — what the customer is shown before confirming),
    so the total quoted in chat and the total on the payment link cannot drift
    apart. Reads only sku / product_name / quantity / variant_* / add_ons / items
    from `order_data`; every price is re-read from the DB. Returns {"error": msg}
    when the main product cannot be priced."""
    sku = str(order_data.get("sku") or "").strip()
    try:
        quantity = max(1, int(order_data.get("quantity") or 1))
    except (TypeError, ValueError):
        quantity = 1
    name_hint = str(order_data.get("product_name") or "").strip()

    # ── 1. Product lookup (mirrors wix_sync: sku_id first, then name) ─────────
    product = _fetch_product_by_sku(sku, db)
    if not product and name_hint:
        product = _fetch_product_by_name(name_hint, db)

    if not product:
        # Fallback to misc product if one is configured
        misc_row = db.execute(
            text(_PRODUCT_PRICE_SELECT + " WHERE p.sku_id = 'misc' LIMIT 1")
        ).fetchone()
        if misc_row:
            product = {
                "product_id": misc_row.product_id,
                "name":       misc_row.name,
                "price":      float(misc_row.price or 0),
                "sale_price": float(misc_row.sale_price or 0),
                "delivery_cost": float(getattr(misc_row,"delivery_cost",0) or 0),
            }
            logger.warning(
                "AI order: SKU '%s' / name '%s' not found — assigned misc product (product_id=%s)",
                sku, name_hint, product["product_id"],
            )
        else:
            logger.warning("AI order: SKU '%s' / name '%s' not found in DB.", sku, name_hint)
            return {"error": f"Product with SKU '{sku}' not found. Please verify the SKU."}

    product_id   = product["product_id"]
    product_name = product["name"]
    base_unit_price = Decimal(str(product["sale_price"] or product["price"] or 0))

    # A settled wholesale negotiation REPLACES the shelf price for the main line.
    # Without this the bot spent a whole conversation agreeing a bulk rate and then
    # billed the single-piece price anyway — the customer sees one number in chat
    # and a different, higher one on the payment link.
    ws_applied = bool(wholesale and wholesale.get("sku") == sku
                      and Decimal(str(wholesale.get("unit_price") or 0)) > 0)
    if ws_applied:
        base_unit_price = Decimal(str(wholesale["unit_price"]))
        logger.info("AI order: wholesale price ₹%s/pc applied to sku=%s (catalogue ₹%s)",
                    base_unit_price, sku, product["sale_price"] or product["price"])

    if base_unit_price <= 0:
        logger.error("AI order: product '%s' has zero/invalid price.", sku)
        return {"error": "Product price is not set correctly. Please contact support."}

    # ── 1b. Variant sub-option + combo add-ons — resolved against THIS product's
    # own catalogue data only, never from LLM-supplied numbers. Products with no
    # variants/combo_offers (the common case) leave everything below a no-op.
    addons = get_product_addons(sku, db)

    # Every chosen sub-option, one per variant group ("RD Service: 3 Year", "Bank: SBI").
    # `variants` is the chat cart's list; the single variant_group/variant_option
    # pair is the model JSON's legacy shape, used only when the cart chose none.
    wanted = [v for v in (order_data.get("variants") or []) if isinstance(v, dict)]
    legacy_group = str(order_data.get("variant_group") or "").strip()
    legacy_option = str(order_data.get("variant_option") or "").strip()
    if not wanted and legacy_group and legacy_option:
        wanted = [{"group": legacy_group, "option": legacy_option}]
    variant_delta = Decimal("0")
    notes: List[str] = []
    for want in wanted:
        variant_group = str(want.get("group") or "").strip()
        variant_option = str(want.get("option") or "").strip()
        group_match = next(
            (g for g in addons["variants"] if str(g.get("name") or "").strip().lower() == variant_group.lower()),
            None,
        )
        if not group_match:
            logger.warning("AI order: variant_group '%s' not found for sku=%s — ignoring", variant_group, sku)
            continue
        options = [str(o) for o in (group_match.get("options") or [])]
        option_match = next((o for o in options if o.lower() == variant_option.lower()), None)
        if not option_match:
            logger.warning("AI order: variant_option '%s' not valid for group '%s' sku=%s — ignoring",
                           variant_option, variant_group, sku)
            continue
        prices = group_match.get("prices") or {}
        delta_val = prices.get(option_match)
        if delta_val is None:
            delta_val = next((val for k, val in prices.items() if k.lower() == option_match.lower()), 0)
        variant_delta += Decimal(str(delta_val or 0))
        notes.append(f"{group_match.get('name')}: {option_match}")
    variant_note = "; ".join(notes)

    unit_price = base_unit_price + variant_delta
    main_total = unit_price * quantity
    line_items = [{
        "sku":         sku,
        "product_id":  product_id,
        "name":        product_name,
        "quantity":    quantity,
        "unit_price":  unit_price,
        "total_price": main_total,
    }]

    valid_combos = {c["sku"]: c for c in addons["combos"]}
    seen_addon_skus: set[str] = set()
    addon_names: List[str] = []
    for entry in (order_data.get("add_ons") or []):
        addon_sku = str((entry or {}).get("sku") or "").strip()
        if not addon_sku or addon_sku in seen_addon_skus:
            continue
        combo = valid_combos.get(addon_sku)
        if not combo:
            logger.warning("AI order: add_on sku '%s' is not a valid combo for main sku=%s — dropping", addon_sku, sku)
            continue
        addon_product = _fetch_product_by_sku(addon_sku, db)
        if not addon_product:
            logger.warning("AI order: combo add_on sku '%s' not found in products — dropping", addon_sku)
            continue
        seen_addon_skus.add(addon_sku)
        combo_price = Decimal(str(combo.get("combo_price") or 0))
        addon_names.append(combo.get("name") or addon_product["name"])
        line_items.append({
            "sku":         addon_sku,
            "product_id":  addon_product["product_id"],
            "name":        combo.get("name") or addon_product["name"],
            "quantity":    1,
            "unit_price":  combo_price,
            "total_price": combo_price,
        })

    # ── 1c. Extra catalogue products in the SAME order ("aur ek antenna bhi
    # chahiye"). Unlike combo add-ons these are ordinary catalogue items at their
    # own catalogue price and are not limited to this product's combo_offers, so
    # the customer can order any mix of products in one go. The LLM supplies only
    # sku + quantity; every price is re-read from the DB here.
    extra_names: List[str] = []
    seen_item_skus = {sku.strip().lower(), *(s.lower() for s in seen_addon_skus)}
    for entry in (order_data.get("items") or []):
        item_sku = str((entry or {}).get("sku") or "").strip()
        if not item_sku or item_sku.lower() in seen_item_skus:
            continue
        item_product = _fetch_product_by_sku(item_sku, db)
        if not item_product:
            logger.warning("AI order: extra item sku '%s' not in catalogue — dropping", item_sku)
            continue
        item_price = Decimal(str(item_product["sale_price"] or item_product["price"] or 0))
        if item_price <= 0:
            logger.warning("AI order: extra item sku '%s' has no usable price — dropping", item_sku)
            continue
        try:
            item_qty = max(1, int((entry or {}).get("quantity") or 1))
        except (TypeError, ValueError):
            item_qty = 1
        seen_item_skus.add(item_sku.lower())
        extra_names.append(item_product["name"])
        line_items.append({
            "sku":         item_sku,
            "product_id":  item_product["product_id"],
            "name":        item_product["name"],
            "quantity":    item_qty,
            "unit_price":  item_price,
            "total_price": item_price * item_qty,
        })

    subtotal = sum((li["total_price"] for li in line_items), Decimal("0"))
    total_items_count = sum(li["quantity"] for li in line_items)
    # Single shipment for the whole order — delivery is charged once, from the
    # main product only (combo add-ons ship together with it). Free delivery is
    # the Wholesale Agent's FIRST concession, so it has to survive to the invoice:
    # billing it after giving it away is the same broken promise as the price.
    delivery_charge = Decimal(str(product.get("delivery_cost") or 0))
    if ws_applied and wholesale.get("free_delivery"):
        delivery_charge = Decimal("0")
    total_amount = subtotal + delivery_charge
    # GST shown the same way as the offline create-order flow: 18% of subtotal.
    gst_amount = (subtotal * Decimal("0.18")).quantize(Decimal("0.01"))


    return {
        "product": product, "sku": sku, "quantity": quantity, "unit_price": unit_price,
        "line_items": line_items, "addon_names": addon_names, "extra_names": extra_names,
        "variant_note": variant_note, "subtotal": subtotal, "delivery_charge": delivery_charge,
        "total_amount": total_amount, "total_items_count": total_items_count, "gst_amount": gst_amount,
    }


def place_ai_order(order_data: dict, db: Session, wholesale: Optional[dict] = None,
                   phone: Optional[str] = None, payment_type: str = "online",
                   staff_order: bool = False, remark: Optional[str] = None,
                   placed_by: str = "admin") -> dict:
    """
    Create an order in the database from AI-collected customer details.

    order_data keys (from AI JSON block):
        name, mobile, address, city, state, pincode,
        product_name, sku, quantity (defaults to 1)
    Optional add-on keys (validated server-side against this product's own
    catalogue data — never trusted at face value from the LLM):
        variant_group, variant_option — a structured sub-option (e.g.
            "RD Service" / "2 Year") whose price delta comes from
            products.variants, added to the main item's unit price.
        add_ons — [{"sku": "..."}] combo items, priced from this product's
            own products.combo_offers combo_price, added as separate order_items.
        items — [{"sku": "...", "quantity": n}] any OTHER catalogue products the
            customer wants in the same order (multi-item orders), each priced from
            its own catalogue price. Unknown/duplicate SKUs are dropped.

    `wholesale` (server-computed, NEVER from the AI JSON) is the settled outcome of
    a Wholesale-Agent negotiation — {"sku", "unit_price", "free_delivery"} from
    wholesale_agent.settled_price(). When its sku matches the MAIN product, that
    price replaces the catalogue price for the main line and free delivery zeroes
    the delivery charge. It deliberately does NOT touch combo add-ons or extra
    catalogue items: only the negotiated product was negotiated.

    Returns dict:
        success, order_id, message, total,
        product_name, unit_price, quantity,   (main item, kept for callers of the old shape)
        line_items                            (all items actually placed, incl. add-ons)
    """
    try:
        v = _validate_order_data(order_data)
    except ValueError as exc:
        return {"success": False, "order_id": None, "message": str(exc), "total": None}

    name     = v["name"]
    mobile   = v["mobile"]
    email    = v["email"]
    address  = v["address"]
    city     = v["city"]
    state    = v["state"]
    pincode  = v["pincode"]
    sku      = v["sku"]
    quantity = v["quantity"]
    # WHO this order belongs to: the channel's own verified number, NOT the
    # `mobile` the model put in the JSON — it copies that out of whatever the chat
    # happened to contain, and one live order took the first number out of the
    # customer's own WhatsApp signature block and opened a second account for
    # someone who already had one. `mobile` stays the delivery contact below.
    _phone_digits   = re.sub(r"\D", "", str(phone or ""))[-10:]
    identity_mobile = _phone_digits if len(_phone_digits) == 10 else mobile
    # Legacy free-text variant/combo note (e.g. "without antenna"), kept for
    # backward compatibility. Superseded by variant_group/variant_option below
    # when present, which also carry a validated price delta.
    variant  = (order_data.get("variant") or "").strip()

    priced = price_order({**order_data, "sku": sku, "quantity": quantity,
                          "product_name": v.get("product_name")}, db, wholesale)
    if priced.get("error"):
        return {"success": False, "order_id": None, "message": priced["error"], "total": None}
    product_id        = priced["product"]["product_id"]
    product_name      = priced["product"]["name"]
    unit_price        = priced["unit_price"]
    line_items        = priced["line_items"]
    addon_names       = priced["addon_names"]
    extra_names       = priced["extra_names"]
    variant_note      = priced["variant_note"]
    subtotal          = priced["subtotal"]
    delivery_charge   = priced["delivery_charge"]
    total_amount      = priced["total_amount"]
    total_items_count = priced["total_items_count"]
    gst_amount        = priced["gst_amount"]

    # ── 1d. Stock check — every line this order would create ──────────────────
    # Runs over line_items, not just the main SKU, so a combo add-on or an extra
    # catalogue item can't ship out of stock behind an in-stock main product.
    # Before the dedup query and before any row is written, so a refused order
    # leaves no customer/address/order behind. Only a real 0 blocks; unknown
    # stock (no colour row) goes through — see stock_for_product.
    for li in line_items:
        on_hand = stock_for_product(li["product_id"], db)
        if on_hand is not None and on_hand <= 0:
            logger.info("AI order refused: %s (product_id=%s) is out of stock",
                        li["name"], li["product_id"])
            return {
                "success":      False,
                "out_of_stock": True,
                "order_id":     None,
                "product_name": li["name"],
                "total":        None,
                "message":      _msg("msg_out_of_stock", _OUT_OF_STOCK, product=li["name"]),
            }

    remark_parts = []
    if variant_note:
        remark_parts.append(f"Variant: {variant_note}")
    elif variant:
        remark_parts.append(f"Variant: {variant}")
    if addon_names:
        remark_parts.append(f"Add-ons: {', '.join(addon_names)}")
    if extra_names:
        remark_parts.append(f"Extra items: {', '.join(extra_names)}")
    if staff_order:
        remark_parts.append(f"Placed by {placed_by} on WhatsApp ({payment_type})")
    if remark:
        remark_parts.append(remark)
    remarks = " | ".join(remark_parts)[:255] or None

    # ── Dedup: don't re-place an order the customer already has ─────────────────
    # Any-channel dedup: if this customer already ordered the SAME product recently
    # (offline, AI, web — paid or unpaid), don't place a duplicate.
    #
    # Keyed on the PHONE across both identity tables, and run BEFORE the customer
    # row is created. Keyed on offline_customer_id instead — as it was — the guard
    # was unfalsifiable: that row gets created from the model's own JSON moments
    # earlier, so any customer whose account lives in `customer` (every mtm-store
    # buyer), or whose number the model misread, got a brand-new id that by
    # construction owned no orders, and the check passed every time. It let a live
    # customer be sent two payment links for the same ₹29,051 printer 3 minutes
    # apart. Running it first also stops a blocked duplicate leaving an orphan
    # identity row behind.
    #
    # PAID and UNPAID get different windows on purpose. A paid order only blocks a
    # re-order for a day: buying the same thing again a week later is a normal
    # repeat sale. An UNPAID one blocks for much longer (_UNPAID_DEDUP_DAYS),
    # because the order is still standing and re-placing it just splits one
    # customer across two half-orders — the customer should be finishing the
    # payment on the order they already have. This is the last line of defence
    # behind the Brain-Map rule "Customer record — Asking again for an UNPAID
    # item": the rule keeps the conversation from getting here, and this keeps the
    # duplicate out of the database when the model emits the JSON anyway.
    #
    # WHOLESALERS skip it entirely. They re-order the same items several times a
    # day with older orders still on credit, so every guard above refused a real
    # order (Grace Infoline and Necola, Oct 2026). Their chat orders are booked as
    # offline orders, the same as when staff key them in.
    from services.wholesale_agent import is_marked_wholesaler
    wholesaler = is_marked_wholesaler(db, identity_mobile)
    _now = datetime.now()
    # A staff order (admin WhatsApp) is a human decision — never second-guessed.
    existing = None if (wholesaler or staff_order) else db.execute(
        text(DEDUP_SQL),
        {"tail": f"%{identity_mobile}", "pid": product_id,
         "recent_cutoff": _now - timedelta(hours=24),
         "unpaid_cutoff": _now - timedelta(days=_unpaid_dedup_days())},
    ).fetchone()
    if existing:
        paid = str(existing.payment_status or "").lower() in ("paid", "success", "accepted")
        logger.info("AI order dedup: existing order %s (paid=%s) for %s product %s — not re-placing",
                    existing.order_id, paid, identity_mobile, product_id)
        due = float(existing.total_amount or total_amount or 0)
        msg = (
            _msg("msg_dup_order_paid", _DUP_ORDER_PAID, order_id=existing.order_id)
            if paid else
            _msg("msg_dup_order_unpaid", _DUP_ORDER_UNPAID,
                 order_id=existing.order_id, amount=f"₹{due:,.0f}" if due else "")
        )
        return {
            "success": True, "duplicate": True, "order_id": existing.order_id,
            "duplicate_unpaid": not paid,
            "product_name": product_name, "unit_price": float(unit_price), "quantity": quantity,
            "total": float(existing.total_amount or total_amount), "message": msg,
        }

    # ── 2. Offline customer (name + mobile + email) ────────────────────────────
    # A GST buyer's customer row carries the legal entity name — Zoho invoices
    # that as contact_name. `name` (the person) still goes on the address below,
    # so the courier slip keeps someone to ask for at the door.
    offline_customer_id = _get_or_create_offline_customer(
        name=name, mobile=identity_mobile, email=email, db=db,
        gst_number=v.get("gst_number", ""), business_name=v.get("business_name", ""))

    # ── 3. State lookup (mirrors wix_sync find_state_id) ──────────────────────
    state_id = _find_state_id(state, db) or 1

    # ── 4. Address row — find existing or create new (mirrors wix_sync) ────────
    address_id = _find_or_create_address(
        offline_customer_id=offline_customer_id,
        name=name,
        mobile=mobile,
        address_line=address,
        city=city,
        state_id=state_id,
        pincode=pincode,
        db=db,
    )

    # ── 5. Order ID + order_index (mirror the offline create-order flow) ───────
    now         = datetime.now()
    order_id    = _generate_order_id(db, offline_customer_id)
    order_index = int(now.timestamp())

    # ── 6. Insert orders row FIRST (order_items FK depends on it) ─────────────
    try:
        # Column set mirrors routes/orders.py create_order (offline flow):
        # order_status / fulfillment_status / delivery_method / tax_percent are
        # left NULL at creation, gst is stored as 18% of subtotal, and the order
        # is a prepaid order that is still pending payment (pay link follows).
        db.execute(
            text("""
                INSERT INTO orders (
                    order_id,
                    offline_customer_id,
                    address_id,
                    channel,
                    payment_status,
                    delivery_status,
                    total_items,
                    subtotal,
                    discount_percent,
                    delivery_charge,
                    total_amount,
                    payment_type,
                    gst,
                    order_index,
                    remarks,
                    created_at,
                    updated_at
                ) VALUES (
                    :order_id,
                    :offline_customer_id,
                    :address_id,
                    :channel,
                    :payment_status,
                    'NOT_SHIPPED',
                    :total_items,
                    :subtotal,
                    0.00,
                    :delivery_charge,
                    :total_amount,
                    :payment_type,
                    :gst,
                    :order_index,
                    :remarks,
                    :now,
                    :now
                )
            """),
            {
                "order_id":            order_id,
                "offline_customer_id": offline_customer_id,
                "address_id":          address_id,
                "channel":             "offline" if (wholesaler or staff_order) else AI_CHANNEL,
                "payment_type":        payment_type,
                # Staff (admin WhatsApp) orders are done deals, like the order
                # form's offline orders. Wholesaler orders stay pending: they
                # really are unpaid until Razorpay confirms.
                "payment_status":      "paid" if staff_order and (payment_type or "").lower() != "pending" else "pending",
                "total_items":         total_items_count,
                "subtotal":            float(subtotal),
                "delivery_charge":     float(delivery_charge),
                "total_amount":        float(total_amount),
                "gst":                 float(gst_amount),
                "order_index":         order_index,
                "remarks":             remarks,
                "now":                 now,
            },
        )
        db.commit()
        logger.debug("Committed orders row for %s", order_id)
    except Exception as exc:
        db.rollback()
        logger.exception("AI order INSERT orders failed for %s: %s", order_id, exc)
        return {
            "success":  False,
            "order_id": None,
            "message":  "Failed to create order record. Please try again.",
            "total":    None,
        }

    # ── 7. Insert one order_items row per line item (main product + any combo
    # add-ons). For a single-item order (no add-ons) the main item's total_price
    # is kept EXACTLY as before — the full order total_amount incl. delivery —
    # for backward compatibility. When add-ons are present there is no prior
    # convention to preserve, so each item's total_price is its own line total
    # (unit_price × quantity); delivery stays a one-time charge on the order.
    try:
        for li in line_items:
            item_total_price = total_amount if len(line_items) == 1 else li["total_price"]
            result = db.execute(
                text("""
                    INSERT INTO order_items (
                        order_id,
                        product_id,
                        model_id,
                        color_id,
                        quantity,
                        unit_price,
                        total_price
                    ) VALUES (
                        :order_id,
                        :product_id,
                        NULL,
                        NULL,
                        :quantity,
                        :unit_price,
                        :total_price
                    )
                """),
                {
                    "order_id":    order_id,
                    "product_id":  li["product_id"],
                    "quantity":    li["quantity"],
                    "unit_price":  float(li["unit_price"]),
                    "total_price": float(item_total_price),
                },
            )
            item_id = result.lastrowid

            # ── 8. order_details (legacy required — mirrors wix_sync) ──────────
            db.execute(
                text("""
                    INSERT INTO order_details (item_id, order_id, product_id, sr_no)
                    VALUES (:item_id, :order_id, :product_id, NULL)
                """),
                {"item_id": item_id, "order_id": order_id, "product_id": li["product_id"]},
            )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("AI order INSERT order_items failed for %s: %s", order_id, exc)
        return {
            "success":  False,
            "order_id": order_id,
            "message":  "Order header created but line items failed. Contact support.",
            "total":    float(total_amount),
        }

    logger.info(
        "AI order placed: order_id=%s | customer=%s | SKU=%s | qty=%d | items=%d | total=₹%.0f",
        order_id, name, sku, quantity, len(line_items), total_amount,
    )

    # Auto-classify the customer from this order's TOTAL pieces (1 pc = Consumer,
    # >1 = Retailer, >25 = Wholesaler). Upgrade-only: a Wholesaler buying 1 pc
    # later keeps the Wholesaler tag. Best-effort — never blocks the order.
    try:
        from services.customer_category import category_from_quantity, update_customer_category
        total_pieces = sum(int(li.get("quantity") or 0) for li in line_items) or quantity
        update_customer_category(db, mobile, category_from_quantity(total_pieces))
    except Exception as exc:
        logger.debug("customer category update skipped for order %s: %s", order_id, exc)

    return {
        "success":      True,
        "order_id":     order_id,
        "product_name": product_name,
        "unit_price":   float(unit_price),
        "quantity":     quantity,
        "total":        float(total_amount),
        "line_items": [
            {
                "name":        li["name"],
                "quantity":    li["quantity"],
                "unit_price":  float(li["unit_price"]),
                "total_price": float(total_amount) if len(line_items) == 1 else float(li["total_price"]),
            }
            for li in line_items
        ],
        "message": (
            f"Order {order_id} placed successfully! "
            f"{product_name} x{quantity} = ₹{total_amount:,.0f}. "
            f"Payment pending."
        ),
    }


# ─── WhatsApp confirmation ────────────────────────────────────────────────────

def build_order_confirmation_message(result: dict, customer_name: str) -> str:
    if not result.get("success"):
        return (
            f"Sorry {customer_name}, I couldn't place your order. "
            f"{result.get('message', 'Please try again or contact our team.')} "
            f"Powered by mTm AI Assistant[DāSh Store]"
        )

    order_id    = result["order_id"]
    total       = result.get("total", 0)
    line_items  = result.get("line_items") or []

    if len(line_items) > 1:
        items_block = "\n".join(
            f"🛒 {li.get('name', 'item')} × {li.get('quantity', 1)} — ₹{li.get('total_price', 0):,.0f}"
            for li in line_items
        )
    else:
        # Kept as a single literal line (not derived from line_items) so a
        # plain single-product order reads exactly as it always has.
        product_name = result.get("product_name", "your item")
        quantity     = result.get("quantity", 1)
        items_block  = f"🛒 {product_name} × {quantity}"

    return (
        f"✅ Order confirmed, {customer_name}!\n\n"
        f"📦 Order ID: *{order_id}*\n"
        f"{items_block}\n"
        f"💰 Total: ₹{total:,.0f}\n"
        f"💳 Payment: Pending\n\n"
        f"Neeche diye gaye pay now button prr click krke payment complete karein\n"
        f"Payemnt complete hone ke baad aapko tracking details share krdi jayegi\n"
        f"Please complete your payment using below Pay Now Button\n"
        f"Once paid, we'll ship within 1 business days 🚀\n\n"
        f"Powered by mTm AI Assistant[DāSh Store]"
    )


# ─── Product add-ons (variants + combo offers) ────────────────────────────────

def _parse_json_column(value) -> list:
    """products.variants / products.combo_offers come back from PyMySQL as a
    JSON string — but confirmed live against production data, the stored value
    is itself a JSON string literal wrapping the real array (double-encoded),
    so a single json.loads yields another string, not a list. Unwrap until a
    list appears (bounded, so a malformed value can't loop forever)."""
    for _ in range(3):
        if isinstance(value, str):
            try:
                value = json.loads(value) if value else []
            except (TypeError, ValueError):
                return []
        else:
            break
    return value if isinstance(value, list) else []


def get_product_addons(sku: str, db: Session) -> Dict:
    """
    Return this product's structured variant sub-options and combo add-on
    offers, read straight from products.variants / products.combo_offers
    (JSON columns already maintained by the mtm-store website — see product
    table docs). Combo entries store the target product's internal product_id;
    this resolves each to an orderable sku_id + display name.

    Returns {"variants": [...], "combos": [{"sku","name","combo_price"}, ...]}.
    Empty lists (the common case — most products have neither) are a no-op
    for every caller. Never raises — any lookup/parse failure yields empty.
    """
    empty: Dict = {"variants": [], "combos": []}
    if not sku:
        return empty
    try:
        row = db.execute(
            text("SELECT product_id, variants, combo_offers FROM products WHERE sku_id = :sku LIMIT 1"),
            {"sku": sku},
        ).fetchone()
        if not row:
            return empty

        variants = _parse_json_column(row.variants)
        combo_offers = _parse_json_column(row.combo_offers)

        combos = []
        for entry in combo_offers:
            target_pid = (entry or {}).get("product_id")
            if not target_pid:
                continue
            target = db.execute(
                text("SELECT sku_id, name FROM products WHERE product_id = :pid LIMIT 1"),
                {"pid": target_pid},
            ).fetchone()
            if not target or not target.sku_id:
                continue
            combos.append({
                "sku":         target.sku_id,
                "name":        entry.get("label") or target.name,
                "combo_price": float(entry.get("combo_price") or 0),
            })

        return {"variants": variants, "combos": combos}
    except Exception:
        logger.warning("get_product_addons failed for sku=%s", sku, exc_info=True)
        return empty


# ─── Internal helpers ─────────────────────────────────────────────────────────

def _clean_gstin(value) -> str:
    """A GSTIN as 15 uppercase alphanumerics, or "" if it clearly isn't one.

    Deliberately lenient about what it REJECTS: a wrong-looking number is dropped
    rather than raising, because a bad GST string must never cost us the order."""
    gstin = re.sub(r"[^0-9A-Za-z]", "", str(value or "")).upper()
    return gstin if len(gstin) == 15 else ""


def _validate_order_data(data: dict) -> dict:
    required = ["name", "mobile", "address", "city", "state", "pincode", "sku"]
    missing = [f for f in required if not str(data.get(f, "")).strip()]
    if missing:
        raise ValueError(f"Missing required order fields: {', '.join(missing)}")

    mobile = re.sub(r"\D", "", str(data["mobile"]))
    if len(mobile) < 10:
        raise ValueError(f"Invalid mobile number: {data['mobile']}")

    pincode = str(data["pincode"]).strip()
    if not pincode.isdigit() or len(pincode) != 6:
        raise ValueError(f"Invalid pincode: {pincode}. Must be 6 digits.")

    try:
        quantity = int(data.get("quantity") or 1)
        if quantity < 1:
            quantity = 1
    except (TypeError, ValueError):
        quantity = 1

    return {
        "name":         str(data["name"]).strip(),
        "mobile":       mobile[-10:],
        "email":        str(data.get("email") or "").strip(),
        "address":      str(data["address"]).strip(),
        "city":         str(data["city"]).strip(),
        "state":        str(data["state"]).strip(),
        "pincode":      pincode,
        "sku":          str(data["sku"]).strip(),
        "quantity":     quantity,
        "product_name": str(data.get("product_name") or "").strip(),
        # Wholesale buyers are invoiced against their GSTIN. Optional: a wholesaler
        # without one still gets an order, just without GST on the invoice.
        "gst_number":   _clean_gstin(data.get("gst_number")),
        # The legal entity on the GST certificate, which is who the invoice is
        # actually raised to. Only meaningful alongside a GSTIN — a retail buyer
        # has none, and `name` stays the person for them.
        "business_name": str(data.get("business_name") or "").strip(),
    }


# Prices live in product_colors (price = selling price, original_price = MRP),
# NOT on the products table. Each product has at least one product_colors row.
_PRODUCT_PRICE_SELECT = """
    SELECT
        p.product_id,
        p.name,
        pc.original_price AS price,
        pc.price          AS sale_price,
        COALESCE(p.delivery_cost, 0) AS delivery_cost
    FROM products p
    JOIN product_colors pc ON pc.product_id = p.product_id
"""


def _fetch_product_by_sku(sku: str, db: Session) -> Optional[Dict]:
    """Look up product (+ price from product_colors) by exact sku_id."""
    if not sku:
        return None
    row = db.execute(
        text(_PRODUCT_PRICE_SELECT + """
            WHERE p.sku_id = :sku
            ORDER BY pc.price ASC
            LIMIT 1
        """),
        {"sku": sku},
    ).fetchone()

    if not row:
        return None
    return {
        "product_id": row.product_id,
        "name":       row.name,
        "price":      float(row.price or 0),
        "sale_price": float(row.sale_price or 0),
        "delivery_cost": float(row.delivery_cost or 0),
    }


def _fetch_product_by_name(name: str, db: Session) -> Optional[Dict]:
    """Fallback name lookup (+ price from product_colors)."""
    if not name:
        return None
    row = db.execute(
        text(_PRODUCT_PRICE_SELECT + """
            WHERE LOWER(p.name) = :n
            ORDER BY pc.price ASC
            LIMIT 1
        """),
        {"n": name.lower()},
    ).fetchone()
    if not row:
        row = db.execute(
            text(_PRODUCT_PRICE_SELECT + """
                WHERE LOWER(p.name) LIKE :n
                ORDER BY pc.price ASC
                LIMIT 1
            """),
            {"n": f"%{name.lower()}%"},
        ).fetchone()
    if not row:
        return None
    return {
        "product_id": row.product_id,
        "name":       row.name,
        "price":      float(row.price or 0),
        "sale_price": float(row.sale_price or 0),
        "delivery_cost": float(row.delivery_cost or 0),
    }


def _get_or_create_offline_customer(name: str, mobile: str, db: Session, email: str = "",
                                    gst_number: str = "", business_name: str = "") -> int:
    """
    Mirrors wix_sync create_or_get_offline_customer.
    offline_customer schema: customer_id, name, mobile, email, gst_number.

    With a GSTIN, the row's `name` is the business legal name rather than the
    person — that is the name Zoho puts on the invoice. No extra column.
    """
    # Only a GST order names the company; a retail buyer is their own name.
    if gst_number and business_name:
        name = business_name

    row = db.execute(
        text("SELECT customer_id, email, gst_number FROM offline_customer "
             "WHERE mobile = :mobile LIMIT 1"),
        {"mobile": mobile},
    ).fetchone()

    if row:
        # Backfill email / GSTIN if we now have one and the record was missing it.
        # Only ever fills a blank — an existing GSTIN is never overwritten by a
        # value the model extracted from chat.
        if email and not (row.email or "").strip():
            db.execute(
                text("UPDATE offline_customer SET email = :email WHERE customer_id = :cid"),
                {"email": email, "cid": row.customer_id},
            )
        if gst_number and not (row.gst_number or "").strip():
            db.execute(
                text("UPDATE offline_customer SET gst_number = :g WHERE customer_id = :cid"),
                {"g": gst_number, "cid": row.customer_id},
            )
        # A retail buyer who comes back wanting a GST invoice is the common case,
        # and their row still holds their personal name — which would go on the
        # invoice. Promote it to the legal name whenever we were given one.
        if gst_number and business_name:
            db.execute(
                text("UPDATE offline_customer SET name = :name WHERE customer_id = :cid"),
                {"name": business_name, "cid": row.customer_id},
            )
        return row.customer_id

    db.execute(
        text("INSERT INTO offline_customer (name, mobile, email, gst_number) "
             "VALUES (:name, :mobile, :email, :gst)"),
        {"name": name, "mobile": mobile, "email": email or None, "gst": gst_number or None},
    )
    db.flush()
    return db.execute(text("SELECT LAST_INSERT_ID()")).scalar()


def _find_state_id(state_text: Optional[str], db: Session) -> Optional[int]:
    """Mirrors wix_sync find_state_id with abbreviation map."""
    if not state_text:
        return None

    s = state_text.strip().lower()

    # Handle ISO codes like "IN-UP"
    if "-" in s:
        parts = s.split("-", 1)
        if len(parts) == 2:
            s = parts[1]

    abbrev = {
        "ap": "andhra pradesh", "ar": "arunachal pradesh", "as": "assam",
        "br": "bihar", "ct": "chhattisgarh", "ga": "goa", "gj": "gujarat",
        "hr": "haryana", "hp": "himachal pradesh", "jh": "jharkhand",
        "jk": "jammu and kashmir", "ka": "karnataka", "kl": "kerala",
        "mp": "madhya pradesh", "mh": "maharashtra", "mn": "manipur",
        "ml": "meghalaya", "mz": "mizoram", "nl": "nagaland",
        "or": "odisha", "pb": "punjab", "rj": "rajasthan", "sk": "sikkim",
        "tn": "tamil nadu", "tg": "telangana", "tr": "tripura",
        "up": "uttar pradesh", "ut": "uttarakhand", "wb": "west bengal",
        "an": "andaman and nicobar islands", "ch": "chandigarh",
        "dn": "dadra and nagar haveli and daman and diu",
        "dd": "daman and diu", "dh": "dadra and nagar haveli",
        "dl": "delhi", "la": "ladakh", "ld": "lakshadweep", "py": "puducherry",
    }
    if s in abbrev:
        s = abbrev[s]

    row = db.execute(
        text("SELECT state_id FROM state WHERE LOWER(name) = :n LIMIT 1"),
        {"n": s},
    ).fetchone()
    if row:
        return int(row[0])

    if len(s) > 2:
        row2 = db.execute(
            text("SELECT state_id FROM state WHERE LOWER(name) LIKE :n LIMIT 1"),
            {"n": f"%{s}%"},
        ).fetchone()
        return int(row2[0]) if row2 else None

    return None


def _find_or_create_address(
    offline_customer_id: int,
    name: str,
    mobile: str,
    address_line: str,
    city: str,
    state_id: int,
    pincode: str,
    db: Session,
) -> int:
    """
    Mirrors wix_sync: reuse existing address if found, else create.
    address table CHECK constraint requires customer_id OR offline_customer_id.
    """
    # Try to reuse an existing address for this customer+line+pincode+city
    try:
        existing = db.execute(
            text("""
                SELECT address_id FROM address
                WHERE offline_customer_id = :ocid
                  AND (address_line = :addr OR address_line LIKE :addr_like)
                  AND (pincode = :pin OR :pin = '')
                  AND (city = :city OR :city = '')
                LIMIT 1
            """),
            {
                "ocid":      offline_customer_id,
                "addr":      address_line,
                "addr_like": f"%{address_line}%",
                "pin":       pincode,
                "city":      city,
            },
        ).fetchone()
        if existing:
            logger.debug("Reused address %s for offline_customer %s", existing.address_id, offline_customer_id)
            return existing.address_id
    except Exception as exc:
        logger.warning("Address lookup failed, will create new: %s", exc)

    now = datetime.now()
    db.execute(
        text("""
            INSERT INTO address (
                offline_customer_id,
                name,
                mobile,
                pincode,
                locality,
                address_line,
                city,
                state_id,
                address_type,
                created_at,
                updated_at,
                is_available
            ) VALUES (
                :offline_customer_id,
                :name,
                :mobile,
                :pincode,
                '',
                :address_line,
                :city,
                :state_id,
                'shipping',
                :now,
                :now,
                1
            )
        """),
        {
            "offline_customer_id": offline_customer_id,
            "name":                name,
            "mobile":              mobile,
            "pincode":             pincode,
            "address_line":        address_line,
            "city":                city,
            "state_id":            state_id,
            "now":                 now,
        },
    )
    db.flush()
    return db.execute(text("SELECT LAST_INSERT_ID()")).scalar()


def _generate_order_id(db: Session, offline_customer_id: int) -> str:
    """
    Build an order_id in the SAME format as the offline create-order flow
    (routes/orders.py): "{offline_customer_id:05d}#{global_suffix+1:05d}",
    e.g. "02701#05113". This keeps AI orders structurally identical to offline
    orders so dashboards, serial search, invoicing and payment webhooks treat
    them the same way.
    """
    prefix = str(offline_customer_id).zfill(5)
    last_suffix = db.execute(
        text("""
            SELECT CAST(SUBSTRING_INDEX(order_id, '#', -1) AS UNSIGNED) AS suffix
            FROM orders
            WHERE order_id REGEXP '^[0-9]{5}#[0-9]{5}$'
            ORDER BY suffix DESC
            LIMIT 1
        """)
    ).scalar()
    next_suffix = (int(last_suffix) + 1) if last_suffix else 1
    return f"{prefix}#{next_suffix:05d}"