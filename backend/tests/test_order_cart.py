"""
tests/test_order_cart.py
────────────────────────
The order cart (services/order_cart.py) and the routing helpers around it, on the
exact turns of live chat 916392831290 that went wrong:

  - a combo add-on accepted by pasting its line must ADD to the order, not swap
    the GPS receiver out for the cable;
  - "only extension cable i want" must leave just the cable (at its own price);
  - the summary the customer agrees to carries the cart's lines, and the order is
    built from the cart ONLY when that exact cart was shown.

No DB, no LLM. Run:  backend$ venv/bin/python tests/test_order_cart.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import order_cart as oc  # noqa: E402
from services.chat_service import _is_exact_catalogue_name, _names_variant_option  # noqa: E402
from services.menu_service import build_confirm_menu, parse_menu_choice  # noqa: E402

GPS, CABLE, HUB, MANTRA = "10-13-85269190-101", "12-51-8544-104", "12-56-84718000-135", "21-37-84716050-43"
COMBOS = {CABLE, HUB}

# ── cart edits ────────────────────────────────────────────────────────────────
cart = oc.empty()
assert oc.set_main(cart, GPS, "Evolute Geosync-A1/B1 GNSS GPS Receiver")
assert oc.add(cart, CABLE, "USB Extension Cable 5 Meter", None, COMBOS) == "add_on"
assert cart["sku"] == GPS, "accepting an add-on must never replace the main product"
assert oc.add(cart, MANTRA, "Mantra L1", 2, COMBOS) == "item"
assert oc.skus(cart) == [GPS, CABLE, MANTRA]
assert not oc.set_main(cart, GPS, "Evolute"), "re-picking the main keeps its add-ons"
assert oc.skus(cart) == [GPS, CABLE, MANTRA]

line = oc.match_line(cart, "extension cable")
assert line and line["sku"] == CABLE, line
assert oc.match_line(cart, "ok") is None

oc.only(cart, CABLE, "USB Extension Cable 5 Meter")
assert oc.order_fields(cart) == {"sku": CABLE, "product_name": "USB Extension Cable 5 Meter",
                                 "quantity": 1, "variants": [], "add_ons": [], "items": []}
assert set(cart["removed"]) == {GPS, MANTRA}

cart = oc.empty()
oc.set_main(cart, GPS, "GPS")
oc.add(cart, CABLE, "Cable", None, COMBOS)
oc.add(cart, MANTRA, "Mantra", 3, COMBOS)
oc.remove(cart, GPS)          # main goes → next line is promoted, add-on loses its combo price
assert cart["sku"] == MANTRA and cart["quantity"] == 3 and cart["add_ons"] == [], cart
assert [i["sku"] for i in cart["items"]] == [CABLE]
assert oc.set_quantity(cart, 5) and cart["quantity"] == 5

# ── reconcile: the order is what the customer confirmed ─────────────────────────
cart = oc.empty()
oc.set_main(cart, GPS, "GPS")
oc.add(cart, CABLE, "Cable", None, COMBOS)
model_json = {"name": "Vijay", "sku": CABLE, "quantity": 1, "add_ons": [], "items": [], "variant_group": "x"}
assert oc.reconcile(cart, dict(model_json)) == "json", "a cart never shown must not override the model"
cart["shown"] = oc.fingerprint(cart)
order = dict(model_json)
assert oc.reconcile(cart, order) == "cart"
assert order["sku"] == GPS and order["add_ons"] == [{"sku": CABLE}] and order["name"] == "Vijay"
assert order["variant_group"] == "x", "variant choices are the model's, never touched"
oc.add(cart, HUB, "Hub", None, COMBOS)    # changed after the summary → the model's JSON stands again
assert oc.reconcile(cart, dict(model_json)) == "json"

# ── the summary the customer sees ───────────────────────────────────────────────
summary = ("Aapka order isi details par bhej dun?\n\nNaam: Vijay Kumar Shukla\nMobile: 9453239121\n"
           "Address: Jhilahi bazar, Mankapur, Gonda, Uttar Pradesh, 271302\n"
           "Product: Evolute Geosync-A1/B1 GNSS GPS Receiver × 1\nUSB Extension Cable 5 Meter × 1\n"
           "Total: ₹3,251\n\nSahi hai ya kuch change karna hai?")
assert oc.looks_like_summary(summary)
out = oc.rewrite_summary(summary, "🛒 Order:\n• CART LINE")
assert "CART LINE" in out and "Product:" not in out and "₹3,251" not in out, out
assert "Naam: Vijay Kumar Shukla" in out and "Address: Jhilahi" in out
assert out.rstrip().endswith("Sahi hai ya kuch change karna hai?"), out
# Replay: the only "?" was the opener → the cart lines go after the details, not above them.
opener_only = "\nAapka order isi details par bhej dun?\n*Name:* A\n*Address:* B\nProduct: X × 1"
out = oc.rewrite_summary(opener_only, "BLOCK")
assert out.startswith("Aapka order") and out.endswith("BLOCK") and "*Address:* B" in out, out
one_line = "Naam: X, Address: Y, Product: Z × 1. Sahi hai?"
assert oc.rewrite_summary(one_line, "B") is None, "a one-line summary would lose the details"

# A "summary" of placeholders (live replay) is a request for details, not a confirmation.
fake = ("Aapka order isi details par bhej dun?\n\n**Naam:** [Aapka naam]\n**Mobile:** [Aapka mobile number]\n"
        "**Email:** replay@example.com\n**Address:** …\n\nSahi hai?")
assert oc.missing_fields(fake) == ["name", "mobile", "address"], oc.missing_fields(fake)
assert oc.missing_fields(summary) == []
assert "aapka naam" in oc.ask_missing(["name", "address"], "hi")
assert oc.ask_missing(["email"], "en").startswith("To place your order")

from services.ai_service import _sanitize_customer_reply  # noqa: E402
assert _sanitize_customer_reply("**Naam:** Vijay") == "*Naam:* Vijay"

# ── variants are billed; add-ons are settled before the summary ─────────────────
RD = [{"name": "RD Service", "options": ["1 Year", "2 Year", "3 Year"],
       "prices": {"1 Year": 0.0, "2 Year": 472.0, "3 Year": 708.0}},
      {"name": "Bank", "options": ["SBI", "BOB"], "prices": None}]
assert oc.match_variant(RD, "3 Year") == ("RD Service", "3 Year")
assert oc.match_variant(RD, "3 year wala") == ("RD Service", "3 Year")
assert oc.match_variant(RD, "sbi") == ("Bank", "SBI")
assert oc.match_variant(RD, "year") is None, "ambiguous → nothing"
cart = oc.empty(); oc.set_main(cart, MANTRA, "Mantra L1")
before = oc.fingerprint(cart)
oc.set_variant(cart, "RD Service", "3 Year")
assert oc.order_fields(cart)["variants"] == [{"group": "RD Service", "option": "3 Year"}]
assert oc.fingerprint(cart) != before, "a variant change must invalidate a shown summary"
addons = {"variants": RD, "combos": [{"sku": CABLE, "name": "USB Extension Cable 5 Meter", "combo_price": 300.0}]}
q = oc.addon_question(addons, "hi")
assert "3 Year (+₹708)" in q and "SBI" in q and "combo ₹300" in q and "nahi" in q, q
assert oc.mentions_addons("RD Service ka 3 saal wala chahiye?", addons)
assert not oc.mentions_addons("Aapka naam kya hai?", addons)
kept = oc.strip_addon_lines("*Address:* near SBI, Bank Road\nUSB Extension Cable 5 Meter bhi lenge?\nSahi hai?", addons)
assert "Bank Road" in kept and "USB Extension" not in kept, kept

import services.ai_order_service as aos  # noqa: E402
_real = (aos._fetch_product_by_sku, aos.get_product_addons)
aos._fetch_product_by_sku = lambda sku, db: {"product_id": 1, "name": "Mantra L1", "price": 2361,
                                             "sale_price": 2361, "delivery_cost": 90}
aos.get_product_addons = lambda sku, db: {"variants": RD, "combos": []}
try:
    p = aos.price_order({"sku": MANTRA, "variants": [{"group": "RD Service", "option": "3 Year"},
                                                     {"group": "Bank", "option": "SBI"}]}, None)
    assert float(p["total_amount"]) == 2361 + 708 + 90, p["total_amount"]
    assert p["variant_note"] == "RD Service: 3 Year; Bank: SBI", p["variant_note"]
    legacy = aos.price_order({"sku": MANTRA, "variant_group": "RD Service", "variant_option": "2 Year"}, None)
    assert float(legacy["total_amount"]) == 2361 + 472 + 90
finally:
    aos._fetch_product_by_sku, aos.get_product_addons = _real

# The confirmed summary is what gets placed.
d = oc.details_from_summary("Aapka order isi details par bhej dun?\n*Name:* Vijay Kumar\n*Mobile Number:* same number\n"
                            "*Email ID:* v@x.com\n*Delivery Address:* Jhilahi bazar, Gonda, UP 271302\n🛒 Order:\nSahi hai?")
assert d == {"name": "Vijay Kumar", "mobile": "same number", "email": "v@x.com",
             "address": "Jhilahi bazar, Gonda, UP 271302", "pincode": "271302"}, d

# ── routing helpers ─────────────────────────────────────────────────────────────
name = "Evolute Geosync-A1/B1 GNSS GPS Receiver"
assert _is_exact_catalogue_name("Evolute Geosync-A1/B1 GNSS GPS Receiver", name)
assert _is_exact_catalogue_name("*Evolute Geosync-A1/B1 GNSS GPS Receiver* chahiye", name)
assert not _is_exact_catalogue_name("evolute gps", name)

variants = [{"name": "Bank", "options": ["SBI", "BOB"]},
            {"name": "RD Service", "options": ["1 Year", "2 Year", "3 Year"]}]
assert _names_variant_option("SBI", "SBI wala chahiye", variants)
assert _names_variant_option("", "3 year wala", variants)
assert not _names_variant_option("Mantra L1", "Mantra L1 SBI ke liye", variants)
assert not _names_variant_option("", "price kya hai", variants)

# ── a typed "Yes" answers the Yes/No menu ───────────────────────────────────────
_, meta = build_confirm_menu("Do you mean X?", "en", extra_meta={"sku": GPS})
assert parse_menu_choice("Yes", meta)["_key"] == "1"
assert parse_menu_choice("haan", meta)["_key"] == "1"
assert parse_menu_choice("nahi", meta)["_key"] == "2"
assert parse_menu_choice("Yes modal price kya hai", meta) is None

print("ok")

# ── a reaction on the summary reaches the judge (it used to be dropped: 48 in 30 days) ──
import routes.webhook as _wh  # noqa: E402
_r = {"entry": [{"changes": [{"value": {"contacts": [{"profile": {"name": "V"}}], "messages": [
    {"from": "916392831290", "id": "wamid.R", "type": "reaction",
     "reaction": {"message_id": "wamid.S", "emoji": "👍"}}]}}]}]}
assert _wh.extract_incoming_reaction(_r) == {"phone": "916392831290", "emoji": "👍", "reacted_wa_id": "wamid.S",
                                             "wa_message_id": "wamid.R", "contact_name": "V"}
assert _wh.extract_incoming_message(_r) is None
print("reactions ok")

# ── a returning customer's one-message order becomes the cart (Necola, 23 Oct) ──
import asyncio  # noqa: E402
import services.chat_service as _cs  # noqa: E402
_cat = {"dash antenna": {"sku": "ANT", "name": "DaSh Antenna"}, "marfo l1": {"sku": "MOR", "name": "Morpho L1"}}


async def _fake_resolve(q, fuzzy=False):
    assert fuzzy
    return _cat.get(q)
_cs._resolve_catalogue_product = _fake_resolve
_c, _missing = asyncio.run(_cs._direct_order_cart([{"product": "dash antenna", "quantity": 4}]))
assert (_c["sku"], _c["quantity"], _c["items"], _missing) == ("ANT", 4, [], [])
_c, _missing = asyncio.run(_cs._direct_order_cart([{"product": "dash antenna", "quantity": 50},
                                                   {"product": "marfo l1", "quantity": None}]))
assert _c["quantity"] == 50 and _c["items"] == [{"sku": "MOR", "name": "Morpho L1", "quantity": 1}]
assert _missing == ["Morpho L1"]
assert asyncio.run(_cs._direct_order_cart([{"product": "unknown thing", "quantity": 2}])) is None
print("direct order ok")

# ── the cart overrides the JSON only when the LAST bot message was its summary ──
# Live 4 Nov (TASPA): the cart (L1 ×3) was summarised, the customer restated
# "L1 ×1, Iris ×2", the model's own summary followed — and "1" placed L1 ×3.
class _Row:
    def __init__(self, row): self._row = row
    def first(self): return self._row


class _DB:
    def __init__(self, row): self._row = row
    def execute(self, *_a, **_k): return _Row(self._row)


assert _cs._last_cart_summary(_DB(("🛒 L1 ×3", '{"cart_summary": ["21-37-84716050-43"]}')), 1) == "🛒 L1 ×3"
assert _cs._last_cart_summary(_DB(("L1 ×1, Iris ×2  1️⃣ Haan", '{"ai_cost": 0.003}')), 1) == ""
assert _cs._last_cart_summary(_DB(None), 1) == ""
print("cart override gate ok")
