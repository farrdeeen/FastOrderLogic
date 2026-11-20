"""Admin WhatsApp vendor bills — a photo/PDF captioned "Bill" becomes a Zoho bill.

The admin number sends the bill. One vision call reads it; the vendor is matched
in Zoho by GSTIN and every line's printed wording is mapped to a Zoho item —
first through wording this vendor's bills have used before (bill_item_aliases),
and only for the misses through one text-only LLM call. The admin gets an
editable card back:

    Bill Entry
    Vendor: Fia Technology Services Pvt. Ltd. | 06AABCF9386L1Z2
    Bill No: FIAHW26270551
    Date: 31-10-2026
    Mantra L1 MFS110 | 300 | 1826
    Total: 646404

and answers by quote-replying it: "ok" creates the bill, another attachment is
added to it and also creates it, or the card is pasted back edited (no LLM, the
paste is parsed) and comes back as a fresh card to confirm the same way. Quote-replying the ✅ message with an attachment adds it to the
bill already created. Every created bill teaches its wording → item to the
alias table, so a corrected paste fixes the mapping for next time.
"""

import asyncio
import json
import logging
import math
import mimetypes
import os
import re
import time
from datetime import datetime
from typing import Optional

import httpx
import requests
from sqlalchemy import text

from services.ai_service import _OPENROUTER_KEY, _OPENROUTER_MODEL, _OPENROUTER_URL, _REASONING

logger = logging.getLogger(__name__)

ORG_STATE = "07"            # Maseehum is in Delhi; any other vendor state = IGST
_CAPTION = re.compile(r"^\s*bill\b", re.I)
_CARD_HEAD = re.compile(r"^\s*bill\s*entry\s*$", re.I)
_OK = re.compile(r"^\s*(ok|okay|yes|y|confirm(ed)?|done|haan|ha)\s*[.!]*\s*$", re.I)
_GSTIN = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z])\b")
_FOOTER = "Reply OK, paste an edited copy, or reply with more attachments."
_CACHE_TTL = 3600

_MAP_SYSTEM = """You map lines from a vendor's purchase bill to our Zoho items.
Reply with ONLY JSON: {"items": [{"line": <line number>, "item_id": "<id>" or null}]}
- item_id MUST be copied exactly from the ITEMS list. null if nothing clearly matches or two match equally.
- Morpho is the old brand name of Idemia (Morpho L1 / Morpho_FID L1 = Idemia MSO1300E3RD-L1). L0 and L1 are different models."""

_DDL = [
    """CREATE TABLE IF NOT EXISTS admin_bill_drafts (
        id INTEGER PRIMARY KEY AUTO_INCREMENT,
        card_wa_id VARCHAR(128), done_wa_id VARCHAR(128),
        status VARCHAR(10) NOT NULL DEFAULT 'draft',
        payload TEXT NOT NULL, files TEXT NOT NULL,
        zoho_bill_id VARCHAR(40),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        KEY idx_card (card_wa_id), KEY idx_done (done_wa_id))""",
    """CREATE TABLE IF NOT EXISTS bill_item_aliases (
        vendor_gstin VARCHAR(15) NOT NULL, wording_norm VARCHAR(191) NOT NULL,
        zoho_item_id VARCHAR(40) NOT NULL, zoho_item_name VARCHAR(255),
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (vendor_gstin, wording_norm))""",
]
_ready = False


def _ensure_tables(db) -> None:
    global _ready
    if not _ready:
        for ddl in _DDL:
            db.execute(text(ddl))
        db.commit()
        _ready = True


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _num(v) -> Optional[float]:
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None


def _gst(v) -> float:
    """Total GST %. A bill prints CGST 9% + SGST 9%; the model sometimes reports one half."""
    pct = _num(v) or 18
    return pct * 2 if pct in (2.5, 6, 9, 14) else pct


def _money(v: float) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def _iso_date(s: str) -> Optional[str]:
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%y", "%d-%b-%Y", "%Y-%m-%d", "%d-%m-%y", "%d/%m/%y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


