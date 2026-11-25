"""Admin WhatsApp order: trigger + the server-side checks on the LLM's reading.
Run: venv/bin/python tests/test_admin_order.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from services.admin_order_service import check_items, customer_order_text, is_admin_order, split_lines

CAT = {"M1": "Morpho L1", "M2": "Mantra L1"}
LINES = ["Morpho L1  50pcs", "Mantra L1 50pcs"]

assert is_admin_order("Order\nGrace Infoline\nMorpho L1 50pcs\nCredit")
assert not is_admin_order("Order: 00112#08163, UTR: 123, Amount: 500")
assert not is_admin_order("order\nhi")

ok = {"items": [{"line": 1, "sku": "M1", "quantity": 50}, {"line": 2, "sku": "M2", "quantity": 50}]}
items, errs = check_items(ok, LINES, CAT)
assert [i["quantity"] for i in items] == [50, 50] and not errs

# "L1" carries a 1 — it must not let a misread 50 → 1 through.
_, errs = check_items({"items": [{"line": 1, "sku": "M1", "quantity": 1}]}, LINES[:1], CAT)
assert errs
# Invented SKU, missing line.
_, errs = check_items({"items": [{"line": 1, "sku": "XX", "quantity": 50}]}, LINES, CAT)
assert len(errs) == 2
# Customer format: tabbed ID line, a Remarks line kept out of the items.
MSG = ("Order\n02932#\tBhubneshwar ABS Systems\n3 Pcs Raivens GPS 8.0 USB Receiver\n"
       "1 Pcs DaSh Antenna\nRemarks - 1 SBI 2 MPGB\nPayment# Credit")
assert is_admin_order(MSG)
cust, its, pay, rem = split_lines(MSG)
assert cust.startswith("02932#") and len(its) == 2 and pay == "Payment# Credit" and rem == "1 SBI 2 MPGB"
_, errs = check_items({"items": [{"line": 1, "sku": "M1", "quantity": 3}]}, its[:1], CAT)
assert not errs

# Customer forgot the "Order" line (9711815991, 2026-11-24): still an order.
BARE = ("02932#\tBhubneshwar ABS Systems\n4 Pcs Raivens GPS 8.0 USB Receiver without antenna\n"
        "Remarks - 4-SBI,\nPayment# Credit")
fixed = customer_order_text(BARE)
assert fixed and is_admin_order(fixed) and split_lines(fixed)[0].startswith("02932#")
assert customer_order_text(MSG) == MSG
assert customer_order_text("new order hai") is None
assert customer_order_text("02932# hi\nprice?\nthanks") is None
# "without antenna" must not book the "with Antenna" SKU.
GPS = {"70": "Raivens GPS 8.0 USB Receiver with Antenna",
       "109": "Raivens GPS 8.0 USB Receiver for Bank CSP, Aadhaar & Banking Geo-Tagging"}
line = ["4 Pcs Raivens GPS 8.0 USB Receiver without antenna"]
_, errs = check_items({"items": [{"line": 1, "sku": "70", "quantity": 4}]}, line, GPS)
assert errs and "without antenna" in errs[0]
_, errs = check_items({"items": [{"line": 1, "sku": "109", "quantity": 4}]}, line, GPS)
assert not errs
print("ok")
