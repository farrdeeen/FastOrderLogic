"""Admin WhatsApp serial entry — the Bulk In/Out form, typed from the admin number.

    Serial Entry
    Pramod - customer
    Out
    Morpho L1
    price 2600          (optional; needs the word price/rate/rs/₹)
    2551I018377
    2551I018052

    Mantra L1           (another model: its own serials follow)
    11201911

Line 2 is the vendor/customer, line 3 In or Out; then one or more blocks of a
model line, an optional price line and one serial per line. A line that names
a stocked model starts a new block.

The model may be typed the way people say it: the stock code (MFS110_L1), our
product name ("Mantra L1"), or the product's SKU / Zoho SKU. On an Out each
serial's own stock-in row decides the model that is saved; the typed model
only has to agree with it, so a wrong serial in the wrong block is refused.
On an In the typed model must point at exactly one stocked code. Anything off
refuses the whole entry.
"""

import re
from datetime import date

from sqlalchemy import text

_TRIGGER = re.compile(r"^\s*serial\s*entry\s*$", re.I)
_LABEL = re.compile(r"\s*[-–:]\s*(customer|vendor|item\s*model|model|item)\s*$", re.I)
# A bare number is a serial (7987263 was once eaten as a ₹79.8 lakh price).
_PRICE = re.compile(r"^\s*(?:price|rate|rs\.?|₹)\s*[:\-]?\s*₹?\s*([\d,]*\.?\d*)\s*(?:/-)?\s*$", re.I)
_DIRECTIONS = {"in": 1, "out": 2}


