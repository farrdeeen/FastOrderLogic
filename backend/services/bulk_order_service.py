"""Turn a hardware-dispatch sheet into order drafts the admin can review.

Parsing only — nothing here writes. routes/bulk_orders.py takes the reviewed
drafts and feeds them through the ordinary order-creation path, so a bulk order
and a manually keyed one end up identical in the database.

Every draft carries an `issues` list. A draft with issues is still returned:
the review screen is where they get fixed, and refusing the whole file because
one product name is misspelled would be useless to the person uploading it.
"""

import logging
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Optional

from sqlalchemy import bindparam, text

logger = logging.getLogger(__name__)

# Header text -> draft field. Matched after _norm(), so case and repeated
# spaces in the sheet don't matter. Sheets in the wild rename these slightly,
# hence more than one spelling per field.
_HEADERS = {
    "consignee name": "name",
    "consignee mobile no.": "mobile",
    "consignee mobile no": "mobile",
    "mobile no.": "mobile",
    "whatsapp no.": "whatsapp",
    "whatsapp no": "whatsapp",
    "po number": "po_number",
    "date (today)": "sheet_date",
    "ds/ko code/bank name": "bank_name",
    "address": "address_line",
    "post office": "locality",
    "district": "city",
    "state": "state",
    "pincode": "pincode",
    "landmark": "landmark",
    "item name * quantity": "items",
    "item name*quantity": "items",
    "amount on packet": "amount",
}

_DEFAULT_GST = 18.0

# The blank sheet offered for download, in the order a dispatch sheet reads.
# Every entry must normalise into _HEADERS above — that is what makes the
# downloaded file one this parser accepts, and test_bulk_template.py holds the
# two together, so renaming a header here without teaching the parser fails
# there rather than on someone's upload.
TEMPLATE_HEADERS = [
    "PO Number",
    "Date (Today)",
    "DS/KO CODE/Bank Name",
    "Consignee Name",
    "Consignee Mobile No.",
    "Whatsapp No.",
    "Address",
    "Post Office",
    "District",
    "State",
    "Pincode",
    "Landmark",
    "Item Name * Quantity",
    "Amount on Packet",
]

TEMPLATE_WIDTHS = [10, 12, 20, 22, 18, 16, 34, 16, 16, 18, 10, 18, 30, 14]


def template_row(product_names: list) -> list:
    """One filled-in row for the template, in TEMPLATE_HEADERS order.

    Multi-item on purpose: several products on one consignee is the case people
    get wrong, and the only way to express it is one line per item inside the
    single "Item Name * Quantity" cell (parse_items splits on newlines). The
    product names are passed in from the live catalogue so the sample row
    resolves when it is uploaded back, instead of teaching a name we don't sell.
    """
    first = product_names[0] if product_names else "Exact product name from your catalogue"
    second = product_names[1] if len(product_names) > 1 else first
    return [
        "074",
        datetime.now().strftime("%d.%m.%Y"),
        "KO-1234 / State Bank of India",
        "Ramesh Kumar",
        "9876543210",
        "9876543210",
        "12 Main Road, Near Bus Stand",
        "Sector 4",
        "Morena",
        "Madhya Pradesh",
        "476001",
        "Opposite SBI ATM",
        f"{first} * 2\n{second} * 1",
        4500,
    ]


def _norm(value) -> str:
    """Lowercase, collapse whitespace. Sheets are full of double spaces and
    non-breaking spaces pasted in from Word."""
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip().lower()


def _key(value) -> str:
    """Aggressive normalisation for product matching: drop everything that
    isn't a letter or digit. 'Mantra MFS110-L1' and 'mantra mfs110 l1' collide,
    which is the point — the same device is typed both ways across sheets."""
    return re.sub(r"[^a-z0-9]", "", _norm(value))


def _clean(value) -> str:
    if value is None:
        return ""
    # A leading backtick is Excel's "treat as text" escape — "`074" is PO 074.
    return re.sub(r"\s+", " ", str(value).replace("\xa0", " ")).strip().lstrip("`").strip()


def _mobile(value) -> str:
    """Last 10 digits of the first phone number in the cell.

    Cells hold '9876543210 / 9123456789' often enough that taking the whole
    string would write an unusable number, and '+91 98765 43210' often enough
    that a run-of-ten-digits regex would find nothing at all. So: split on the
    separators that mean "second number", then keep the digits of the first
    chunk that has enough of them.
    """
    for chunk in re.split(r"[/,;&]|\bor\b", str(value or ""), flags=re.I):
        digits = re.sub(r"\D", "", chunk)
        if len(digits) >= 10:
            return digits[-10:]
    return ""


