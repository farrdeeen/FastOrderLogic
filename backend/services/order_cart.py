"""
services/order_cart.py

The order a chat is building, held in code (chat_sessions.order_cart, JSON).

Why: the items used to live only in the model's memory of the conversation. Live
chat 916392831290 showed what that costs — the customer accepted a combo add-on,
the router read the add-on's name as a NEW product and swapped out the main item,
the model added up a ₹3,251 total itself, and an "only the cable" edit restarted
the whole details collection. Now:

  - the router writes item changes here (main pick, combo add-on, extra product,
    quantity, remove / keep-only), never by replacing the product in play;
  - the model is shown the priced cart (one pricing path, shared with billing —
    ai_order_service.price_order) and never adds prices up itself;
  - the confirmation summary the customer agrees to carries the cart's lines, and
    the order is built from that same cart.

The cart overrides the model's order JSON ONLY when the customer was shown
exactly this cart in the last summary (`shown`). Anything else — a cart the router
never saw, or one changed after the summary — leaves the model's JSON in charge,
i.e. today's behaviour. The order is what the customer confirmed.
"""

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_MAX_AGE = timedelta(days=3)   # an abandoned cart must not resurface next week


def empty() -> dict:
    return {"sku": "", "name": "", "quantity": 1, "add_ons": [], "items": [], "removed": [], "shown": ""}


# ── persistence ───────────────────────────────────────────────────────────────

def load(db: Session, session_id: int) -> dict:
    try:
        raw = db.execute(text("SELECT order_cart FROM chat_sessions WHERE id = :sid"),
                         {"sid": session_id}).scalar()
        cart = json.loads(raw) if raw else None
    except Exception as exc:
        logger.debug("order cart load failed for %s: %s", session_id, exc)
        cart = None
    if not isinstance(cart, dict):
        return empty()
    try:
        if datetime.now() - datetime.fromisoformat(cart.get("at") or "") > _MAX_AGE:
            return empty()
    except ValueError:
        return empty()
    return {**empty(), **cart}


def save(db: Session, session_id: int, cart: dict) -> None:
    cart["at"] = datetime.now().isoformat(timespec="seconds")
    try:
        db.execute(text("UPDATE chat_sessions SET order_cart = :c WHERE id = :sid"),
                   {"c": json.dumps(cart, ensure_ascii=False), "sid": session_id})
        db.commit()
    except Exception as exc:
        logger.warning("order cart save failed for %s: %s", session_id, exc)
        db.rollback()


def clear(db: Session, session_id: int) -> None:
    try:
        db.execute(text("UPDATE chat_sessions SET order_cart = NULL WHERE id = :sid"), {"sid": session_id})
        db.commit()
    except Exception as exc:
        logger.debug("order cart clear failed for %s: %s", session_id, exc)
        db.rollback()


# ── edits (pure) ──────────────────────────────────────────────────────────────

def skus(cart: dict) -> list[str]:
    out = [cart["sku"]] if cart.get("sku") else []
    out += [a["sku"] for a in cart.get("add_ons") or []]
    out += [i["sku"] for i in cart.get("items") or []]
    return out


def set_main(cart: dict, sku: str, name: str) -> bool:
    """The customer picked a product. Same one → nothing changes (its add-ons
    stay); a different one → a fresh cart, because picking a new product without
    asking to ADD it is a switch (adding goes through add())."""
    if not sku or cart.get("sku") == sku:
        return False
    cart.clear()
    cart.update(empty(), sku=sku, name=name or "")
    return True


def add(cart: dict, sku: str, name: str, qty: Optional[int], combo_skus: set) -> str:
    """Add a product to the order. A combo of the main product joins at its combo
    price (add_ons); anything else is an extra catalogue item (items). Returns
    where it went: "main" | "add_on" | "item"."""
    if not cart.get("sku"):
        set_main(cart, sku, name)
        if qty:
            cart["quantity"] = qty
        return "main"
    if sku == cart["sku"]:
        if qty:
            cart["quantity"] = qty
        return "main"
    cart["removed"] = [s for s in cart.get("removed") or [] if s != sku]
    if sku in combo_skus:
        if sku not in [a["sku"] for a in cart["add_ons"]]:
            cart["add_ons"].append({"sku": sku, "name": name or ""})
        return "add_on"
    for it in cart["items"]:
        if it["sku"] == sku:
            if qty:
                it["quantity"] = qty
            return "item"
    cart["items"].append({"sku": sku, "name": name or "", "quantity": qty or 1})
    return "item"


