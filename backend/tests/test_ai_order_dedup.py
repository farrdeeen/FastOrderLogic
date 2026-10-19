"""
tests/test_ai_order_dedup.py
────────────────────────────
FULLY LOCAL checks on the AI duplicate-order guard. No network, no MySQL — an
in-memory SQLite stands in for the store schema, so the actual DEDUP_SQL in
services/ai_order_service.py is executed rather than mocked.

Regression: on 25 Aug 2026 customer 9851527021 placed 05976#06394 on mtm-store
(₹29,051, unpaid) and the assistant placed 05686#06395 for the SAME printer
3 minutes later, then sent a second payment link. Two things had to be true:

  1. THE GUARD MUST SEE ORDERS ON *BOTH* IDENTITY TABLES. It was keyed on
     offline_customer_id, a row created from the model's own JSON moments
     earlier — so every mtm-store buyer (who lives in `customer`) was invisible
     to it and the check could never fire. Keying on the phone fixes that only
     if BOTH tables are joined; dropping either one reopens the bug.

  2. IDENTITY COMES FROM THE CHANNEL, NOT THE MODEL. The JSON's `mobile` was
     7863938084 — the first number in the customer's own WhatsApp signature
     block, which the model copied. Identity must be the verified WhatsApp
     number, or the guard looks up a stranger and passes.

Run: python tests/test_ai_order_dedup.py
"""

import os
import sys
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and this test never opens one.
os.environ["DB_HOST"] = "127.0.0.1"          # .env points at the live box; never dial it
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

import services.ai_order_service as aos

NOW = datetime(2026, 8, 25, 0, 28, 54)          # the duplicate's real timestamp
RECENT_CUTOFF = NOW - timedelta(hours=24)
UNPAID_CUTOFF = NOW - timedelta(days=7)