def is_serial_entry(text_body: str) -> bool:
    lines = [l for l in (text_body or "").splitlines() if l.strip()]
    return len(lines) >= 5 and bool(_TRIGGER.match(lines[0]))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _tokens(s: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", (s or "").lower()))


class Models:
    """Stocked model codes + our products, to read a typed model line."""

    def __init__(self, codes: list, products: list):
        self.codes = codes
        self.products = products
        # code → products whose name carries every word of the code (MFS110_L1 → "Mantra L1 MFS110 …")
        self._code_products = {c: {p["product_id"] for p in products if _tokens(c) <= _tokens(p["name"])}
                               for c in codes}

    def _typed_products(self, typed: str) -> set:
        n, t = _norm(typed), _tokens(typed)
        return {p["product_id"] for p in self.products
                if n in (_norm(p.get("sku_id")), _norm(p.get("zoho_sku")), _norm(p.get("name"))) or t <= _tokens(p["name"])}

    def agrees(self, typed: str, code: str, _prods=None) -> bool:
        """Could the typed model mean this stock code?"""
        if not _norm(typed):
            return False
        t, c = _tokens(typed), _tokens(code)
        if _norm(typed) == _norm(code) or c <= t or t <= c:
            return True
        prods = self._typed_products(typed) if _prods is None else _prods
        return bool(prods & self._code_products.get(code, set()))

    def candidates(self, typed: str) -> list:
        exact = [c for c in self.codes if _norm(c) == _norm(typed)]
        if exact:
            return exact
        prods = self._typed_products(typed)
        return [c for c in self.codes if self.agrees(typed, c, prods)]


def parse(text_body: str, is_model=None) -> dict:
    """{vendor, in_out, blocks: [{model, price, serials}]} or {"error": msg}.
    is_model(line) says whether a later line starts a new block; without it
    (no DB) there is one block."""
    lines = [l.strip() for l in text_body.splitlines() if l.strip()]
    vendor = _LABEL.sub("", lines[1]).strip()
    # "Out - DB value 2" → the first word decides.
    in_out = _DIRECTIONS.get((lines[2].split() or [""])[0].lower())
    blocks = []
    for n, line in enumerate(lines[3:]):
        m = _PRICE.match(line)
        if n == 0 or (is_model and blocks[-1]["serials"] and not m and is_model(line)):
            blocks.append({"model": _LABEL.sub("", line).strip(), "price": None, "serials": []})
        elif m and not blocks[-1]["serials"]:
            amount = (m.group(1) or "").replace(",", "")
            blocks[-1]["price"] = float(amount) if amount.strip(".") else None
        else:
            blocks[-1]["serials"].append(line.split()[0])
    if not vendor:
        return {"error": "Line 2 must be the customer / vendor."}
    if not in_out:
        return {"error": f"Line 3 must be In or Out, not '{lines[2]}'."}
    seen = set()
    for b in blocks:   # a serial pasted twice counts once
        b["serials"] = [s for s in dict.fromkeys(b["serials"]) if not (s in seen or seen.add(s))]
        if not b["serials"]:
            return {"error": f"No serial numbers after the model line '{b['model']}'."}
    return {"vendor": vendor, "in_out": in_out, "blocks": blocks}


def _load_models(db) -> Models:
    codes = [r[0] for r in db.execute(text(
        "SELECT model_name FROM device_transaction WHERE in_out = 1 GROUP BY model_name"))]
    prods = [dict(r._mapping) for r in db.execute(text("SELECT product_id, name, sku_id, zoho_sku FROM products"))]
    return Models(codes, prods)


def place_serial_entry(db, text_body: str) -> str:
    """Parse, check, insert. Returns the reply for the admin."""
    models = _load_models(db)
    # a block starts on a line that reads as a model, unless it is a serial we already know
    known = lambda line: db.execute(text("SELECT 1 FROM device_transaction WHERE device_srno = :s LIMIT 1"),
                                    {"s": line.split()[0]}).first() is not None
    p = parse(text_body, lambda line: bool(models.candidates(line)) and not known(line))
    if p.get("error"):
        return "❌ Serial entry NOT saved: " + p["error"]

    serials = [s for b in p["blocks"] for s in b["serials"]]
    # Latest movement and latest stock-in model per serial.
    params = {f"s{i}": s for i, s in enumerate(serials)}
    in_list = ",".join(f":s{i}" for i in range(len(serials)))
    last = {r.device_srno: r for r in db.execute(text(
        f"SELECT t.device_srno, t.in_out, "
        f"(SELECT i.model_name FROM device_transaction i WHERE i.device_srno = t.device_srno AND i.in_out = 1 "
        f" ORDER BY i.auto_id DESC LIMIT 1) AS in_model "
        f"FROM device_transaction t WHERE t.auto_id IN (SELECT MAX(auto_id) FROM device_transaction "
        f" WHERE device_srno IN ({in_list}) GROUP BY device_srno)"), params)}

    errors, rows = [], []
    for b in p["blocks"]:
        if p["in_out"] == 1:
            cands = models.candidates(b["model"])
            if len(cands) != 1:
                errors.append(f"'{b['model']}' isn't one stocked model"
                              + (f" — could be: {', '.join(cands[:6])}" if cands else "")
                              + ". Type the stock code.")
                continue
        for s in b["serials"]:
            r = last.get(s)
            if p["in_out"] == 2:
                if not r or not r.in_model:
                    errors.append(f"{s}: never stocked in")
                elif r.in_out == 2:
                    errors.append(f"{s}: already out")
                elif not models.agrees(b["model"], r.in_model):
                    errors.append(f"{s}: stocked in as {r.in_model}, not {b['model']}")
                else:
                    rows.append((s, r.in_model, b["price"]))   # the serial's own stock-in spelling
            elif r and r.in_out in (1, 3):
                errors.append(f"{s}: already in stock")
            else:
                rows.append((s, cands[0], b["price"]))
    if errors:
        return "❌ Serial entry NOT saved:\n" + "\n".join(f"• {e}" for e in errors)

    from routes.device_transactions import INSERT_SQL
    for s, model, price in rows:
        db.execute(INSERT_SQL, {"device_srno": s, "model_name": model, "sku_id": None, "order_id": None,
                                "in_out": p["in_out"], "price": price, "remarks": p["vendor"],
                                "create_date": date.today(), "vendor": p["vendor"]})
    db.commit()
    out = [f"✅ {len(rows)} serial(s) {'OUT to' if p['in_out'] == 2 else 'IN from'} {p['vendor']}"]
    for model in dict.fromkeys(m for _, m, _ in rows):
        mine = [(s, pr) for s, m, pr in rows if m == model]
        price = f" @ ₹{mine[0][1]:,.0f}" if mine[0][1] is not None else ""
        out += [f"{model}{price}"] + [s for s, _ in mine]
    return "\n".join(out)
