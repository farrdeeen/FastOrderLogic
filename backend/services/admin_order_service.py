"""Admin WhatsApp orders — the accounts/admin number types an order, it gets placed.

    Order
    Grace Infoline
    Morpho L1  50pcs
    Mantra L1 50pcs
    Credit

Line 1 is the trigger, line 2 the customer (name or 10-digit mobile), the last
line the payment type, everything between is one item per line. An LLM maps
each item line to a catalogue SKU + quantity; the server then checks every SKU
against the catalogue and every quantity against the digits on its own line, so
a misread is refused rather than placed. The customer is resolved from the DB
(never the LLM) and the order ships to the address on their latest order, at
the retail price, through the same place_ai_order path as chat orders.
"""

import json
import logging
import os
import re
from typing import Optional

import httpx
from sqlalchemy import text

from services.ai_service import (_OPENROUTER_KEY, _OPENROUTER_MODEL, _OPENROUTER_URL, _REASONING)

logger = logging.getLogger(__name__)

PAYMENT_TYPES = {"credit", "cod", "prepaid", "upi", "bank_transfer", "pending"}
_TRIGGER = re.compile(r"^\s*order\s*$", re.I)
_REMARKS = re.compile(r"^\s*remarks?\s*[-:#]?\s*(.*)$", re.I)

# Regular customers allowed to order in the same format. They can only order
# for themselves: line 2 must resolve to the sender's own mobile.
FORMAT_ORDER_PHONES = {re.sub(r"\D", "", p)[-10:] for p in
                       os.getenv("FORMAT_ORDER_PHONES", "9711815991").split(",") if p.strip()}
_QTY = re.compile(r"(\d+)\s*(?:pcs|pc|pieces?|nos?|units?|qty)\b|\b(?:qty|x)\s*[:\-]?\s*(\d+)", re.I)

_SYSTEM = """You map an admin's order lines to catalogue products.
Reply with ONLY JSON: {"items": [{"line": <line number>, "sku": "<sku>" or null, "quantity": <int>}], "payment_type": "<one of: credit, cod, prepaid, upi, bank_transfer, pending>" or null}
- One entry per item line, in order, same line numbers as given.
- sku MUST be copied exactly from the CATALOGUE. Use null if no product clearly matches or two match equally well.
- A short line is the product itself, not an accessory: "DaSh Antenna" is the DaSh antenna, not a cable or booster "for antenna". Brand words (DaSh, Raivens, Mantra, Morpho) must match.
- "without X" on a line rules out every product whose name says "with X"; pick the variant that does not include X.
- quantity is the number written on that line (e.g. "50pcs" -> 50). Never invent one; 1 only if the line has no number.
- payment_type from the payment line ("Credit" -> credit, "COD"/"cash on delivery" -> cod, "online"/"paid" -> prepaid, "bank"/"NEFT"/"RTGS" -> bank_transfer)."""


def is_admin_order(text_body: str) -> bool:
    lines = [l for l in (text_body or "").splitlines() if l.strip()]
    return len(lines) >= 4 and bool(_TRIGGER.match(lines[0]))


_ID_LINE = re.compile(r"^\s*\d{1,6}\s*#")
_PAY_LINE = re.compile(r"^\s*payment\b", re.I)


def customer_order_text(text_body: str) -> Optional[str]:
    """A whitelisted customer's order with or without the "Order" line. Without
    it, line 1 must be "<customer id>#" and the last line "Payment ..." so a
    normal chat message never reads as an order. Returns the text with the
    trigger in place, else None."""
    if is_admin_order(text_body):
        return text_body
    lines = [l for l in (text_body or "").splitlines() if l.strip()]
    if len(lines) >= 3 and _ID_LINE.match(lines[0]) and _PAY_LINE.match(lines[-1]):
        return "Order\n" + text_body
    return None