PRINTER = 142                                    # the Epson L8050's product_id
WA_PHONE = "919851527021"                        # what WhatsApp reports
SIGNATURE_PHONE = "7863938084"                   # what the model read off the chat


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _schema() -> sqlite3.Connection:
    """The four tables DEDUP_SQL touches, columns as verified against live
    n_mtm_store_db on 2026-08-25."""
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE orders (
            order_id TEXT PRIMARY KEY, customer_id INTEGER,
            offline_customer_id INTEGER, total_amount REAL,
            payment_status TEXT, order_status TEXT, created_at TEXT);
        CREATE TABLE order_items (
            item_id INTEGER PRIMARY KEY, order_id TEXT, product_id INTEGER);
        CREATE TABLE customer (
            customer_id INTEGER PRIMARY KEY, name TEXT, mobile TEXT);
        CREATE TABLE offline_customer (
            customer_id INTEGER PRIMARY KEY, name TEXT, mobile TEXT);
    """)
    return db


def _add_order(db, order_id, *, product, created, pay="pending", status=None,
               web_mobile=None, offline_mobile=None):
    """One order owned by a `customer` row (web_mobile) or an `offline_customer`
    row (offline_mobile) — the two identity tables the live schema splits people
    across."""
    cid = ocid = None
    if web_mobile:
        cid = abs(hash(order_id)) % 100000
        db.execute("INSERT INTO customer VALUES (?,?,?)", (cid, "Shankari", web_mobile))
    if offline_mobile:
        ocid = abs(hash(order_id)) % 100000 + 500000
        db.execute("INSERT INTO offline_customer VALUES (?,?,?)",
                   (ocid, "Shankari", offline_mobile))
    db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
               (order_id, cid, ocid, 29051.0, pay, status, _fmt(created)))
    db.execute("INSERT INTO order_items VALUES (?,?,?)",
               (abs(hash(order_id)) % 999999, order_id, product))


def _blocked(db, tail_digits, product=PRINTER):
    """Run the production query exactly as place_ai_order runs it."""
    row = db.execute(aos.DEDUP_SQL, {
        "tail": f"%{tail_digits}", "pid": product,
        "recent_cutoff": _fmt(RECENT_CUTOFF), "unpaid_cutoff": _fmt(UNPAID_CUTOFF),
    }).fetchone()
    return row[0] if row else None


# ── 1: the live bug — an unpaid mtm-store order must block the AI re-order ────

def test_unpaid_web_store_order_blocks():
    db = _schema()
    _add_order(db, "05976#06394", product=PRINTER, created=NOW - timedelta(minutes=3),
               pay="pending", status="PENDING", web_mobile="9851527021")

    assert _blocked(db, "9851527021") == "05976#06394", \
        "an unpaid mtm-store order for the same product must block the AI duplicate"

    # …and the number the model read off the signature block finds nobody, which
    # is exactly why identity must not come from the JSON.
    assert _blocked(db, SIGNATURE_PHONE) is None


def test_unpaid_offline_order_still_blocks():
    """The old behaviour must survive the re-key."""
    db = _schema()
    _add_order(db, "05686#06395", product=PRINTER, created=NOW - timedelta(hours=2),
               pay="pending", offline_mobile="9851527021")
    assert _blocked(db, "9851527021") == "05686#06395"


# ── 2: the guard must stay narrow — these are legitimate orders ──────────────

def test_does_not_block_legitimate_orders():
    db = _schema()
    # A different product entirely.
    _add_order(db, "A#1", product=999, created=NOW - timedelta(minutes=5),
               pay="pending", web_mobile="9851527021")
    # A rejected order — cancelled, so it blocks nothing.
    _add_order(db, "A#2", product=PRINTER, created=NOW - timedelta(minutes=5),
               pay="pending", status="REJECTED", web_mobile="9851527021")
    # Paid and older than 24h — a normal repeat sale, must go through.
    _add_order(db, "A#3", product=PRINTER, created=NOW - timedelta(days=3),
               pay="paid", web_mobile="9851527021")
    # Unpaid but past the 7-day window — stale, no longer blocks.
    _add_order(db, "A#4", product=PRINTER, created=NOW - timedelta(days=30),
               pay="pending", web_mobile="9851527021")
    # Someone else's unpaid order for the same printer.
    _add_order(db, "A#5", product=PRINTER, created=NOW - timedelta(minutes=5),
               pay="pending", web_mobile="9000000001")

    assert _blocked(db, "9851527021") is None, "narrow cases must not block a real order"

    # A paid order INSIDE 24h does block — ordering the same thing twice in a day
    # is the accident, not the repeat sale.
    _add_order(db, "A#6", product=PRINTER, created=NOW - timedelta(hours=2),
               pay="paid", web_mobile="9851527021")
    assert _blocked(db, "9851527021") == "A#6"


# ── 3: identity comes from the channel, never from the model's JSON ──────────

def _capture(json_mobile, phone, wholesaler=False):
    """Run place_ai_order against a stub DB and report which number it used for
    identity (the customer lookup + the dedup) vs delivery contact."""
    seen = {}

    class _Row:
        lastrowid = 1
        def fetchone(s): return None
        def scalar(s): return 1

    class _DB:
        def execute(s, stmt, params=None):
            if "FROM orders o" in str(stmt):
                seen["dedup_tail"] = (params or {}).get("tail")
            if "INSERT INTO orders" in str(stmt):
                seen["channel"] = params["channel"]
            return _Row()
        def commit(s): pass
        def rollback(s): pass
        def flush(s): pass

    def _cust(**k):
        seen["identity"] = k["mobile"]
        return 1

    def _addr(**k):
        seen["delivery_contact"] = k["mobile"]
        return 1

    real = (aos._fetch_product_by_sku, aos.get_product_addons,
            aos._get_or_create_offline_customer, aos._find_or_create_address,
            aos._generate_order_id)
    aos._fetch_product_by_sku = lambda sku, db: {
        "product_id": PRINTER, "name": "Epson EcoTank L8050", "sku": "25-45-84433220-142",
        "price": 28501.0, "sale_price": 0, "delivery_cost": 550.0}
    aos.get_product_addons = lambda sku, db: {"variants": [], "combos": []}
    aos._get_or_create_offline_customer = _cust
    aos._find_or_create_address = _addr
    aos._generate_order_id = lambda db, cid: "TEST#1"
    import services.wholesale_agent as wsa
    real_ws = wsa.is_marked_wholesaler
    wsa.is_marked_wholesaler = lambda db, phone: wholesaler
    try:
        aos.place_ai_order(
            {"name": "Shankari Electronics", "mobile": json_mobile,
             "address": "Ambalika Apartment", "city": "Balughat", "state": "West Bengal",
             "pincode": "733102", "product_name": "Epson EcoTank L8050",
             "sku": "25-45-84433220-142", "quantity": 1},
            _DB(), phone=phone)
    finally:
        wsa.is_marked_wholesaler = real_ws
        (aos._fetch_product_by_sku, aos.get_product_addons,
         aos._get_or_create_offline_customer, aos._find_or_create_address,
         aos._generate_order_id) = real
    return seen


def test_identity_is_the_whatsapp_number():
    seen = _capture(SIGNATURE_PHONE, WA_PHONE)
    assert seen["dedup_tail"] == "%9851527021", \
        f"dedup looked up {seen['dedup_tail']}, not the WhatsApp number"
    assert seen["identity"] == "9851527021", \
        f"customer registered under {seen['identity']} — the model's number, not the channel's"
    # The number the customer gave stays the delivery contact on the courier slip.
    assert seen["delivery_contact"] == SIGNATURE_PHONE


def test_falls_back_to_json_mobile_without_a_phone():
    """Offline callers pass no phone; identity must not silently become blank."""
    assert _capture(SIGNATURE_PHONE, None)["identity"] == SIGNATURE_PHONE
    # A junk/short phone is not an identity either — fall back rather than
    # LIKE-matching '%123' against every mobile in the table.
    assert _capture(SIGNATURE_PHONE, "123")["identity"] == SIGNATURE_PHONE



# ── 4: wholesalers are never deduped, and their chat orders book as offline ──

def test_wholesaler_skips_dedup_and_books_offline():
    """Grace Infoline / Necola (Oct 2026) re-order the same items daily with
    older orders still on credit — the dedup refused every one of them."""
    seen = _capture(SIGNATURE_PHONE, WA_PHONE, wholesaler=True)
    assert "dedup_tail" not in seen, "a wholesaler's order must not run the dedup"
    assert seen["channel"] == "offline"
    assert _capture(SIGNATURE_PHONE, WA_PHONE)["channel"] == "AI_ASSISTANT"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("\nall AI order dedup checks passed")
