"""Admin WhatsApp serial entry: parsing, model agreement, multi-model blocks.
The production SQL runs on in-memory SQLite. Cases are the ones the admin
number actually sent in Nov 2026.
Run: venv/bin/python tests/test_admin_serial.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from services.admin_serial_service import Models, is_serial_entry, parse, place_serial_entry

MSG = "Serial Entry\nPramod - customer\nOut - DB value 2\nMorpho_L1 - Item Model\nprice\n2551I018377\n2551I018052\n2551I018377"
assert is_serial_entry(MSG)
assert not is_serial_entry("Order\nGrace\nMorpho L1 5pcs\nCredit")
p = parse(MSG)
assert p == {"vendor": "Pramod", "in_out": 2, "blocks": [{"model": "Morpho_L1", "price": None,
             "serials": ["2551I018377", "2551I018052"]}]}, p
assert parse(MSG.replace("\nprice\n", "\nPrice: 2,600\n"))["blocks"][0]["price"] == 2600
assert parse(MSG.replace("\nprice\n", "\n₹2600/-\n"))["blocks"][0]["price"] == 2600
assert parse(MSG.replace("\nprice\n", "\n"))["blocks"][0]["serials"][0] == "2551I018377"   # no price line
assert parse(MSG.replace("Out - DB value 2", "In"))["in_out"] == 1
assert "error" in parse(MSG.replace("Out - DB value 2", "Sideways"))
# 16 Nov: a bare number is a serial, never a price (7987263 was saved as ₹79,87,263)
p = parse("SERIAL ENTRY\nPRAMOD\nOUT\nMIS100V2\n7987263\n7991872")
assert p["blocks"][0] == {"model": "MIS100V2", "price": None, "serials": ["7987263", "7991872"]}, p

# ── against the DB ───────────────────────────────────────────────────────────
db = sessionmaker(bind=create_engine("sqlite://"))()
db.execute(text("CREATE TABLE device_transaction (auto_id INTEGER PRIMARY KEY, device_srno TEXT, model_name TEXT, "
                "sku_id TEXT, order_id TEXT, in_out INT, create_date DATE, price REAL, remarks TEXT, vendor TEXT)"))
db.execute(text("CREATE TABLE products (product_id INT, name TEXT, sku_id TEXT, zoho_sku TEXT)"))
for pid, name, sku in [(43, "Mantra L1 MFS110 Biometric Fingerprint Scanner with RD Service", "21-37-84716050-43"),
                       (90, "Mantra MARC11-L1 Slick Capacitive Fingerprint Scanner", "21-37-84716050-90"),
                       (40, "Morpho L1 MSO 1300 E3 IDEMIA Biometric Fingerprint Scanner", "21-37-84716050-40"),
                       (173, "Morpho L0 MSO1300 E3 USB Fingerprint Scanner", "21-36-84716090-173"),
                       (51, "Startek L1 FM220U Access Biometric Fingerprint Scanner", "21-37-84716050-51")]:
    db.execute(text("INSERT INTO products VALUES (:i, :n, :s, :s)"), {"i": pid, "n": name, "s": sku})
stock = {"MFS110_L1": ["11201911", "11201897", "11202085"], "Morpho_L1": ["2551I018433", "2551I018282"],
         "MORPHO_L0": ["1612I084736"], "MANTRA_MARC11": ["M11"], "FM220U_L1": ["M260785276"], "MIS100V2": ["7987263"]}
for model, serials in stock.items():
    for s in serials:
        db.execute(text("INSERT INTO device_transaction (device_srno, model_name, in_out, create_date) "
                        "VALUES (:s, :m, 1, '2026-10-01')"), {"s": s, "m": model})
db.commit()
out = lambda s: db.execute(text("SELECT model_name, price FROM device_transaction WHERE device_srno = :s AND in_out = 2"),
                           {"s": s}).fetchall()

# the spellings that were refused on live now agree with the serial's stock-in model
for typed in ("Mantra L1", "Mantra MFS110 L1", "MFS110", "mfs110-l1", "21-37-84716050-43"):
    assert Models.agrees(Models(list(stock), [dict(r._mapping) for r in db.execute(text("SELECT * FROM products"))]),
                         typed, "MFS110_L1"), typed
m = Models(list(stock), [dict(r._mapping) for r in db.execute(text("SELECT * FROM products"))])
assert not m.agrees("Morpho L1", "MORPHO_L0") and not m.agrees("Mantra L1", "FM220U_L1") and not m.agrees("Morpho L1", "MFS110_L1")
assert m.candidates("Mantra L1") == ["MFS110_L1", "MANTRA_MARC11"]   # ambiguous for an In
assert m.candidates("11201911") == [] and m.candidates("2551I018433") == []   # serials never read as models

# 2 Nov: two models in one message (blank line between), mixed spellings — both saved
r = place_serial_entry(db, "Serial Entry\nPramod\nout\nMorpho L1\n2551I018433\n2551I018282\n\nMantra MFS110 L1\nprice 1950\n11201911\n11201897")
assert r.startswith("✅ 4 serial(s) OUT to Pramod") and "MFS110_L1 @ ₹1,950" in r, r
assert out("2551I018433") == [("Morpho_L1", None)] and out("11201911") == [("MFS110_L1", 1950)]
# the same works without the blank line
r = place_serial_entry(db, "Serial Entry\nPramod\nOut\nMorpho L0\n1612I084736\nMantra L1\n11202085")
assert r.startswith("✅ 2 serial(s)"), r
assert out("1612I084736") == [("MORPHO_L0", None)] and out("11202085") == [("MFS110_L1", None)]
# 16 Nov: bare 7-digit serial is a serial
r = place_serial_entry(db, "SERIAL ENTRY\nPRAMOD\nOUT\nMIS100V2\n7987263")
assert r.startswith("✅ 1 serial(s)") and out("7987263") == [("MIS100V2", None)], r
# a serial under the wrong model refuses the whole entry; nothing is written
r = place_serial_entry(db, "Serial Entry\nPramod\nOut\nMantra L1\nM260785276\nM11")
assert "M260785276: stocked in as FM220U_L1" in r and "NOT saved" in r and out("M11") == [], r
r = place_serial_entry(db, "Serial Entry\nPramod\nOut\nMorpho L1\n2551I018433")
assert "already out" in r, r
r = place_serial_entry(db, "Serial Entry\nPramod\nOut\nMorpho L1\nNOPE123")
assert "never stocked in" in r, r
# In: the model must be one stocked code
r = place_serial_entry(db, "Serial Entry\nFia\nIn\nMantra L1\nNEW1")
assert "isn't one stocked model" in r and "MFS110_L1" in r, r
r = place_serial_entry(db, "Serial Entry\nFia\nIn\nMantra MFS110 L1\nprice 1900\nNEW1\nNEW2")
assert r.startswith("✅ 2 serial(s) IN from Fia\nMFS110_L1 @ ₹1,900"), r
r = place_serial_entry(db, "Serial Entry\nFia\nIn\nMFS110_L1\n11201897")
assert r.startswith("✅ 1 serial(s) IN"), r   # 11201897 went out above, so it can come back in
print("ok")