# ── Zoho reads, cached per worker ────────────────────────────────────────────
# ponytail: per-worker 1h cache; a vendor/item created in Zoho mid-hour is found
# because a miss forces one refresh.
_cache: dict = {}


def _zoho():
    from routes.zoho import ZOHO_API_BASE, zoho_headers
    return ZOHO_API_BASE, zoho_headers()


def _list_all(path: str, key: str, **params) -> list:
    base, h = _zoho()
    out, page = [], 1
    while True:
        j = requests.get(f"{base}/{path}", headers=h, timeout=30,
                         params={"per_page": 200, "page": page, **params}).json()
        out += j.get(key, [])
        if not (j.get("page_context") or {}).get("has_more_page"):
            return out
        page += 1


def _cached(name: str, fetch, force: bool = False):
    hit = _cache.get(name)
    if force or not hit or time.time() - hit[0] > _CACHE_TTL:
        _cache[name] = hit = (time.time(), fetch())
    return hit[1]


def vendors(force=False) -> list:
    return _cached("vendors", lambda: _list_all("contacts", "contacts", contact_type="vendor"), force)


def items(force=False) -> list:
    return _cached("items", lambda: [i for i in _list_all("items", "items") if i.get("status") != "inactive"], force)


def taxes(force=False) -> list:
    return _cached("taxes", lambda: _list_all("settings/taxes", "taxes"), force)


def find_vendor(gstin: str, name: str) -> Optional[dict]:
    for force in (False, True):
        vs = vendors(force)
        hit = next((v for v in vs if gstin and (v.get("gst_no") or "").upper() == gstin.upper()), None) \
            or next((v for v in vs if name and _norm(v.get("contact_name")) == _norm(name)), None)
        if hit:
            return hit
    return None


def products(force=False) -> list:
    """Our catalogue rows: name, sku_id, zoho_sku (the bridge to a Zoho item)."""
    def fetch():
        from database import SessionLocal
        db = SessionLocal()
        try:
            return [dict(r._mapping) for r in db.execute(text(
                "SELECT product_id, name, sku_id, zoho_sku FROM products"))]
        finally:
            db.close()
    return _cached("products", fetch, force)


