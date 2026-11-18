"""Zoho estimate → review-grid unit rates. Run: venv/bin/python tests/test_bulk_estimate_rates.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from services.bulk_order_service import estimate_unit_rates

PRODUCTS = [{"product_id": 118, "name": "MIS100V2 IRIS", "zoho_sku": "24-40-84716050-52"},
            {"product_id": 7, "name": "DaSh Antenna", "zoho_sku": None}]
# Ex-GST estimate taken as-is; name fallback; unknown line reported.
rates, unmatched = estimate_unit_rates({"is_inclusive_tax": False, "line_items": [
    {"sku": "24-40-84716050-52", "name": "x", "rate": 2125, "tax_percentage": 18},
    {"sku": "", "name": "dash antenna ", "rate": 100, "tax_percentage": 18},
    {"sku": "zz", "name": "Freight", "rate": 50}]}, PRODUCTS)
assert rates == {118: 2125.0, 7: 100.0} and unmatched == ["Freight"], (rates, unmatched)
# Inclusive estimate: GST taken out (2507.50 / 1.18 = 2125).
rates, _ = estimate_unit_rates({"is_inclusive_tax": True, "line_items": [
    {"sku": "24-40-84716050-52", "rate": 2507.5, "tax_percentage": 18}]}, PRODUCTS)
assert rates == {118: 2125.0}
print("ok")