def _negation_clash(line: str, name: str) -> Optional[str]:
    """'without antenna' on the line but 'with Antenna' in the product name."""
    for word in re.findall(r"\bwithout\s+(\w+)", line, re.I):
        if re.search(rf"\bwith\s+{re.escape(word[:5])}", name, re.I):
            return word
    return None


def _catalogue(db) -> dict:
    rows = db.execute(text(
        "SELECT p.sku_id, p.name FROM products p "
        "JOIN product_colors pc ON pc.product_id = p.product_id "
        "WHERE p.sku_id IS NOT NULL AND p.sku_id <> '' AND p.sku_id <> 'misc' GROUP BY p.sku_id, p.name"
    )).fetchall()
    return {r.sku_id: r.name for r in rows}


def find_customer(db, query: str) -> dict:
    """{"customer": {...}} for exactly one buyer, else {"error": msg}. Searches
    both identity tables; rows sharing the same 10-digit mobile are one person."""
    # "00112# Grace Infoline" — the customer ID as order ids show it, optionally
    # followed by the name. With both, they must agree.
    m = re.match(r"^\s*(\d{1,6})\s*#\s*(.*)$", query)
    if m:
        row = db.execute(text("SELECT customer_id, name, mobile FROM offline_customer WHERE customer_id = :id"),
                         {"id": int(m.group(1))}).fetchone()
        if not row:
            hint = _find_customer(db, m.group(2).strip()) if m.group(2).strip() else {}
            extra = (f" ({hint['customer']['name']} is customer ID "
                     f"{', '.join(str(i).zfill(5) for i in hint['customer']['offline_ids'])})") if hint.get("customer") else ""
            return {"error": f"Customer ID {m.group(1)} not found{extra}."}
        name = m.group(2).strip()
        if name and name.lower() not in (row.name or "").lower():
            return {"error": f"Customer ID {m.group(1)} is {row.name}, not {name}. Check the ID or the name."}
        mobile = re.sub(r"\D", "", row.mobile or "")[-10:]
        return _find_customer(db, mobile) if len(mobile) == 10 else {"error": f"Customer ID {m.group(1)} has no mobile on record."}
    found = _find_customer(db, query.strip())
    # A leading label ("0012# Grace", "Customer: Grace") is retried without it only
    # if the whole line finds nobody, so a name like "Jain-Traders" stays intact.
    unlabelled = re.sub(r"^[^#:\-–]{0,20}[#:\-–]\s*", "", query.strip())
    if found.get("error", "").startswith("No customer") and unlabelled and unlabelled != query.strip():
        found = _find_customer(db, unlabelled)
    return found


def _find_customer(db, q: str) -> dict:
    digits = re.sub(r"\D", "", q)
    # The two tables differ in collation, which a UNION refuses without COLLATE.
    cols = "customer_id AS id, name COLLATE utf8mb4_general_ci AS name, mobile COLLATE utf8mb4_general_ci AS mobile"
    sql = (f"SELECT 'offline' AS kind, {cols} FROM offline_customer WHERE {{w}} "
           f"UNION ALL SELECT 'store', {cols} FROM customer WHERE {{w}}")
    if len(digits) >= 10:
        rows = db.execute(text(sql.format(w="mobile LIKE :t")), {"t": f"%{digits[-10:]}"}).fetchall()
    else:
        rows = db.execute(text(sql.format(w="LOWER(TRIM(name)) = :n")), {"n": q.lower()}).fetchall() \
            or db.execute(text(sql.format(w="LOWER(name) LIKE :n")), {"n": f"%{q.lower()}%"}).fetchall()
    people = {}
    for r in rows:
        key = re.sub(r"\D", "", r.mobile or "")[-10:]
        if len(key) == 10:
            people.setdefault(key, []).append(r)
    if not people:
        return {"error": f"No customer found for '{q}'."}
    if len(people) > 1:
        listing = "\n".join(f"• {v[0].name} — {k}" for k, v in list(people.items())[:8])
        return {"error": f"'{q}' matches {len(people)} customers. Put the mobile number on line 2 instead:\n{listing}"}
    mobile, rows = next(iter(people.items()))
    return {"customer": {"name": rows[0].name, "mobile": mobile,
                         "offline_ids": [r.id for r in rows if r.kind == "offline"],
                         "store_ids": [r.id for r in rows if r.kind == "store"]}}