def set_quantity(cart: dict, qty: int, sku: str = "") -> bool:
    """Quantity for one line — the named one, else the main product."""
    if not qty or not cart.get("sku"):
        return False
    for it in cart.get("items") or []:
        if sku and it["sku"] == sku:
            it["quantity"] = qty
            return True
    cart["quantity"] = qty
    return True


def remove(cart: dict, sku: str) -> bool:
    """Take one line out. Removing the main promotes the next line, so "GPS nahi
    chahiye, sirf cable" keeps the cable — at its own price once its main is gone."""
    if sku not in skus(cart):
        return False
    cart["removed"] = sorted(set(cart.get("removed") or []) | {sku})
    if sku == cart["sku"]:
        rest = [(i["sku"], i["name"], i["quantity"]) for i in cart["items"]] + \
               [(a["sku"], a["name"], 1) for a in cart["add_ons"]]
        removed = cart["removed"]
        cart.clear()
        cart.update(empty(), removed=removed)
        if rest:
            cart.update(sku=rest[0][0], name=rest[0][1], quantity=rest[0][2])
            cart["items"] = [{"sku": s, "name": n, "quantity": q} for s, n, q in rest[1:]]
        return True
    cart["add_ons"] = [a for a in cart["add_ons"] if a["sku"] != sku]
    cart["items"] = [i for i in cart["items"] if i["sku"] != sku]
    return True


def only(cart: dict, sku: str, name: str) -> None:
    """Keep only this product ("only extension cable i want")."""
    keep_qty = next((i["quantity"] for i in cart.get("items") or [] if i["sku"] == sku), None)
    if sku == cart.get("sku"):
        keep_qty = cart.get("quantity")
    gone = [s for s in skus(cart) if s != sku]
    cart.clear()
    cart.update(empty(), sku=sku, name=name or "", quantity=keep_qty or 1, removed=sorted(gone))


def match_line(cart: dict, query: str) -> Optional[dict]:
    """The cart line a customer's words point at ("cable", "the hub"), by name
    words. Unique best overlap only — an ambiguous phrase matches nothing."""
    q = _words(query)
    if not q:
        return None
    lines = ([{"sku": cart["sku"], "name": cart.get("name", "")}] if cart.get("sku") else []) \
        + list(cart.get("add_ons") or []) + list(cart.get("items") or [])
    scored = sorted(((len(q & _words(l["name"])), l) for l in lines), key=lambda x: -x[0])
    if not scored or scored[0][0] == 0 or (len(scored) > 1 and scored[1][0] == scored[0][0]):
        return None
    return scored[0][1]


_STOP = {"the", "a", "an", "and", "with", "for", "of", "only", "sirf", "bas", "ka", "ki", "ke",
         "i", "want", "to", "purchase", "chahiye", "nahi", "nhi", "hata", "do", "remove"}


def _words(value: str) -> set:
    return {w for w in re.sub(r"[^0-9a-z]+", " ", (value or "").lower()).split()
            if w not in _STOP and len(w) > 1}


# ── the order JSON ────────────────────────────────────────────────────────────

def order_fields(cart: dict) -> dict:
    return {
        "sku": cart["sku"],
        "product_name": cart.get("name") or "",
        "quantity": int(cart.get("quantity") or 1),
        "add_ons": [{"sku": a["sku"]} for a in cart.get("add_ons") or []],
        "items": [{"sku": i["sku"], "quantity": int(i.get("quantity") or 1)} for i in cart.get("items") or []],
    }


def fingerprint(cart: dict) -> str:
    f = order_fields(cart)
    return json.dumps([f["sku"], f["quantity"], sorted(a["sku"] for a in f["add_ons"]),
                       sorted((i["sku"], i["quantity"]) for i in f["items"])])


def reconcile(cart: dict, order_data: dict) -> str:
    """Build the order's items from the cart — when the customer confirmed it.

    Returns what happened, for the order log: "cart" (items replaced from the
    cart), "json" (left to the model: no cart, or the customer never saw this
    exact cart in a summary). Customer fields and variant choices are never
    touched — the cart does not hold them."""
    if not cart.get("sku"):
        return "json"
    if cart.get("shown") != fingerprint(cart):
        return "json"
    order_data.update(order_fields(cart))
    return "cart"


# ── what the model and the customer see ───────────────────────────────────────

def priced(cart: dict, db: Session, wholesale: Optional[dict] = None) -> Optional[dict]:
    if not cart.get("sku"):
        return None
    from services.ai_order_service import price_order
    try:
        p = price_order(order_fields(cart), db, wholesale)
    except Exception as exc:
        logger.warning("order cart pricing failed: %s", exc)
        return None
    return None if p.get("error") else p


