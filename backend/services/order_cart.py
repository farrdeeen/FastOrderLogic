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
    return {"sku": "", "name": "", "quantity": 1, "variants": {}, "add_ons": [], "items": [],
            "removed": [], "shown": "", "addons_offered": False}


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


def match_variant(variants: list, choice: str) -> Optional[tuple]:
    """(group, option) the customer's words pick out of a product's variant
    groups — exact option name first, else the one option whose words contain
    all of theirs. None when nothing (or more than one option) fits."""
    want = (choice or "").strip().lower()
    if not want:
        return None
    for g in variants or []:
        for o in g.get("options") or []:
            if str(o).strip().lower() == want:
                return g.get("name"), str(o)
    tok = lambda v: set(re.findall(r"[0-9a-z]+", v.lower())) - _VARIANT_FILLER
    w = tok(want)
    hits = [(g.get("name"), str(o)) for g in variants or [] for o in g.get("options") or []
            if w and w <= tok(str(o))]
    return hits[0] if len(hits) == 1 else None


_VARIANT_FILLER = {"wala", "wali", "vala", "vali", "chahiye", "chaiye", "ka", "ki", "ke", "option",
                   "variant", "lena", "hai", "h", "le", "lo", "do", "dena"}


def set_variant(cart: dict, group: str, option: str) -> None:
    cart.setdefault("variants", {})[group] = option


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
    keep_variants = {}
    if sku == cart.get("sku"):
        keep_qty, keep_variants = cart.get("quantity"), cart.get("variants") or {}
    gone = [s for s in skus(cart) if s != sku]
    offered = cart.get("addons_offered", False)
    cart.clear()
    cart.update(empty(), sku=sku, name=name or "", quantity=keep_qty or 1, removed=sorted(gone),
                variants=keep_variants, addons_offered=offered)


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
        "variants": [{"group": g, "option": o} for g, o in sorted((cart.get("variants") or {}).items())],
        "add_ons": [{"sku": a["sku"]} for a in cart.get("add_ons") or []],
        "items": [{"sku": i["sku"], "quantity": int(i.get("quantity") or 1)} for i in cart.get("items") or []],
    }


def fingerprint(cart: dict) -> str:
    f = order_fields(cart)
    return json.dumps([f["sku"], f["quantity"], f["variants"], sorted(a["sku"] for a in f["add_ons"]),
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
    for n, li in enumerate(p["line_items"]):
        tag = " (combo)" if li.get("sku") in combos else ""
        if n == 0 and p.get("variant_note"):
            tag = f" ({p['variant_note']})"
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
          "ask for them again — show the updated summary with these items instead. Settle add-ons and "
          "variant options BEFORE the order summary: once the summary is shown, the customer's yes places "
          "the order at once, so never ask anything else in or after it."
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


# ── add-ons are settled BEFORE the summary ────────────────────────────────────

def mentions_addons(reply: str, addons: dict) -> bool:
    """The reply already put this product's add-ons / variant options to the customer."""
    low = (reply or "").lower()
    names = [c["name"] for c in addons.get("combos") or []] + \
            [str(g.get("name") or "") for g in addons.get("variants") or []]
    return any(n and n.lower() in low for n in names)


def addon_question(addons: dict, language: str) -> str:
    """Offer every add-on and variant option in one message, before the summary —
    so a "haan" to the summary can place the order with nothing left open."""
    hi = (language or "en").lower() != "en"
    lines = ["Order confirm karne se pehle — isme ye options bhi hain:" if hi
             else "Before I confirm your order — this product has these options:"]
    for g in addons.get("variants") or []:
        prices = g.get("prices") or {}
        opts = ", ".join(f"{o} (+₹{prices[o]:,.0f})" if prices.get(o) else str(o) for o in g.get("options") or [])
        lines.append(f"• {g.get('name')}: {opts}")
    for c in addons.get("combos") or []:
        lines.append(f"• {c['name']} — combo ₹{c['combo_price']:,.0f}")
    lines.append("Inme se kuch chahiye? Nahi chahiye to 'nahi' likh dijiye 🙏" if hi
                 else "Would you like any of these? Reply 'no' if not 🙏")
    return "\n".join(lines)


def strip_addon_lines(reply: str, addons: dict) -> str:
    """Drop any line of a summary that brings an add-on up again (a question the
    customer's "haan" would otherwise silently answer). Detail lines stay even if
    they happen to contain an add-on word ("Address: near SBI Bank")."""
    detail = re.compile(rf"(?i)^[\W_]*(?:{'|'.join(_DETAIL.values())})[\W_]*?:")
    return "\n".join(l for l in reply.splitlines() if detail.match(l) or not mentions_addons(l, addons))


# ── the confirmed summary → order details ─────────────────────────────────────

_DETAIL = {
    "name": r"(?:full\s+|customer\s+)?(?:naam|name)",
    "mobile": r"(?:mobile|phone|contact)(?:\s*(?:no\.?|number))?|number",
    "email": r"e-?mail(?:\s*id)?",
    "address": r"(?:delivery\s+|shipping\s+)?(?:address|pata)",
    "gst_number": r"(?:gstin|gst)(?:\s*(?:no\.?|number))?",
    "business_name": r"(?:firm|business|company)(?:\s+name)?",
}


def details_from_summary(summary: str) -> dict:
    """Name, mobile, email, address, pincode exactly as the summary the customer
    just agreed to shows them — what they confirmed is what gets placed."""
    out = {}
    for field, labels in _DETAIL.items():
        m = re.search(rf"(?im)^[\W_]*(?:{labels})[\W_]*?:[\s*_]*(.+?)[\s*_]*$", summary or "")
        if m:
            out[field] = m.group(1).strip().strip("*").strip()
    pin = re.findall(r"\b(\d{6})\b", out.get("address") or "") or re.findall(r"\b(\d{6})\b", summary or "")
    if pin:
        out["pincode"] = pin[-1]
    return out
