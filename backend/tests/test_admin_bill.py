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
    "items": (now, [{"item_id": "I1", "name": "Mantra L1 MFS110", "purchase_rate": 1850, "sku": "21-37-84716050-43"},
                    {"item_id": "I2", "name": "Idemia MSO1300E3RD-L1", "purchase_rate": 2400, "sku": "21-37-84716050-40"},
                    {"item_id": "I3", "name": "Mantra Marc 11 L1 Slick Capacitives", "sku": "21-37-84716050-90"},
                    {"item_id": "I4", "name": "Raivens GPS 8.0", "sku": "10-13-85269190-109"}]),
    "products": (now, [{"product_id": 43, "name": "Mantra L1 MFS110 Biometric Fingerprint Scanner", "sku_id": "21-37-84716050-43", "zoho_sku": "21-37-84716050-43"},
                       {"product_id": 163, "name": "DaSh XT20 Pro TV Box", "sku_id": "33-74-85287100-163", "zoho_sku": "21-37-84716050-43"},
                       {"product_id": 40, "name": "Morpho L1 MSO 1300 E3 IDEMIA Biometric Fingerprint Scanner", "sku_id": "21-37-84716050-40", "zoho_sku": "21-37-84716050-40"},
                       {"product_id": 109, "name": "Raivens GPS 8.0 USB Receiver for Bank CSP", "sku_id": "10-13-85269190-109", "zoho_sku": "10-13-85269190-109"}]),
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
assert "Mantra L1 MFS110 · 21-37-84716050-43 | 300 | 1,826" in card, card
assert q["lines"] == [{"item_name": "Mantra L1 MFS110", "item_sku": "21-37-84716050-43", "qty": 300.0, "rate": 1826.0}], q["lines"]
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

# item resolver: the misses seen on live (word order, hyphen), SKUs, and the traps
I, P = b.items(), b.products()
r = lambda name, **k: (b.resolve_item(name, I, P, **k) or {}).get("item_id")
assert r("Mantra MFS110 L1") == r("Mantra MFS110-L1") == r("mantra l1 mfs110") == "I1"
assert r("21-37-84716050-43") == "I1" and r("21-37-84716050-90") == "I3"           # Zoho SKU
assert r("Raivens GPS 8.0 USB Receiver for Bank CSP") == "I4"                         # our product name → zoho_sku
assert r("10-13-85269190-109") == "I4"
assert r("33-74-85287100-163") is None        # TV box carries Mantra's zoho_sku: shared, never followed
assert r("Mantra MFS110") == "I1"             # only one item holds both words
assert r("Mantra MFS110", loose=False) is None   # vendor wording: no loose guess, the LLM decides
assert r("Morpho L1") == "I2" and r("Morpho L1", loose=False) is None   # via our product name
assert r("Mantra L1") is None                 # MFS110 and Marc 11 both are: ambiguous
assert r("Mantra Fingerprint") is None and r("") is None
errors, warnings = b.check(dict(p, total=None, lines=[{"item_name": "Mantra MFS110-L1", "qty": 1.0, "rate": 1850.0}]))
assert errors == [] and warnings == ["'Mantra MFS110-L1' read as Mantra L1 MFS110 · 21-37-84716050-43 — check it"], warnings
_, warnings = b.check(dict(p, total=None, lines=[{"item_name": "Mantra L1 MFS110", "qty": 1.0, "rate": 1850.0}]))
assert warnings == [], warnings      # exact name: nothing to check
l = {"item_name": "Something I typed", "item_sku": "21-37-84716050-40", "qty": 1.0, "rate": 2400.0}
errors, _ = b.check(dict(p, lines=[l]))
assert errors == [] and l["item_id"] == "I2", errors       # name unknown → the SKU on the card decides

# round-off: to the printed whole total when within ₹1, else the nearest rupee
T = [{"qty": 500, "rate": 1857.34, "gst_rate": 18}]                  # live TATVIK: 1,095,830.60, printed 1,095,830
assert b.round_off(T, True, 1095830.0) == -0.6 and b.round_off(T, True) == 0.4 and b.round_off(T, True, 900.0) == 0.4
assert b.round_off([{"qty": 40, "rate": 1610.17, "gst_rate": 18}], False, 76000.0) == -0.02   # Proedge ₹76,000.02
assert b.round_off([{"qty": 1, "rate": 100, "gst_rate": 18}], True) == 0
assert b._rupee(0.5) == 1 and b._rupee(2.5) == 3 and b._rupee(-0.4) == 0

# duplicate guard: a dropped digit is the same bill; a different last digit is another bill
assert b._dropped_char("FIAHW26270551", "FIAHW2670551")
assert not b._dropped_char("FIAHW26270573", "FIAHW26270574")
assert not b._dropped_char("A1", "A1")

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
# create: adjustment sent; if Zoho's own tax rounding leaves paisa, one PUT fixes it
create = __import__("importlib").reload(b).create_in_zoho   # the earlier stub replaced it
b._cached, b._zoho = (lambda name, fetch, force=False: FIXTURE[name][1]), (lambda: ("https://z", {}))
calls = []
class _J:
    def __init__(self, j): self.j = j
    def json(self): return self.j
b.requests.post = lambda url, headers, timeout, json: calls.append(("post", dict(json))) or _J({"code": 0, "bill": {"bill_id": "B9", "total": "1095830.01"}})
b.requests.put = lambda url, headers, timeout, json: calls.append(("put", dict(json))) or _J({"code": 0, "bill": {"bill_id": "B9", "total": "1095830"}})
bill = create(dict(p, vendor_id="V9", vendor_gstin="07AAFCT7640H1Z6", total=1095830.0,
                   lines=[{"item_id": "I1", "qty": 500.0, "rate": 1857.34, "gst_rate": 18}]))
assert calls[0][1]["adjustment"] == -0.6 and calls[0][1]["adjustment_description"] == "Roundoff", calls
assert calls[1][0] == "put" and calls[1][1]["adjustment"] == -0.61 and bill["total"] == "1095830", calls
print("ok")