def lines_text(p: dict, cart: dict) -> str:
    """The customer-facing item block — the same lines billing will create."""
    combos = {a["sku"] for a in cart.get("add_ons") or []}
    out = ["🛒 Order:"]
    for li in p["line_items"]:
        tag = " (combo)" if li.get("sku") in combos else ""
        out.append(f"• {li['name']} × {li['quantity']} — ₹{float(li['total_price']):,.0f}{tag}")
    dc = float(p["delivery_charge"])
    out.append("🚚 Delivery: Free" if dc == 0 else f"🚚 Delivery: ₹{dc:,.0f}")
    out.append(f"💰 Total: ₹{float(p['total_amount']):,.0f} (GST included)")
    return "\n".join(out)


def prompt_block(cart: dict, db: Session, wholesale: Optional[dict] = None) -> str:
    p = priced(cart, db, wholesale)
    if not p:
        return ""
    return (
        "ORDER CART — kept by the system; the ground truth of what this order contains and costs:\n"
        + lines_text(p, cart)
        + "\nUse EXACTLY these items, quantities, prices and this total whenever you list the order or "
          "are asked the total — never add prices up yourself and never drop or swap an item. In the "
          "order JSON put the first line in sku/quantity, combo lines in add_ons and the other products "
          "in items. If the customer changes the order, just acknowledge it — the system updates this cart. "
          "Details they already gave (name, mobile, email, address) stay valid when the items change: never "
          "ask for them again — show the updated summary with these items instead."
    )


_SUMMARY_NAME = re.compile(r"(?im)^\W*(naam|name)\W*:")
_SUMMARY_ADDR = re.compile(r"(?im)(address|pata)\W*:")
_ITEM_LINE = re.compile(
    r"(?i)^\W*(products?|items?|order|qty|quantity|price|total|amount|delivery|subtotal|combo|add-?ons?)\b"
    r"|×|\bx\s?\d+\b|₹"
)


def looks_like_summary(reply: str) -> bool:
    return bool(_SUMMARY_NAME.search(reply or "") and _SUMMARY_ADDR.search(reply or ""))


# A summary line whose value is a stand-in, not data: "Naam: [Aapka naam]",
# "Email: …", "Address:" with nothing after it.
_PLACEHOLDER_LINE = re.compile(
    r"(?im)^[\W_]*(naam|name|mobile|phone|email|address|pata)[\W_]*?:[\s*_]*(\[[^\]]*\]|…|\.{3})?[\s*_.,]*$"
)
_FIELD = {"naam": "name", "name": "name", "mobile": "mobile", "phone": "mobile",
          "email": "email", "address": "address", "pata": "address"}


def missing_fields(reply: str) -> list[str]:
    """Fields a summary shows as placeholders — the model asking for details by
    dressing the question up as a confirmation. Live replay: "Naam: [Aapka
    naam]" went out for the customer to "confirm" even with the prompt forbidding it."""
    seen: list[str] = []
    for m in _PLACEHOLDER_LINE.finditer(reply or ""):
        f = _FIELD[m.group(1).lower()]
        if f not in seen:
            seen.append(f)
    return seen


_ASK = {
    "hi": ("Order place karne ke liye bas ye bata dijiye: {} 🙏",
           {"name": "aapka naam", "mobile": "mobile number", "email": "email",
            "address": "poora address (pincode ke saath)"}),
    "en": ("To place your order, please share your {} 🙏",
           {"name": "name", "mobile": "mobile number", "email": "email",
            "address": "full address with pincode"}),
}


def ask_missing(fields: list[str], language: str) -> str:
    template, names = _ASK["en" if (language or "en").lower() == "en" else "hi"]
    return template.format(", ".join(names[f] for f in fields))


def rewrite_summary(reply: str, block: str) -> Optional[str]:
    """Swap the model's own item/price lines in an order summary for the cart's.
    The customer's details (name, address…) and the closing question stay.

    None when it can't be done safely — a one-line summary that mixes details and
    items would lose the details with the items, so it is left as the model wrote
    it (and the order then follows the model's JSON, as before)."""
    kept = [l for l in reply.splitlines() if not _ITEM_LINE.search(l)]
    if not looks_like_summary("\n".join(kept)):
        return None
    ask = max((i for i, l in enumerate(kept) if "?" in l), default=None)
    last_detail = max(i for i, l in enumerate(kept) if _SUMMARY_NAME.search(l) or _SUMMARY_ADDR.search(l))
    if ask is None or ask < last_detail:   # the only question is the opener → items go last
        return "\n".join(kept).strip() + "\n\n" + block
    return "\n".join(kept[:ask]).rstrip() + "\n\n" + block + "\n\n" + "\n".join(kept[ask:]).strip()