def _tokens(s: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", (s or "").lower()))


def _one(hits: list) -> Optional[dict]:
    hits = list({h["item_id"]: h for h in hits}.values())
    return hits[0] if len(hits) == 1 else None


def resolve_item(name: str, item_list: list, product_list: list, loose: bool = True) -> Optional[dict]:
    """A typed name / SKU → one Zoho item, or None when unknown or ambiguous.
    1. Zoho item name or SKU, exactly (case/punctuation ignored).
    2. Our product's name, sku_id or zoho_sku → that product's zoho_sku → the
       Zoho item. A zoho_sku shared by two products is wrong data on at least
       one of them, so it is never followed.
    3. Same words in any order ("Mantra MFS110 L1" = "Mantra L1 MFS110").
    4. (loose only — what the admin typed, not vendor wording) the only item
       whose name holds every typed word (2+ words), else the only product
       whose name does ("Morpho L1" → our Morpho product → Zoho's Idemia)."""
    n, t = _norm(name), _tokens(name)
    if not n:
        return None
    hit = _one([i for i in item_list if n in (_norm(i.get("name")), _norm(i.get("sku")))])
    if hit:
        return hit
    by_sku = {_norm(i.get("sku")): i for i in item_list if i.get("sku")}
    shared = {}
    for p in product_list:
        k = _norm(p.get("zoho_sku"))
        shared[k] = shared.get(k, 0) + 1
    bridged = [p for p in product_list
               if shared.get(_norm(p.get("zoho_sku"))) == 1 and _norm(p.get("zoho_sku")) in by_sku]
    via = lambda ps: _one([by_sku[_norm(p["zoho_sku"])] for p in ps])
    hit = via([p for p in bridged if n in (_norm(p.get("name")), _norm(p.get("sku_id")), _norm(p.get("zoho_sku")))])
    if hit:
        return hit
    hit = _one([i for i in item_list if _tokens(i.get("name")) == t])
    if hit or not loose or len(t) < 2:
        return hit
    return (_one([i for i in item_list if t <= _tokens(i.get("name"))])
            or via([p for p in bridged if t <= _tokens(p.get("name"))]))


def item_by_name(name: str) -> Optional[dict]:
    for force in (False, True):
        hit = resolve_item(name, items(force), products(force))
        if hit:
            return hit
    return None


def item_by_id(item_id: str) -> Optional[dict]:
    return next((i for i in items() if str(i.get("item_id")) == str(item_id)), None)


def pick_tax(gstin: str, pct: float, tax_list: list) -> Optional[dict]:
    """IGST for an out-of-state vendor, GST (CGST+SGST group) for Delhi — the
    names Zoho already uses on our bills (IGST18 / GST18)."""
    name = ("IGST" if (gstin or ORG_STATE)[:2] != ORG_STATE else "GST") + f"{pct:g}"
    return next((t for t in tax_list if (t.get("tax_name") or "").replace(" ", "").upper() == name), None)


def find_duplicate(vendor_id: str, bill_number: str, bill_date: str = "", total: Optional[float] = None) -> Optional[dict]:
    """Same number, or same date + same total: a misread bill number (the vision
    model dropped a digit of FIAHW26270551 on a live sample) must not slip past."""
    base, h = _zoho()
    j = requests.get(f"{base}/bills", headers=h, timeout=30,
                     params={"vendor_id": vendor_id, "per_page": 100, "sort_column": "date", "sort_order": "D"}).json()
    day = _iso_date(bill_date)
    return next((b for b in j.get("bills", []) if _norm(b.get("bill_number")) == _norm(bill_number)
                 or (day and total and b.get("date") == day and abs((_num(b.get("total")) or 0) - total) < 1
                     and _dropped_char(b.get("bill_number"), bill_number))), None)


def _dropped_char(a: str, b: str) -> bool:
    """True when one bill number is the other with one character missing — the
    vision misread. FIAHW26270573 vs …574 (same day, same total) are two bills."""
    a, b = sorted((_norm(a), _norm(b)), key=len)
    return len(b) == len(a) + 1 and any(b[:i] + b[i + 1:] == a for i in range(len(b)))


# ── Wording → item ───────────────────────────────────────────────────────────
def lookup_aliases(db, gstin: str, wordings: list) -> dict:
    """{normalised wording: item_id} for this vendor's wordings already learnt."""
    keys = [k for k in {_norm(w) for w in wordings} if k]
    if not (gstin and keys):
        return {}
    params = {f"w{i}": k for i, k in enumerate(keys)}
    rows = db.execute(text(
        f"SELECT wording_norm, zoho_item_id FROM bill_item_aliases WHERE vendor_gstin = :g "
        f"AND wording_norm IN ({','.join(':' + p for p in params)})"), {"g": gstin.upper(), **params})
    return {r[0]: r[1] for r in rows}


def learn_aliases(db, gstin: str, lines: list) -> None:
    """Portable upsert (delete + insert) so the SQLite tests run the same SQL."""
    if not gstin:
        return
    for l in lines:
        key = _norm(l.get("wording"))
        if key and l.get("item_id"):
            p = {"g": gstin.upper(), "w": key[:191]}
            db.execute(text("DELETE FROM bill_item_aliases WHERE vendor_gstin = :g AND wording_norm = :w"), p)
            db.execute(text("INSERT INTO bill_item_aliases (vendor_gstin, wording_norm, zoho_item_id, zoho_item_name) "
                            "VALUES (:g, :w, :i, :n)"), {**p, "i": str(l["item_id"]), "n": l.get("item_name")})
    db.commit()


async def _llm_map(wordings: list, item_list: list) -> dict:
    """{line index: item_id} for the wordings no alias knew. One text-only call."""
    cat = "\n".join(f"{i['item_id']} | {i['name']} | {i.get('sku') or ''}" for i in item_list)
    lines = "\n".join(f"{n + 1}. {w}" for n, w in enumerate(wordings))
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            _OPENROUTER_URL,
            json={"model": _OPENROUTER_MODEL, **_REASONING, "temperature": 0.0, "max_tokens": 400,
                  "messages": [{"role": "system", "content": _MAP_SYSTEM},
                               {"role": "user", "content": f"ITEMS (item_id | name | sku):\n{cat}\n\nBILL LINES:\n{lines}"}]},
            headers={"Authorization": f"Bearer {_OPENROUTER_KEY}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://mtm-store.com", "X-Title": "DaSh Bill Items"},
        )
    resp.raise_for_status()
    out = resp.json()["choices"][0]["message"]["content"] or ""
    parsed = json.loads(out[out.find("{"): out.rfind("}") + 1])
    return {int(e["line"]) - 1: e.get("item_id") for e in parsed.get("items", []) if e.get("line")}


