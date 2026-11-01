"""Admin WhatsApp serial entry — the Bulk In/Out form, typed from the admin number.

    Serial Entry
    Pramod - customer
    Out
    Morpho_L1
    price 2600          (optional; "price" alone or no line = no price)
    2551I018377
    2551I018052

Line 2 is the vendor/customer, line 3 In or Out, line 4 the item model, then an
optional price line, then one serial per line. The model is written exactly as
stock-in (in_out = 1) rows spell it, so "morpho l1" lands as "Morpho_L1" and
an Out can't invent a new spelling. On an Out every serial must be in stock and
its stock-in model must be the one typed; anything off refuses the whole entry.
"""

import re
from datetime import date

from sqlalchemy import text

_TRIGGER = re.compile(r"^\s*serial\s*entry\s*$", re.I)
_LABEL = re.compile(r"\s*[-–:]\s*(customer|vendor|item\s*model|model|item)\s*$", re.I)
_PRICE = re.compile(r"^\s*(?:price|rate|rs\.?|₹)\s*[:\-]?\s*₹?\s*([\d,]*\.?\d*)\s*$|^\s*([\d,]{1,7}(?:\.\d+)?)\s*$", re.I)
_DIRECTIONS = {"in": 1, "out": 2}


def is_serial_entry(text_body: str) -> bool:
    lines = [l for l in (text_body or "").splitlines() if l.strip()]
    return len(lines) >= 5 and bool(_TRIGGER.match(lines[0]))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def parse(text_body: str) -> dict:
    """{vendor, in_out, model, price, serials} or {"error": msg}. No DB."""
    lines = [l.strip() for l in text_body.splitlines() if l.strip()]
    vendor = _LABEL.sub("", lines[1]).strip()
    # "Out - DB value 2" → the first word decides.
    in_out = _DIRECTIONS.get((lines[2].split() or [""])[0].lower())
    model = _LABEL.sub("", lines[3]).strip()
    rest = lines[4:]
    price = None
    m = _PRICE.match(rest[0]) if rest else None
    if m:
        rest = rest[1:]
        amount = (m.group(1) or m.group(2) or "").replace(",", "")
        price = float(amount) if amount.strip(".") else None
    serials = list(dict.fromkeys(s.split()[0] for s in rest))
    if not vendor:
        return {"error": "Line 2 must be the customer / vendor."}
    if not in_out:
        return {"error": f"Line 3 must be In or Out, not '{lines[2]}'."}
    if not serials:
        return {"error": "No serial numbers after the model line."}
    return {"vendor": vendor, "in_out": in_out, "model": model, "price": price, "serials": serials}


def place_serial_entry(db, text_body: str) -> str:
    """Parse, check, insert. Returns the reply for the admin."""
    p = parse(text_body)
    if p.get("error"):
        return "❌ Serial entry NOT saved: " + p["error"]

    names = [r[0] for r in db.execute(text(
        "SELECT model_name FROM device_transaction WHERE in_out = 1 GROUP BY model_name"))]
    model = next((n for n in names if _norm(n) == _norm(p["model"])), None)
    if not model:
        close = [n for n in names if _norm(p["model"])[:4] and _norm(p["model"])[:4] in _norm(n)][:6]
        return (f"❌ Serial entry NOT saved: '{p['model']}' isn't a stocked model."
                + (f" Did you mean: {', '.join(close)}?" if close else ""))

    # Latest movement and latest stock-in model per serial.
    params = {f"s{i}": s for i, s in enumerate(p["serials"])}
    in_list = ",".join(f":s{i}" for i in range(len(p["serials"])))
    last = {r.device_srno: r for r in db.execute(text(
        f"SELECT t.device_srno, t.in_out, "
        f"(SELECT i.model_name FROM device_transaction i WHERE i.device_srno = t.device_srno AND i.in_out = 1 "
        f" ORDER BY i.auto_id DESC LIMIT 1) AS in_model "
        f"FROM device_transaction t WHERE t.auto_id IN (SELECT MAX(auto_id) FROM device_transaction "
        f" WHERE device_srno IN ({in_list}) GROUP BY device_srno)"), params)}

    errors = []
    for s in p["serials"]:
        r = last.get(s)
        if p["in_out"] == 2:
            if not r or not r.in_model:
                errors.append(f"{s}: never stocked in")
            elif r.in_out == 2:
                errors.append(f"{s}: already out")
            elif _norm(r.in_model) != _norm(model):
                errors.append(f"{s}: stocked in as {r.in_model}, not {model}")
        elif r and r.in_out in (1, 3):
            errors.append(f"{s}: already in stock")
    if errors:
        return "❌ Serial entry NOT saved:\n" + "\n".join(f"• {e}" for e in errors)

    from routes.device_transactions import INSERT_SQL
    if p["in_out"] == 2:
        model = last[p["serials"][0]].in_model  # the serial's own stock-in spelling
    for s in p["serials"]:
        db.execute(INSERT_SQL, {"device_srno": s, "model_name": model, "sku_id": None, "order_id": None,
                                "in_out": p["in_out"], "price": p["price"], "remarks": "WhatsApp admin",
                                "create_date": date.today(), "vendor": p["vendor"]})
    db.commit()
    price = f" @ ₹{p['price']:,.0f}" if p["price"] is not None else ""
    return (f"✅ {len(p['serials'])} serial(s) {'OUT to' if p['in_out'] == 2 else 'IN from'} {p['vendor']}\n"
            f"{model}{price}\n" + "\n".join(p["serials"]))
