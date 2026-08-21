"""
tests/test_abandoned_cart.py
────────────────────────────
FULLY LOCAL checks on the abandoned-cart WhatsApp reminder. No network, no
MySQL — an in-memory SQLite stands in for the store schema, so the actual SQL in
services/abandoned_cart_poller.py is executed rather than mocked.

This feature sends a marketing template to a real customer with no human in the
loop, so the properties pinned here are the ones whose failure is expensive and
irreversible — you cannot unsend a WhatsApp message:

  1. THE THREE WINDOWS ARE ALL LOAD-BEARING. Too new (still shopping), too old
     (223 of the 372 live abandoned carts are 30+ days stale), or already
     reminded — each must be excluded by the selection query itself, because
     nothing downstream re-checks them.

  2. A CONVERTED CART IS NOT ABANDONED. Same rule as the dashboard's drop-off
     funnel: any order at or after the cart's last activity means the leftover
     items are stale, not lost. Messaging that customer contradicts the KPI and
     tells someone who just paid that they forgot to.

  3. THE CLAIM IS ATOMIC. Schedulers run in every Gunicorn worker, so two
     workers WILL select the same cart in the same second. The composite primary
     key must let exactly one of them through.

  4. A BAD PHONE NEVER REACHES META. normalize_phone('123') returns '123', not
     '', and live customer.mobile really does hold 4- and 6-digit values.

  5. THE TEMPLATE PARAMETER IS ALWAYS LEGAL. Meta rejects a parameter with a
     newline, tab, or 4+ spaces, and product names are staff-editable free text.

Run: python tests/test_abandoned_cart.py
"""

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and this test never opens one.
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

import sqlite3

from services.abandoned_cart_poller import (
    ELIGIBLE_CARTS_SQL,
    STILL_ABANDONED_SQL,
    build_cart_token,
    build_greeting_name,
    build_product_label,
    is_sendable_phone,
)