async def map_lines(db, gstin: str, lines: list) -> None:
    """Fills item_id/item_name on each line in place: alias, then an exact Zoho
    name/SKU match (vendors that print our names), then the LLM for what's left."""
    known = lookup_aliases(db, gstin, [l["wording"] for l in lines])
    misses = []
    for n, l in enumerate(lines):
        it = item_by_id(known.get(_norm(l["wording"]), "")) if known.get(_norm(l["wording"])) else None
        exact = None if it else resolve_item(l["wording"], items(), products(), loose=False)
        if it or exact:
            l.update(item_id=(it or exact)["item_id"], item_name=(it or exact)["name"], via="alias" if it else "name")
        else:
            misses.append(n)
    if not misses:
        return
    try:
        picked = await _llm_map([lines[n]["wording"] for n in misses], items())
    except Exception as exc:
        logger.warning("bill item mapping failed: %s", exc)
        picked = {}
    for k, n in enumerate(misses):
        it = item_by_id(picked.get(k)) if picked.get(k) else None   # server check: must be a real item
        if it:
            lines[n].update(item_id=it["item_id"], item_name=it["name"], via="llm")


# ── The card ─────────────────────────────────────────────────────────────────
def format_card(p: dict, warnings: list) -> str:
    out = ["Bill Entry",
           f"Vendor: {p.get('vendor_name') or '?'} | {p.get('vendor_gstin') or '?'}",
           f"Bill No: {p.get('bill_number') or '?'}",
           f"Date: {p.get('bill_date') or '?'}"]
    for l in p["lines"]:
        sku = (item_by_id(l["item_id"]) or {}).get("sku") if l.get("item_id") else None
        name = (l.get("item_name") + (f" · {sku}" if sku else "")) if l.get("item_name") else "?? " + l.get("wording", "")
        out.append(f"{name} | {_money(l['qty'])} | {_money(l['rate'])}")
    if p.get("total") is not None:
        out.append(f"Total: {_money(p['total'])}")
    out += [f"⚠️ {w}" for w in warnings]
    out.append(_FOOTER)
    return "\n".join(out)


def is_card(text_body: str) -> bool:
    first = next((l for l in (text_body or "").splitlines() if l.strip()), "")
    return bool(_CARD_HEAD.match(first))


