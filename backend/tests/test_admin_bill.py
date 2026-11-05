"""Admin WhatsApp vendor bills: card round-trip, matching, aliases.
No network: Zoho lists are put in the module cache, the LLM is stubbed, and the
alias SQL runs on in-memory SQLite.
Run: venv/bin/python tests/test_admin_bill.py"""
import asyncio, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from services import admin_bill_service as b

now = time.time()
FIXTURE = {}
b._cached = lambda name, fetch, force=False: FIXTURE[name][1]   # a forced refresh must not reach Zoho
b._cache = FIXTURE
FIXTURE.update({
    "vendors": (now, [{"contact_id": "V1", "contact_name": "Fia Technology Services Pvt. Ltd.", "gst_no": "06AABCF9386L1Z2"},
                      {"contact_id": "V2", "contact_name": "Proedge Solutions", "gst_no": "07AMDPA2746G1ZG"}]),
    "items": (now, [{"item_id": "I1", "name": "Mantra L1 MFS110", "purchase_rate": 1850},
                    {"item_id": "I2", "name": "Idemia MSO1300E3RD-L1", "purchase_rate": 2400}]),
    "taxes": (now, [{"tax_id": "T1", "tax_name": "IGST18"}, {"tax_id": "T2", "tax_name": "GST18"}]),
})
b.find_duplicate = lambda vid, num, *a: {"bill_number": num, "date": "2026-10-31", "total": "646404"} if num == "FIAHW26270551" else None

# card → paste round-trip
p = {"vendor_name": "Fia Technology Services Pvt. Ltd.", "vendor_gstin": "06AABCF9386L1Z2", "bill_number": "FIAHW26270999",
     "bill_date": "31-10-2026", "total": 646404.0,
     "lines": [{"wording": "Mantra L1", "item_id": "I1", "item_name": "Mantra L1 MFS110", "qty": 300.0, "rate": 1826.0, "gst_rate": 18}]}
card = b.format_card(p, ["some warning"])
assert b.is_card(card) and not b.is_card("Serial Entry\nx")
q = b.parse_card(card)
assert q["bill_number"] == "FIAHW26270999" and q["vendor_gstin"] == "06AABCF9386L1Z2", q
assert q["lines"] == [{"item_name": "Mantra L1 MFS110", "qty": 300.0, "rate": 1826.0}], q["lines"]
assert "error" in b.parse_card(card.replace("31-10-2026", "someday"))
assert "error" in b.parse_card(card.replace("| 300 |", "| lots |"))

# checks: clean bill passes; duplicate blocks; wrong total and off rate warn; unknown vendor blocks
errors, warnings = b.check(dict(p, lines=[dict(p["lines"][0])]))
assert errors == [] and warnings == [], (errors, warnings)
errors, _ = b.check(dict(p, bill_number="FIAHW26270551", lines=[dict(p["lines"][0])]))
assert errors and "already in Zoho" in errors[0]
_, warnings = b.check(dict(p, total=1000.0, lines=[dict(p["lines"][0], rate=1500.0)]))
assert any("purchase rate" in w for w in warnings) and any("add up" in w for w in warnings), warnings
errors, _ = b.check(dict(p, vendor_gstin="27XXXXX0000X1Z1", vendor_name="Nobody", lines=[dict(p["lines"][0])]))
assert any("not in Zoho" in e for e in errors)
errors, _ = b.check(dict(p, lines=[{"item_name": "Mystery", "qty": 1.0, "rate": 1.0}]))
assert any("No Zoho item" in e for e in errors)

assert b._gst(9) == 18 and b._gst("18") == 18 and b._gst(None) == 18 and b._gst(28) == 28

# tax: Haryana vendor → IGST, Delhi vendor → GST
tl = b.taxes()
assert b.pick_tax("06AABCF9386L1Z2", 18, tl)["tax_id"] == "T1"
assert b.pick_tax("07AMDPA2746G1ZG", 18, tl)["tax_id"] == "T2"