NOW = datetime(2026, 8, 21, 12, 0, 0)
DELAY_CUTOFF = NOW - timedelta(minutes=30)
FLOOR_CUTOFF = NOW - timedelta(hours=24)
COOLDOWN_CUTOFF = NOW - timedelta(days=7)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _schema() -> sqlite3.Connection:
    """The five store tables the selection query touches, columns as verified
    against live n_mtm_store_db on 2026-08-21."""
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE carts (
            cart_id INTEGER PRIMARY KEY, customer_id INTEGER,
            total_cart_price REAL, created_at TEXT, updated_at TEXT);
        CREATE TABLE cart_items (
            item_id INTEGER PRIMARY KEY, cart_id INTEGER, product_id INTEGER,
            model_id INTEGER, color_id INTEGER, quantity INTEGER,
            total_item_price REAL, added_at TEXT);
        CREATE TABLE customer (
            customer_id INTEGER PRIMARY KEY, name TEXT, mobile TEXT, email TEXT);
        CREATE TABLE orders (
            order_id TEXT PRIMARY KEY, customer_id INTEGER, created_at TEXT);
        CREATE TABLE cart_reminders (
            cart_id INTEGER NOT NULL, cart_updated_at TEXT NOT NULL,
            customer_id INTEGER, phone TEXT, status TEXT, product_label TEXT,
            wa_message_id TEXT, error TEXT, claimed_at TEXT, sent_at TEXT,
            PRIMARY KEY (cart_id, cart_updated_at));
    """)
    return db


def _add_cart(db, cart_id, *, updated, name="Test Customer", mobile="9311886444",
              items=1):
    db.execute("INSERT INTO customer VALUES (?,?,?,?)",
               (cart_id, name, mobile, None))
    db.execute("INSERT INTO carts VALUES (?,?,?,?,?)",
               (cart_id, cart_id, 100.0, _fmt(updated), _fmt(updated)))
    for i in range(items):
        db.execute("INSERT INTO cart_items VALUES (?,?,?,?,?,?,?,?)",
                   (cart_id * 100 + i, cart_id, 1, None, None, 1, 100.0, _fmt(updated)))


def _eligible(db) -> set:
    sql = ELIGIBLE_CARTS_SQL.replace(":delay_cutoff", "?").replace(":floor_cutoff", "?") \
                            .replace(":cooldown_cutoff", "?").replace(":lim", "?")
    rows = db.execute(sql, (_fmt(DELAY_CUTOFF), _fmt(FLOOR_CUTOFF),
                            _fmt(COOLDOWN_CUTOFF), 50)).fetchall()
    return {r[0] for r in rows}


# ── 1 + 2: the selection query ───────────────────────────────────────────────

def test_selection_windows():
    db = _schema()

    # 1: abandoned 2h ago, reachable, never reminded — the only sendable one.
    _add_cart(db, 1, updated=NOW - timedelta(hours=2))

    # 2: abandoned 5 minutes ago — inside the 30-minute delay, still shopping.
    _add_cart(db, 2, updated=NOW - timedelta(minutes=5))

    # 3: abandoned 40 days ago — below the 24h floor. 223 live carts look like
    #    this; without the floor the first run messages every one of them.
    _add_cart(db, 3, updated=NOW - timedelta(days=40))

    # 4: cart is empty — the store empties a cart when it converts.
    db.execute("INSERT INTO customer VALUES (4,'Empty','9311886444',NULL)")
    db.execute("INSERT INTO carts VALUES (4,4,0,?,?)",
               (_fmt(NOW - timedelta(hours=2)), _fmt(NOW - timedelta(hours=2))))

    # 5: has items, but ordered AFTER the cart's last activity → converted.
    _add_cart(db, 5, updated=NOW - timedelta(hours=3))
    db.execute("INSERT INTO orders VALUES ('ORD5',5,?)",
               (_fmt(NOW - timedelta(hours=1)),))

    # 6: ordered BEFORE this abandonment — a returning customer, still eligible.
    _add_cart(db, 6, updated=NOW - timedelta(hours=2))
    db.execute("INSERT INTO orders VALUES ('ORD6',6,?)", (_fmt(NOW - timedelta(days=9)),))

    # 7: no mobile. 131 of 372 live abandoned carts are in this state.
    _add_cart(db, 7, updated=NOW - timedelta(hours=2), mobile=None)

    # 8: reminded 2 days ago — inside the 7-day cooldown.
    _add_cart(db, 8, updated=NOW - timedelta(hours=2))
    db.execute("INSERT INTO cart_reminders (cart_id,cart_updated_at,status,claimed_at) "
               "VALUES (8,?, 'sent', ?)",
               (_fmt(NOW - timedelta(days=2)), _fmt(NOW - timedelta(days=2))))

    # 9: reminded 30 days ago, abandoned again — cooldown expired, eligible.
    _add_cart(db, 9, updated=NOW - timedelta(hours=2))
    db.execute("INSERT INTO cart_reminders (cart_id,cart_updated_at,status,claimed_at) "
               "VALUES (9,?, 'sent', ?)",
               (_fmt(NOW - timedelta(days=30)), _fmt(NOW - timedelta(days=30))))

    db.commit()
    got = _eligible(db)
    assert got == {1, 6, 9}, f"expected {{1, 6, 9}}, got {got}"


def test_still_abandoned_recheck():
    """The send-time guard. 524 of 796 live converters ordered within 30 minutes
    of last cart activity, so a cart selected at +30min can convert before the
    send — and an edit means the customer is back in the cart right now."""
    db = _schema()
    _add_cart(db, 1, updated=NOW - timedelta(hours=2))
    db.commit()
    sql = STILL_ABANDONED_SQL.replace(":cart_id", "?").replace(":cart_at", "?")
    at = _fmt(NOW - timedelta(hours=2))

    assert db.execute(sql, (1, at)).fetchone(), "should still be abandoned"

    # Ordered in the gap between selection and send.
    db.execute("INSERT INTO orders VALUES ('ORD1',1,?)", (_fmt(NOW - timedelta(minutes=1)),))
    db.commit()
    assert not db.execute(sql, (1, at)).fetchone(), "an order must cancel the send"

    # Watermark moved → the customer is active; this cycle's row is stale.
    db.execute("DELETE FROM orders")
    db.execute("UPDATE carts SET updated_at = ? WHERE cart_id = 1", (_fmt(NOW),))
    db.commit()
    assert not db.execute(sql, (1, at)).fetchone(), "a moved watermark must cancel the send"


# ── 3: the claim ─────────────────────────────────────────────────────────────

def test_claim_is_atomic_per_watermark():
    """Two Gunicorn workers, same cart, same second — the composite primary key
    is the lock, so exactly one INSERT survives."""
    db = _schema()
    at = _fmt(NOW - timedelta(hours=2))
    ins = ("INSERT OR IGNORE INTO cart_reminders "
           "(cart_id,cart_updated_at,customer_id,phone,status,claimed_at) "
           "VALUES (?,?,?,?, 'sending', ?)")

    first = db.execute(ins, (1, at, 1, "919311886444", _fmt(NOW))).rowcount
    second = db.execute(ins, (1, at, 1, "919311886444", _fmt(NOW))).rowcount
    assert (first, second) == (1, 0), f"expected one winner, got {(first, second)}"

    # A later abandonment of the SAME cart is a different watermark. `carts`
    # holds one permanently-reused row per customer, so keying on cart_id alone
    # would mean "remind this customer once, ever".
    later = db.execute(ins, (1, _fmt(NOW), 1, "919311886444", _fmt(NOW))).rowcount
    assert later == 1, "a new abandonment of the same cart must be claimable"


# ── 4: phone safety ──────────────────────────────────────────────────────────

def test_phone_guard():
    assert is_sendable_phone("919311886444")
    assert is_sendable_phone("918277074896")
    # normalize_phone returns these unchanged rather than "" — all present in
    # live customer.mobile.
    for bad in ("123", "193501", "808051887", "", None, "9311886444", "911147186444"):
        assert not is_sendable_phone(bad), f"{bad!r} must not be sendable"


# ── 5: template parameters ───────────────────────────────────────────────────

def test_product_label():
    one = [{"name": "Mantra L1 MFS110 Scanner", "model_name": None, "color_name": None}]
    assert build_product_label(one) == "Mantra L1 MFS110 Scanner"

    # DEFAULT is a placeholder variant, not something to read out loud.
    variant = [{"name": "Epson L3250", "model_name": "DEFAULT", "color_name": "Black"}]
    assert build_product_label(variant) == "Epson L3250 (Black)"

    three = one * 3
    assert build_product_label(three).endswith(" and 2 more items")
    assert build_product_label(one * 2).endswith(" and 1 more item")

    # Meta rejects newlines, tabs and 4+ consecutive spaces. Product names are
    # staff-editable, so this is a trust boundary.
    dirty = [{"name": "Morpho\tMSO 1300\n E3    IDEMIA  ", "model_name": None,
              "color_name": None}]
    label = build_product_label(dirty)
    assert label == "Morpho MSO 1300 E3 IDEMIA", repr(label)

    # Long name + count: the count must survive truncation, since it is the part
    # that stops the sentence from being factually wrong.
    long_name = [{"name": "X" * 200, "model_name": None, "color_name": None}] * 4
    out = build_product_label(long_name)
    assert out.endswith(" and 3 more items") and len(out) <= 90, f"{len(out)}: {out!r}"

    assert build_product_label([]) == "an item"


def test_greeting_name():
    assert build_greeting_name("Chinmay Kamat") == "Chinmay Kamat"
    assert build_greeting_name("JANTA CYBER CAFE") == "JANTA CYBER CAFE"
    # 5 live abandoned carts have no name at all.
    assert build_greeting_name("") == "there"
    assert build_greeting_name("   ") == "there"
    assert build_greeting_name(None) == "there"


def test_cart_token_requires_secret():
    """A missing secret must yield no token, so the caller fails the send.
    WhatsApp's in-app browser does not share storage with the browser the cart
    was built in, so an untokenised /cart link opens an EMPTY cart."""
    old = os.environ.pop("STORE_JWT_SECRET", None)
    try:
        assert build_cart_token(1042) == ""
        os.environ["STORE_JWT_SECRET"] = "test-secret-not-a-real-one"
        token = build_cart_token(1042)
        from jose import jwt
        claims = jwt.decode(token, "test-secret-not-a-real-one", algorithms=["HS256"])
        assert claims["sub"] == "1042", claims
        assert claims["exp"] > 0
    finally:
        os.environ.pop("STORE_JWT_SECRET", None)
        if old is not None:
            os.environ["STORE_JWT_SECRET"] = old


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ok  {name}")
    print("\nAll abandoned-cart checks passed.")