def parse_card(text_body: str) -> dict:
    """The pasted card → {vendor_name, vendor_gstin, bill_number, bill_date, lines} or {"error"}."""
    p = {"vendor_name": "", "vendor_gstin": "", "bill_number": "", "bill_date": "", "lines": []}
    for raw in text_body.splitlines()[1:]:
        line = raw.strip()
        if not line or line.startswith("⚠") or line == _FOOTER:
            continue
        key, _, val = line.partition(":")
        k = _norm(key)
        if k == "vendor" and val:
            name, _, g = val.partition("|")
            p["vendor_name"] = name.strip()
            m = _GSTIN.search((g or val).upper())
            p["vendor_gstin"] = m.group(1) if m else ""
        elif k in ("billno", "billnumber", "invoiceno") and val:
            p["bill_number"] = val.strip()
        elif k == "date" and val:
            p["bill_date"] = val.strip()
        elif k in ("total",):
            continue
        elif line.count("|") >= 2:
            name, qty, rate = [c.strip() for c in line.rsplit("|", 2)]
            q, r = _num(qty), _num(rate)
            if q is None or r is None:
                return {"error": f"Line '{line}' needs: item | qty | rate"}
            name, _, sku = name.partition("·")   # "Mantra L1 MFS110 · 21-37-84716050-43"
            p["lines"].append({"item_name": name.lstrip("? ").strip(), "qty": q, "rate": r,
                               **({"item_sku": sku.strip()} if sku.strip() else {})})
        else:
            return {"error": f"Didn't understand the line '{line}'."}
    if not p["lines"]:
        return {"error": "No item lines (item | qty | rate)."}
    if not p["bill_number"]:
        return {"error": "Bill No is missing."}
    if not _iso_date(p["bill_date"]):
        return {"error": f"Date '{p['bill_date']}' — write it as DD-MM-YYYY."}
    return p


def check(p: dict) -> tuple:
    """(errors that block creation, warnings shown on the card). Fills vendor_id."""
    errors, warnings = [], []
    v = find_vendor(p.get("vendor_gstin"), p.get("vendor_name"))
    if v:
        p["vendor_id"], p["vendor_name"] = v["contact_id"], v["contact_name"]
        p["vendor_gstin"] = (v.get("gst_no") or p.get("vendor_gstin") or "").upper()
    else:
        errors.append(f"Vendor {p.get('vendor_name')} ({p.get('vendor_gstin') or 'no GSTIN'}) is not in Zoho — "
                      "add it there, then paste the card again.")
    for l in p["lines"]:
        if not l.get("item_id"):
            # the typed name wins; the SKU printed after "·" is the fallback
            typed = l.get("item_name") or ""
            it = item_by_name(typed) or item_by_name(l.get("item_sku") or "")
            if it and _norm(typed) not in (_norm(it["name"]), _norm(it.get("sku"))):
                warnings.append(f"'{typed}' read as {it['name']}" + (f" · {it['sku']}" if it.get("sku") else "")
                                + " — check it")
            if it:
                l.update(item_id=it["item_id"], item_name=it["name"])
        if not l.get("item_id"):
            errors.append(f"No Zoho item for '{l.get('item_name') or l.get('wording')}' — type the Zoho item name or its SKU.")
            continue
        it = item_by_id(l["item_id"]) or {}
        buy = _num(it.get("purchase_rate"))
        if buy and abs(l["rate"] - buy) / buy > 0.10:
            warnings.append(f"{l['item_name']}: rate {_money(l['rate'])} vs Zoho purchase rate {_money(buy)}")
    total = _num(p.get("total"))
    if total:
        calc = sum(l["qty"] * l["rate"] * (1 + (l.get("gst_rate") or 18) / 100) for l in p["lines"])
        if abs(calc - total) > 2:
            warnings.append(f"lines add up to {_money(round(calc, 2))} incl. GST, bill says {_money(total)}")
    if p.get("vendor_id") and p.get("bill_number"):
        dup = find_duplicate(p["vendor_id"], p["bill_number"], p.get("bill_date"), _num(p.get("total")))
        if dup:
            errors.append(f"Bill {dup.get('bill_number')} from this vendor is already in Zoho ({dup.get('date')}, "
                          f"₹{_money(_num(dup.get('total')) or 0)}).")
    return errors, warnings