# aliases: a learnt wording skips the LLM; a corrected line re-teaches it
db = sessionmaker(bind=create_engine("sqlite://"))()
db.execute(text("CREATE TABLE bill_item_aliases (vendor_gstin TEXT, wording_norm TEXT, zoho_item_id TEXT, "
                "zoho_item_name TEXT, updated_at TEXT, PRIMARY KEY (vendor_gstin, wording_norm))"))
calls = []
async def fake_llm(wordings, item_list):
    calls.append(wordings)
    return {0: "I2"}
b._llm_map = fake_llm
G = "07AMDPA2746G1ZG"
lines = [{"wording": "Morpho_FID L1", "qty": 1, "rate": 1}]
asyncio.run(b.map_lines(db, G, lines))
assert lines[0]["item_id"] == "I2" and lines[0]["via"] == "llm" and len(calls) == 1
b.learn_aliases(db, G, lines)
lines = [{"wording": "MORPHO FID-L1", "qty": 1, "rate": 1}]   # same wording, different spacing/case
asyncio.run(b.map_lines(db, G, lines))
assert lines[0]["item_id"] == "I2" and lines[0]["via"] == "alias" and len(calls) == 1
b.learn_aliases(db, G, [{"wording": "Morpho_FID L1", "item_id": "I1", "item_name": "Mantra L1 MFS110"}])  # corrected paste
assert b.lookup_aliases(db, G, ["Morpho_FID L1"]) == {"morphofidl1": "I1"}
assert b.lookup_aliases(db, "06AABCF9386L1Z2", ["Morpho_FID L1"]) == {}   # aliases are per vendor
lines = [{"wording": "Idemia MSO1300E3RD-L1", "qty": 1, "rate": 1}]        # printed as our own item name
asyncio.run(b.map_lines(db, G, lines))
assert lines[0]["item_id"] == "I2" and lines[0]["via"] == "name" and len(calls) == 1
# a corrected paste comes back as a fresh card; only OK on that card creates the bill
db.execute(text("CREATE TABLE admin_bill_drafts (id INTEGER PRIMARY KEY, card_wa_id TEXT, done_wa_id TEXT, "
                "status TEXT DEFAULT 'draft', payload TEXT, files TEXT, zoho_bill_id TEXT, created_at TEXT)"))
db.execute(text("INSERT INTO admin_bill_drafts (card_wa_id, payload, files) VALUES ('card1', :p, '[]')"),
           {"p": __import__("json").dumps(p)})
sent, made = [], []
async def fake_reply(db, sid, phone, msg):
    sent.append(msg)
    return f"wa{len(sent)}"
b._reply, b._ensure_tables = fake_reply, lambda db: None
b.create_in_zoho = lambda q: made.append(q) or {"bill_id": "B1", "bill_number": q["bill_number"], "total": 1}
assert asyncio.run(b.handle_text(db, 1, "x", card.replace("| 300 |", "| 299 |"), "card1"))
assert not made and b.is_card(sent[-1]) and "| 299 |" in sent[-1], sent
assert not asyncio.run(b.handle_text(db, 1, "x", "ok", "card1")) and not made   # the replaced card is stale
assert asyncio.run(b.handle_text(db, 1, "x", "ok", "wa1")) and made[0]["lines"][0]["qty"] == 299.0
# an unnamed WhatsApp photo goes to Zoho with a real extension
import tempfile
posted = []
class _R:
    def json(self): return {"code": 0}
b._zoho = lambda: ("https://z", {"Authorization": "x", "Content-Type": "application/json"})
b.requests.post = lambda url, headers, timeout, files: posted.append(files["attachment"]) or _R()
with tempfile.NamedTemporaryFile() as tmp:
    assert b.attach("B1", {"path": tmp.name, "mime": "image/jpeg", "name": "whatsapp-image"}) is None
    assert b.attach("B1", {"path": tmp.name, "mime": "application/pdf", "name": "inv.pdf"}) is None
assert posted[0][0] == "whatsapp-image.jpg" and posted[0][2] == "image/jpeg" and posted[1][0] == "inv.pdf"
print("ok")
