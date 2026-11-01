"""Admin WhatsApp serial entry: trigger + message parsing.
Run: venv/bin/python tests/test_admin_serial.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from services.admin_serial_service import is_serial_entry, parse

MSG = "Serial Entry\nPramod - customer\nOut - DB value 2\nMorpho_L1 - Item Model\nprice\n2551I018377\n2551I018052\n2551I018377"
assert is_serial_entry(MSG)
assert not is_serial_entry("Order\nGrace\nMorpho L1 5pcs\nCredit")
p = parse(MSG)
assert p == {"vendor": "Pramod", "in_out": 2, "model": "Morpho_L1", "price": None,
             "serials": ["2551I018377", "2551I018052"]}, p
assert parse(MSG.replace("\nprice\n", "\nPrice: 2,600\n"))["price"] == 2600
assert parse(MSG.replace("\nprice\n", "\n"))["serials"][0] == "2551I018377"   # no price line
assert parse(MSG.replace("Out - DB value 2", "In"))["in_out"] == 1
assert "error" in parse(MSG.replace("Out - DB value 2", "Sideways"))
print("ok")