# ── Zoho writes ──────────────────────────────────────────────────────────────
def create_in_zoho(p: dict) -> dict:
    base, h = _zoho()
    tax_list = taxes()
    line_items = []
    for l in p["lines"]:
        tax = pick_tax(p["vendor_gstin"], l.get("gst_rate") or 18, tax_list)
        if not tax:
            raise ValueError(f"No Zoho tax for {l.get('gst_rate') or 18}% ({'inter' if p['vendor_gstin'][:2] != ORG_STATE else 'intra'}-state)")
        line_items.append({"item_id": l["item_id"], "quantity": l["qty"], "rate": l["rate"], "tax_id": tax["tax_id"]})
    body = {"vendor_id": p["vendor_id"], "bill_number": p["bill_number"], "date": _iso_date(p["bill_date"]),
            "line_items": line_items, "is_inclusive_tax": False,
            "adjustment": round_off(p["lines"], p["vendor_gstin"][:2] == ORG_STATE, _num(p.get("total"))),
            "adjustment_description": "Roundoff"}
    r = requests.post(f"{base}/bills", headers=h, timeout=60, json=body)
    j = r.json()
    if j.get("code") != 0:
        raise ValueError(j.get("message") or f"HTTP {r.status_code}")
    bill = j["bill"]
    # Zoho rounds tax its own way; if our estimate missed by a paisa, correct it once.
    total = _num(bill.get("total")) or 0
    target = _target(total, _num(p.get("total")))
    if abs(total - target) >= 0.005:
        body["adjustment"] = round(body["adjustment"] + target - total, 2)
        j2 = requests.put(f"{base}/bills/{bill['bill_id']}", headers=h, timeout=60, json=body).json()
        if j2.get("code") == 0:
            bill = j2["bill"]
        else:
            logger.warning("bill %s round-off fix refused: %s", bill.get("bill_number"), j2.get("message"))
    return bill


def _target(total: float, printed: Optional[float]) -> float:
    """The vendor's printed whole-rupee total when it is within ₹1 (vendors
    truncate as often as they round: TATVIK 1,095,830.60 printed 1,095,830),
    else the nearest rupee."""
    if printed is not None and printed == int(printed) and abs(printed - total) < 1:
        return printed
    return _rupee(total)


def round_off(lines: list, intra_state: bool, printed: Optional[float] = None) -> float:
    """Adjustment that brings the bill total to a whole rupee (see _target).
    Tax per line, and per CGST/SGST half for a Delhi vendor."""
    total = 0.0
    for l in lines:
        amt = round(l["qty"] * l["rate"], 2)
        pct = l.get("gst_rate") or 18
        tax = 2 * round(amt * pct / 200, 2) if intra_state else round(amt * pct / 100, 2)
        total += amt + tax
    total = round(total, 2)
    return round(_target(total, printed) - total, 2)


def _rupee(v: float) -> int:
    """Half up (₹0.50 → ₹1). Python's round() goes to even: round(0.5) == 0."""
    return math.floor(v + 0.5)


def attach(bill_id: str, f: dict) -> Optional[str]:
    """None on success, else Zoho's message."""
    base, h = _zoho()
    h = {k: v for k, v in h.items() if k.lower() != "content-type"}
    mime = (f.get("mime") or "application/octet-stream").split(";")[0].strip()
    name = f.get("name") or "bill"
    # WhatsApp photos arrive unnamed ("whatsapp-image"); Zoho reads the whole
    # name as the extension and refuses it, so give it a real one.
    if not os.path.splitext(name)[1]:
        name += {"image/jpeg": ".jpg"}.get(mime) or mimetypes.guess_extension(mime) or ".jpg"
    try:
        with open(f["path"], "rb") as fh:
            j = requests.post(f"{base}/bills/{bill_id}/attachment", headers=h, timeout=60,
                              files={"attachment": (name, fh, mime)}).json()
        return None if j.get("code") == 0 else (j.get("message") or "upload failed")
    except Exception as exc:
        return str(exc)