def one_line(value) -> str:
    """Collapse to a single spaced line. Public — routes/bulk_orders.py shares it."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def customer_name_for(consignee: str, party: str) -> str:
    """'Mr. Rajesh Mahapatra' + 'Vakrangee Limited'
        -> 'Mr. Rajesh Mahapatra Vakrangee Limited'

    Space-joined, consignee first, nothing else added — this is what gets stored
    as the customer's name. Idempotent when the consignee cell already ends with
    the party, so a sheet whose names were pre-suffixed doesn't double up.
    """
    consignee, party = one_line(consignee), one_line(party)
    if not party or consignee.lower().endswith(party.lower()):
        return consignee[:150]
    return f"{consignee} {party}"[:150]


def remarks_for(po_number: str, po_date: str, ko_code: str) -> str:
    """PO number, PO date and the row's DS/KO code, as the order's remarks line."""
    parts = [
        f"PO {one_line(po_number)}" if one_line(po_number) else "",
        one_line(po_date),
        f"KO: {one_line(ko_code)}" if one_line(ko_code) else "",
    ]
    return " | ".join(p for p in parts if p)[:255]


def _sheet_date(value) -> str:
    """The PO date as printable text.

    xlsx_reader returns values, not types, so a cell Excel stored as a real date
    arrives as its serial number. Recognise that range and convert; anything
    else (this sheet types '11.08.2026' as text) passes through as written.
    """
    if isinstance(value, (int, float)) and 20000 < float(value) < 80000:
        # Excel's epoch is 1899-12-30 once its phantom 1900 leap day is absorbed.
        return (datetime(1899, 12, 30) + timedelta(days=int(value))).strftime("%d.%m.%Y")
    return _clean(value)


def parse_items(cell) -> list:
    """'Pax D180 * 3\nBanner* 1' -> [{'raw_name': 'Pax D180', 'qty': 3}, ...]

    The quantity follows the last '*' on the line, with or without spaces
    around it. A line without a '*' is one unit of whatever it names.
    """
    out = []
    for line in str(cell or "").replace("\xa0", " ").splitlines():
        line = line.strip().strip(",")
        if not line:
            continue
        name, qty = line, 1
        if "*" in line:
            head, tail = line.rsplit("*", 1)
            digits = re.sub(r"\D", "", tail)
            if digits and head.strip():
                name, qty = head, int(digits)
        out.append({"raw_name": re.sub(r"\s+", " ", name).strip(), "qty": max(1, qty)})
    return out


def _load_products(db) -> tuple:
    """(exact-key index, full catalogue list).

    One query for the whole file — a per-row lookup would be hundreds of
    round-trips for a 50-line sheet.

    A key that two different products both answer to is deleted rather than
    given to whichever loaded first. An ambiguous key must reach the reviewer as
    "unmatched"; silently picking one of two products is the exact failure this
    index exists to prevent.
    """
    rows = db.execute(
        text(
            """
            SELECT p.product_id, p.name, p.sku_id,
                   COALESCE(h.gst_rate, :gst) AS gst_percent
            FROM products p
            LEFT JOIN hsn h ON h.hsn_id = p.hsn_id
            """
        ),
        {"gst": _DEFAULT_GST},
    ).mappings().all()

    index, clashing, catalogue = {}, set(), []
    for row in rows:
        product = {
            "product_id": row["product_id"],
            "name": row["name"],
            "sku_id": row["sku_id"],
            "gst_percent": float(row["gst_percent"] or _DEFAULT_GST),
        }
        catalogue.append(product)
        for candidate in (_key(row["name"]), _key(row["sku_id"])):
            if not candidate:
                continue
            seen = index.get(candidate)
            if seen and seen["product_id"] != product["product_id"]:
                clashing.add(candidate)
            index[candidate] = product

    for key in clashing:
        index.pop(key, None)
        logger.warning("bulk orders: product key %r matches more than one product", key)
    return index, catalogue


def _match_product(raw_name: str, index: dict) -> Optional[dict]:
    """Exact match only, on the catalogue name or the SKU.

    "Exact" is after _key(), so case, spacing and punctuation are free —
    'Mantra MFS110-L1', 'mantra mfs110 l1' and 'MANTRA MFS110L1' are one key.
    Nothing beyond that is guessed. A near-miss like 'Raivens GPS Antenna' when
    the catalogue only has 'Raivens GPS' would once have been accepted by a
    substring fallback and shipped the wrong device; now it comes back
    unmatched with ranked suggestions, and a human picks.
    """
    return index.get(_key(raw_name))


def _suggest(raw_name: str, catalogue: list, limit: int = 6) -> list:
    """Closest catalogue entries for an unmatched line, best first.

    Only ever a hint for the review dropdown — never auto-applied.
    """
    key = _key(raw_name)
    if not key:
        return []
    scored = []
    for product in catalogue:
        name_key = _key(product["name"])
        if not name_key:
            continue
        ratio = SequenceMatcher(None, key, name_key).ratio()
        # A full containment ("raivensgps" inside "raivensgpsantenna") is a
        # strong hint even when the length difference sinks the raw ratio.
        if key in name_key or name_key in key:
            ratio = max(ratio, 0.8)
        if ratio >= 0.45:
            scored.append((ratio, product))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {"product_id": p["product_id"], "name": p["name"], "sku_id": p["sku_id"] or ""}
        for _, p in scored[:limit]
    ]


def _load_prices(db, skus: set) -> dict:
    """Latest inward price per SKU — the same source /dropdowns/products/get_price
    reads, so a bulk line starts at the price a manually added one would.

    Ordered by auto_id rather than that endpoint's create_date: create_date is a
    DATE, so same-day restocks tie and the winner is arbitrary.
    """
    if not skus:
        return {}
    rows = db.execute(
        text(
            """
            SELECT dt.sku_id, dt.price
            FROM device_transaction dt
            JOIN (
                SELECT sku_id, MAX(auto_id) AS auto_id
                FROM device_transaction
                WHERE in_out = 1 AND sku_id IN :skus
                GROUP BY sku_id
            ) latest ON latest.auto_id = dt.auto_id
            """
        ).bindparams(bindparam("skus", expanding=True)),
        {"skus": list(skus)},
    ).mappings().all()
    return {r["sku_id"]: float(r["price"] or 0) for r in rows}


def _load_states(db) -> dict:
    rows = db.execute(text("SELECT state_id, name FROM state")).mappings().all()
    return {_key(r["name"]): {"state_id": r["state_id"], "name": r["name"]} for r in rows}


def _header_map(rows: list) -> tuple:
    """Find the header row and map column index -> draft field.

    The sheet does not always start at row 1 (title rows, blank spacers), so
    the header is the first row that resolves at least three known columns.
    """
    for row_index, row in enumerate(rows[:20]):
        mapping = {i: _HEADERS[_norm(v)] for i, v in enumerate(row) if _norm(v) in _HEADERS}
        if len(set(mapping.values())) >= 3:
            return row_index, mapping
    return -1, {}


def parse_sheet(db, rows: list) -> dict:
    """Rows from xlsx_reader.read_rows -> {po_number, po_date, drafts, error}."""
    header_row, columns = _header_map(rows)
    if header_row < 0:
        return {
            "error": "Could not find the header row. Expected columns like "
                     "'Consignee NAME', 'Address', 'ITEM NAME * Quantity'.",
            "drafts": [],
            "po_number": "",
            "po_date": "",
        }

    products, catalogue = _load_products(db)
    states = _load_states(db)

    raw_rows = []
    for row in rows[header_row + 1:]:
        record = {field: row[i] if i < len(row) else None for i, field in columns.items()}
        if not (_clean(record.get("name")) or _clean(record.get("items"))):
            continue  # blank spacer or a trailing total row
        raw_rows.append(record)

    matched_skus = set()
    for record in raw_rows:
        for item in parse_items(record.get("items")):
            product = _match_product(item["raw_name"], products)
            if product and product["sku_id"]:
                matched_skus.add(product["sku_id"])

    prices = _load_prices(db, matched_skus)

    drafts, po_number, po_date = [], "", ""
    for offset, record in enumerate(raw_rows):
        draft = _build_draft(record, products, catalogue, states, prices)
        draft["row"] = header_row + 2 + offset  # 1-based sheet row, for the reviewer
        po_number = po_number or draft["po_number"]
        po_date = po_date or draft["po_date"]
        drafts.append(draft)

    return {"error": "", "po_number": po_number, "po_date": po_date, "drafts": drafts}


def _build_items(record, products, catalogue, prices) -> list:
    """Resolve one row's item cell into priced order lines.

    Lines naming the same product are merged. Two order_items rows for one
    product would each claim the same sku_id, and save_serial_numbers() deletes
    device_transaction rows by (order_id, sku_id) — so the second row would wipe
    the first row's serials. One product, one line.
    """
    merged: dict = {}
    unmatched = []
    for entry in parse_items(record.get("items")):
        product = _match_product(entry["raw_name"], products)
        if not product:
            unmatched.append({
                "raw_name": entry["raw_name"],
                "qty": entry["qty"],
                "product_id": None,
                "product_name": "",
                "sku_id": "",
                "unit_price": 0.0,
                "gst_percent": _DEFAULT_GST,
                "suggestions": _suggest(entry["raw_name"], catalogue),
            })
            continue
        key = product["product_id"]
        if key in merged:
            merged[key]["qty"] += entry["qty"]
            merged[key]["raw_name"] += f" + {entry['raw_name']}"
            continue
        merged[key] = {
            "raw_name": entry["raw_name"],
            "qty": entry["qty"],
            "product_id": product["product_id"],
            "product_name": product["name"],
            "sku_id": product["sku_id"] or "",
            "unit_price": prices.get(product["sku_id"], 0.0),
            "gst_percent": product["gst_percent"],
            "suggestions": [],
        }
    return list(merged.values()) + unmatched


def _price_from_packet(items: list, amount: float) -> None:
    """Fall back to the packet amount when the catalogue priced nothing.

    _load_prices reads the last inward device_transaction, and a product that
    has never been booked into stock has no row there — so every line came back
    at 0 and the order was written with subtotal 0 against a real total. That is
    not a price, it is a missing one, and it makes the order's own arithmetic
    disagree with itself.

    Spread the packet amount across the units instead. Only fires when *nothing*
    was priced, so a catalogue price always wins, and the review grid shows the
    result before anything is created — the operator can still overwrite it.
    """
    priced = [i for i in items if i["product_id"]]
    if not priced or amount <= 0:
        return
    if any(i["unit_price"] > 0 for i in priced):
        return
    units = sum(i["qty"] for i in priced)
    if units <= 0:
        return
    unit = round(amount / units, 2)
    for item in priced:
        item["unit_price"] = unit
        item["price_source"] = "packet_amount"


def _build_draft(record, products, catalogue, states, prices) -> dict:
    issues = []
    name = _clean(record.get("name"))
    mobile = _mobile(record.get("mobile"))
    state_raw = _clean(record.get("state"))
    state = states.get(_key(state_raw))

    if not name:
        issues.append("Consignee name is blank")
    if not mobile:
        issues.append("No 10-digit mobile number found")
    if not _clean(record.get("address_line")):
        issues.append("Address is blank")

    pincode = re.sub(r"\D", "", str(record.get("pincode") or ""))
    if len(pincode) != 6:
        issues.append(f"Pincode {pincode or '(blank)'} is not 6 digits")
    if not state:
        issues.append(f"State {state_raw or '(blank)'} not found in the state list")

    items = _build_items(record, products, catalogue, prices)
    for item in items:
        if not item["product_id"]:
            issues.append(f"No product matches “{item['raw_name']}”")
    if not items:
        issues.append("No items found in this row")

    try:
        amount = float(re.sub(r"[^\d.]", "", str(record.get("amount") or "")) or 0)
    except ValueError:
        amount = 0.0
    if amount <= 0:
        issues.append("Amount on packet is missing")

    _price_from_packet(items, amount)

    return {
        "po_number": _clean(record.get("po_number")),
        "po_date": _sheet_date(record.get("sheet_date")),
        "name": name,
        "mobile": mobile,
        "whatsapp": _mobile(record.get("whatsapp")) or mobile,
        # "DS/KO CODE/Bank Name" — goes into the order's remarks, per row.
        "ko_code": _clean(record.get("bank_name")),
        "address_line": _clean(record.get("address_line")),
        "locality": _clean(record.get("locality")),
        "city": _clean(record.get("city")),
        "state_id": state["state_id"] if state else None,
        "state_name": state["name"] if state else state_raw,
        "pincode": pincode,
        "landmark": _clean(record.get("landmark")),
        "items": items,
        "amount": amount,
        "issues": issues,
    }


def estimate_unit_rates(est: dict, products: list) -> tuple:
    """({product_id: GST-exclusive unit rate}, [unmatched line names]) for one
    Zoho estimate, for the batch workspace's invoice-rate overrides (which are
    ex-GST). Lines match on Zoho SKU (products.zoho_sku), else exact name. A
    tax-inclusive estimate has its GST taken back out."""
    by_sku = {str(p["zoho_sku"]).strip().lower(): p["product_id"] for p in products if p.get("zoho_sku")}
    by_name = {str(p["name"]).strip().lower(): p["product_id"] for p in products if p.get("name")}
    inclusive = bool(est.get("is_inclusive_tax"))
    rates, unmatched = {}, []
    for li in est.get("line_items") or []:
        pid = by_sku.get(str(li.get("sku") or "").strip().lower()) \
            or by_name.get(str(li.get("name") or "").strip().lower())
        if not pid:
            unmatched.append(li.get("name") or li.get("sku") or "?")
            continue
        rate = float(li.get("rate") or 0)
        if inclusive:
            rate /= 1 + float(li.get("tax_percentage") or 0) / 100
        rates[pid] = round(rate, 2)
    return rates, unmatched