def latest_address(db, cust: dict) -> Optional[dict]:
    """The address on the customer's latest order, else their newest saved one."""
    oc = cust["offline_ids"] or [-1]
    sc = cust["store_ids"] or [-1]
    params = {f"o{i}": v for i, v in enumerate(oc)} | {f"s{i}": v for i, v in enumerate(sc)}
    o_in = ",".join(f":o{i}" for i in range(len(oc)))
    s_in = ",".join(f":s{i}" for i in range(len(sc)))
    cols = "a.name, a.mobile, a.address_line, a.locality, a.city, a.pincode, s.name AS state"
    row = db.execute(text(
        f"SELECT {cols} FROM orders o JOIN address a ON a.address_id = o.address_id "
        f"LEFT JOIN state s ON s.state_id = a.state_id "
        f"WHERE o.offline_customer_id IN ({o_in}) OR o.customer_id IN ({s_in}) "
        f"ORDER BY o.created_at DESC LIMIT 1"), params).fetchone() or db.execute(text(
        f"SELECT {cols} FROM address a LEFT JOIN state s ON s.state_id = a.state_id "
        f"WHERE a.offline_customer_id IN ({o_in}) OR a.customer_id IN ({s_in}) "
        f"ORDER BY a.updated_at DESC LIMIT 1"), params).fetchone()
    return dict(row._mapping) if row else None


async def _llm_parse(item_lines: list, payment_line: str, catalogue: dict) -> dict:
    cat = "\n".join(f"{sku} | {name}" for sku, name in catalogue.items())
    lines = "\n".join(f"{i + 1}. {l}" for i, l in enumerate(item_lines))
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            _OPENROUTER_URL,
            json={"model": _OPENROUTER_MODEL, **_REASONING, "temperature": 0.0, "max_tokens": 600,
                  "messages": [{"role": "system", "content": _SYSTEM},
                               {"role": "user", "content": f"CATALOGUE (sku | name):\n{cat}\n\n"
                                                           f"ITEM LINES:\n{lines}\n\nPAYMENT LINE: {payment_line}"}]},
            headers={"Authorization": f"Bearer {_OPENROUTER_KEY}", "Content-Type": "application/json",
                     "HTTP-Referer": "https://mtm-store.com", "X-Title": "DaSh Admin Order"},
        )
    resp.raise_for_status()
    out = resp.json()["choices"][0]["message"]["content"] or ""
    return json.loads(out[out.find("{"): out.rfind("}") + 1])


def check_items(parsed: dict, item_lines: list, catalogue: dict) -> tuple:
    """(items, errors). Every line must map to a real SKU and its quantity must be
    a number actually written on that line."""
    by_line = {int(x.get("line") or 0): x for x in parsed.get("items") or [] if isinstance(x, dict)}
    items, errors = [], []
    for i, line in enumerate(item_lines, 1):
        x = by_line.get(i) or {}
        sku = x.get("sku")
        try:
            qty = int(x.get("quantity"))
        except (TypeError, ValueError):
            qty = 0
        # "50pcs" / "qty 50" / "x50" pins the quantity; otherwise it must at least
        # be a number on the line ("L1" alone can't make 1 pass when 50 was meant).
        marked = [int(m) for t in _QTY.findall(line) for m in t if m]
        written = [int(n) for n in re.findall(r"\d+", line)]
        if sku not in catalogue:
            errors.append(f"'{line}': product not recognised")
        elif (word := _negation_clash(line, catalogue[sku])):
            errors.append(f"'{line}': says without {word} but matched '{catalogue[sku]}'")
        elif qty < 1 or (marked and qty != marked[-1]) or (written and qty not in written) \
                or (not written and qty != 1):
            errors.append(f"'{line}': quantity unclear")
        else:
            items.append({"sku": sku, "quantity": qty, "name": catalogue[sku]})
    return items, errors


