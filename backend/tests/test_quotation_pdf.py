"""Quotation PDF: blank client fields stay off, a bundled add-on is priced into
its line, items group by category in first-seen order, shipping is a terms
sentence only when set, and the store's double-encoded variants JSON unwraps.
Plain script: venv/bin/python tests/test_quotation_pdf.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from routes.quotation import _json_list
from services.quotation_pdf import client_lines, heading, grouped_items, render_quotation, set_price, shipping_text

assert client_lines({"name": "JC Ventures", "phone": "  ", "email": None, "gstin": "23AAE"}) == [
    (None, "JC Ventures"), ("GSTIN", "23AAE")]
assert client_lines({}) == [] and client_lines(None) == []

gps = {"name": "GPS & Antenna <8.0>", "category": "GPS Device", "qty": 2, "unit_price": 2891, "image_url": "",
       "variants": [{"name": "Bank", "option": "SBI"}], "specs": [["Model", "GPS 8.0"]],
       "addons": [{"name": "DaSh Antenna", "unit_price": 550, "image_url": ""}]}
morpho = {"name": "Morpho L1", "category": "Biometric Fingerprint Scanner", "qty": 1, "unit_price": 2661}
mantra = {"name": "Mantra L1", "category": "Biometric Fingerprint Scanner", "qty": 1, "unit_price": 2500}
lamp = {"name": "UV Lamp", "qty": 1, "unit_price": 821}
assert set_price(gps) == 2891 + 550 and set_price(lamp) == 821

quote = {"subject": "SBI Kit", "client": {}, "items": [morpho, gps, mantra, lamp]}
assert [(c, [n for n, _ in rows]) for c, rows in grouped_items(quote)] == [
    ("Biometric Fingerprint Scanner", [1, 2]), ("GPS Device", [3]), ("Other", [4])]

assert shipping_text(quote) == "" and shipping_text({"shipping": {"mode": "", "charge": 5}}) == ""
assert "per set" in shipping_text({"shipping": {"mode": "per_set", "charge": 500}})
assert "single address via Courier" in shipping_text({"shipping": {"mode": "single", "charge": 500, "method": "Courier"}})
for mode in ("", "single", "per_set"):
    assert render_quotation({**quote, "shipping": {"mode": mode, "charge": 1}})[:5] == b"%PDF-"

assert _json_list('"[{\\"name\\": \\"Bank\\", \\"options\\": [\\"SBI\\"]}]"') == [{"name": "Bank", "options": ["SBI"]}]
assert _json_list('"[]"') == [] and _json_list(None) == [] and _json_list("not json") == []
assert heading({}) == "Quotation" and heading({"heading": "  Price   List "}) == "Price List"
assert render_quotation({**quote, "heading": "Proforma Invoice"})[:5] == b"%PDF-"
print("ok")