# ── WhatsApp side ────────────────────────────────────────────────────────────
async def _reply(db, session_id: int, phone: str, message: str) -> Optional[str]:
    from services.chat_service import _wa_message_id, save_message
    from services.whatsapp_service import send_text_message
    try:
        wa_id = _wa_message_id(await send_text_message(phone, message))
        save_message(db, session_id, "system", message, wa_message_id=wa_id, meta={"flow": "admin_bill"})
        return wa_id
    except Exception:
        logger.exception("Could not answer the admin about a bill")
        return None


def _row(db, wa_id: str):
    if not wa_id:
        return None
    return db.execute(text("SELECT id, status, payload, files, zoho_bill_id "
                           "FROM admin_bill_drafts WHERE card_wa_id = :w OR done_wa_id = :w "
                           "ORDER BY id DESC LIMIT 1"), {"w": wa_id}).first()


def is_bill_caption(caption: str) -> bool:
    return bool(_CAPTION.match(caption or ""))


def is_bill_reply(db, wa_id: str) -> bool:
    if not wa_id:
        return False
    _ensure_tables(db)
    return _row(db, wa_id) is not None


async def start_draft(db, session_id: int, phone: str, files: list) -> None:
    _ensure_tables(db)
    from services import vision_service
    pages, layer = [], ""
    for f in files:
        data = open(f["path"], "rb").read()
        if "pdf" in (f.get("mime") or ""):
            pages += vision_service.pdf_pages_as_png(data)
            layer += vision_service.pdf_text(data)
        else:
            pages.append(data)
    reading = await vision_service.read_bill(pages, layer)
    lines = [{"wording": str(l.get("wording") or "").strip(), "qty": _num(l.get("qty")), "rate": _num(l.get("rate")),
              "gst_rate": _gst(l.get("gst_rate"))}
             for l in reading.get("lines") or [] if _num(l.get("qty")) and _num(l.get("rate")) is not None]
    if not lines:
        await _reply(db, session_id, phone, "❌ Couldn't read any item lines from that bill. Send a clearer photo "
                                             "captioned Bill, or type the card (Bill Entry / Vendor / Bill No / Date / item | qty | rate).")
        return
    p = {"vendor_name": reading.get("vendor_name") or "", "vendor_gstin": (reading.get("vendor_gstin") or "").upper(),
         "bill_number": str(reading.get("bill_number") or "").strip(),
         "bill_date": reading.get("bill_date") or "", "total": _num(reading.get("total")), "lines": lines}
    v = await asyncio.to_thread(find_vendor, p["vendor_gstin"], p["vendor_name"])
    await map_lines(db, (v or {}).get("gst_no") or p["vendor_gstin"], lines)
    errors, warnings = await asyncio.to_thread(check, p)
    warnings += [f"'{l['wording']}' → {l['item_name']} is an AI guess, check it" for l in lines if l.get("via") == "llm"]
    card = format_card(p, errors + warnings)
    wa_id = await _reply(db, session_id, phone, card)
    db.execute(text("INSERT INTO admin_bill_drafts (card_wa_id, payload, files) VALUES (:w, :p, :f)"),
               {"w": wa_id, "p": json.dumps(p), "f": json.dumps(files)})
    db.commit()


async def _create(db, session_id: int, phone: str, row_id: int, p: dict, files: list) -> None:
    errors, _ = await asyncio.to_thread(check, p)
    if errors:
        await _reply(db, session_id, phone, "❌ Bill NOT entered:\n" + "\n".join(f"• {e}" for e in errors))
        return
    try:
        bill = await asyncio.to_thread(create_in_zoho, p)
    except Exception as exc:
        await _reply(db, session_id, phone, f"❌ Zoho refused the bill: {exc}\nPaste the corrected card to retry.")
        return
    failed = [f"{f.get('name')}: {e}" for f in files if (e := await asyncio.to_thread(attach, bill["bill_id"], f))]
    learn_aliases(db, p["vendor_gstin"], p["lines"])
    msg = (f"✅ Bill {bill.get('bill_number')} entered in Zoho\n{p['vendor_name']} — ₹{_money(_num(bill.get('total')) or 0)}\n"
           f"{len(files) - len(failed)} attachment(s) added. Reply to this message with more attachments to add them.")
    if failed:
        msg += "\n⚠️ Not attached: " + "; ".join(failed)
    wa_id = await _reply(db, session_id, phone, msg)
    db.execute(text("UPDATE admin_bill_drafts SET status = 'created', zoho_bill_id = :b, done_wa_id = :w, "
                     "payload = :p WHERE id = :id"), {"b": bill["bill_id"], "w": wa_id, "p": json.dumps(p), "id": row_id})
    db.commit()