def split_lines(text_body: str) -> tuple:
    """(customer_line, item_lines, payment_line, remarks). A "Remarks - ..." line
    anywhere after the customer goes to the order's remarks, not the items."""
    lines = [l.strip() for l in text_body.splitlines() if l.strip()]
    body = lines[2:-1]
    remarks = [m.group(1).strip() for l in body if (m := _REMARKS.match(l))]
    items = [l for l in body if not _REMARKS.match(l)]
    return lines[1], items, lines[-1], " ".join(r for r in remarks if r)


async def place_admin_order(db, text_body: str, sender_mobile: Optional[str] = None) -> str:
    """Parse + place. Returns the reply for the sender. sender_mobile is set for
    a regular customer (FORMAT_ORDER_PHONES) and locks the order to them."""
    from services.ai_order_service import place_ai_order

    customer_line, item_lines, payment_line, remarks = split_lines(text_body)
    if not item_lines:
        return "❌ Order NOT placed: no item lines."

    found = find_customer(db, customer_line)
    if found.get("error"):
        return "❌ " + found["error"]
    cust = found["customer"]
    if sender_mobile and cust["mobile"] != re.sub(r"\D", "", sender_mobile)[-10:]:
        return "❌ Order NOT placed: line 2 must be your own customer ID or name."
    addr = latest_address(db, cust)
    if not addr or not str(addr.get("pincode") or "").strip():
        return f"❌ {cust['name']} ({cust['mobile']}) has no saved address. Place this one from the dashboard."

    catalogue = _catalogue(db)
    try:
        parsed = await _llm_parse(item_lines, payment_line, catalogue)
    except Exception as exc:
        logger.exception("Admin order: LLM parse failed")
        return f"❌ Couldn't read the order ({type(exc).__name__}). Try again."
    items, errors = check_items(parsed, item_lines, catalogue)
    payment_type = str(parsed.get("payment_type") or "").lower()
    if payment_type not in PAYMENT_TYPES:
        errors.append(f"payment type '{payment_line}' not recognised (use Credit / COD / Prepaid / UPI / Bank Transfer)")
    if errors:
        return "❌ Order NOT placed:\n" + "\n".join(f"• {e}" for e in errors)

    address_line = ", ".join(p for p in (addr.get("address_line"), addr.get("locality")) if p and str(p).strip())
    result = place_ai_order({
        "name": addr.get("name") or cust["name"], "mobile": addr.get("mobile") or cust["mobile"],
        "address": address_line, "city": addr.get("city") or "", "state": addr.get("state") or "",
        "pincode": addr.get("pincode"), "sku": items[0]["sku"], "quantity": items[0]["quantity"],
        "items": [{"sku": i["sku"], "quantity": i["quantity"]} for i in items[1:]],
    }, db, phone=cust["mobile"], payment_type=payment_type, staff_order=True,
        remark=f"Remarks: {remarks}" if remarks else None,
        placed_by="customer" if sender_mobile else "admin")
    if not result.get("success"):
        return f"❌ Order NOT placed: {result.get('message')}"

    try:
        from routes.orders import notify_order_change
        notify_order_change(result["order_id"], "created")
    except Exception:
        logger.debug("Order websocket notify failed for admin order %s", result["order_id"], exc_info=True)

    body = "\n".join(f"• {li['name']} × {li['quantity']} @ ₹{li['unit_price']:,.0f}" for li in result["line_items"])
    return (f"✅ Order {result['order_id']} placed for {cust['name']} ({cust['mobile']})\n{body}\n"
            f"Total ₹{result['total']:,.0f} · {payment_type.replace('_', ' ').title()}\n"
            f"Ship to: {address_line}, {addr.get('city')}, {addr.get('state')} {addr.get('pincode')}"
            + (f"\nRemarks: {remarks}" if remarks else ""))