async def handle_media(db, session_id: int, phone: str, f: dict, caption: str, quoted_wa_id: str) -> bool:
    """f = {path, mime, name}. True when the attachment was a bill matter."""
    _ensure_tables(db)
    row = _row(db, quoted_wa_id)
    if row and row.status == "created":
        err = await asyncio.to_thread(attach, row.zoho_bill_id, f)
        await _reply(db, session_id, phone, f"❌ Couldn't attach {f.get('name')}: {err}" if err
                     else f"📎 {f.get('name')} added to the bill in Zoho.")
        return True
    if row:  # a quote-reply on the card: one more attachment, and that confirms it
        files = json.loads(row.files) + [f]
        db.execute(text("UPDATE admin_bill_drafts SET files = :f WHERE id = :id"), {"f": json.dumps(files), "id": row.id})
        db.commit()
        await _create(db, session_id, phone, row.id, json.loads(row.payload), files)
        return True
    if is_bill_caption(caption):
        await start_draft(db, session_id, phone, [f])
        return True
    return False


async def handle_text(db, session_id: int, phone: str, text_body: str, quoted_wa_id: str) -> bool:
    """A pasted card, or a quote-reply on a card. True when handled."""
    if not (is_card(text_body) or quoted_wa_id):
        return False
    _ensure_tables(db)
    row = _row(db, quoted_wa_id)
    if not is_card(text_body):
        if not row:
            return False
        if row.status == "created":
            await _reply(db, session_id, phone, "That bill is already in Zoho. Reply with an attachment to add it.")
        elif _OK.match(text_body or ""):
            await _create(db, session_id, phone, row.id, json.loads(row.payload), json.loads(row.files))
        else:
            await _reply(db, session_id, phone, _FOOTER)
        return True

    p = parse_card(text_body)
    if p.get("error"):
        await _reply(db, session_id, phone, "❌ Bill NOT entered: " + p["error"])
        return True
    # The paste belongs to the quoted draft, else the latest open one (one admin).
    if not (row and row.status == "draft"):
        row = db.execute(text("SELECT id, status, payload, files FROM admin_bill_drafts WHERE status = 'draft' "
                              "ORDER BY id DESC LIMIT 1")).first()
    old = json.loads(row.payload) if row else {"lines": []}
    for n, l in enumerate(p["lines"]):     # carry printed wording + GST by position: that's what aliases learn
        if n < len(old["lines"]):
            l["wording"] = old["lines"][n].get("wording", "")
            l["gst_rate"] = old["lines"][n].get("gst_rate", 18)
    p["total"] = old.get("total")
    # Echo the corrected card back; OK or an attachment on it creates the bill.
    errors, warnings = await asyncio.to_thread(check, p)
    wa_id = await _reply(db, session_id, phone, format_card(p, errors + warnings))
    if row:
        db.execute(text("UPDATE admin_bill_drafts SET card_wa_id = :w, payload = :p WHERE id = :id"),
                   {"w": wa_id, "p": json.dumps(p), "id": row.id})
    else:
        db.execute(text("INSERT INTO admin_bill_drafts (card_wa_id, payload, files) VALUES (:w, :p, '[]')"),
                   {"w": wa_id, "p": json.dumps(p)})
    db.commit()
    return True
