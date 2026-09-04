"""
tests/test_ai_order_stock.py
────────────────────────────
FULLY LOCAL checks on the AI out-of-stock guard. In-memory SQLite stands in for
the store schema, so the real STOCK_SQL from services/ai_order_service.py runs
rather than a mock.

Stock lives in product_colors.stock_quantity, one row per colour. Two things
this pins down:

  1. A product is out of stock only when EVERY colour row is 0. Summing is not
     cosmetic — 'Real Time Face Detection' has a Silver row at 0 and White rows
     beside it; checking one row would refuse a product we can ship.
  2. NO colour row means unknown, not zero. The misc/legacy products that have
     never had one must stay sellable, or the fallback path in place_ai_order
     (SKU not found → misc product) becomes an automatic refusal.

Run: python tests/test_ai_order_stock.py
"""

import os
import sys
import sqlite3
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and this test never opens one.
os.environ["DB_HOST"] = "127.0.0.1"          # .env points at the live box; never dial it
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

import services.ai_order_service as aos

FACE_DETECT = 16      # Silver 0 + White 0 + White 0  → out of stock
POWER_BANK  = 153     # a single colour row at 10     → in stock
MIXED       = 900     # one colour at 0, another at 4 → in stock
MISC        = 999     # no colour row at all          → unknown


def _schema() -> sqlite3.Connection:
    """product_colors as verified against live n_mtm_store_db on 2026-09-04."""
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE product_colors (
            color_id INTEGER PRIMARY KEY, product_id INTEGER, model_id INTEGER,
            name TEXT, stock_quantity INTEGER, price REAL,
            original_price REAL, threshold INTEGER);
        INSERT INTO product_colors (color_id, product_id, name, stock_quantity, price) VALUES
            (1, 16,  'Silver',  0,  1100.0),
            (2, 16,  'White',   0,  4590.0),
            (3, 16,  'White',   0,  2890.0),
            (4, 153, 'Default', 10, 1491.0),
            (5, 900, 'Black',   0,  999.0),
            (6, 900, 'Blue',    4,  999.0);
    """)
    return db


def _on_hand(db, product_id):
    """Run the production query exactly as stock_for_product runs it, then apply
    its own unknown-vs-zero rule."""
    row = db.execute(aos.STOCK_SQL, {"pid": product_id}).fetchone()
    on_hand, colour_rows = row
    return None if not colour_rows else int(on_hand or 0)


# ── 1: the SQL itself ────────────────────────────────────────────────────────

def test_stock_sums_every_colour_row():
    db = _schema()
    assert _on_hand(db, FACE_DETECT) == 0, "all colour rows at 0 → out of stock"
    assert _on_hand(db, POWER_BANK) == 10
    assert _on_hand(db, MIXED) == 4, \
        "one colour at 0 must not condemn a product whose other colour has units"


def test_no_colour_row_is_unknown_not_zero():
    assert _on_hand(_schema(), MISC) is None, \
        "a product with no colour row must stay sellable, not be refused as 0"


# ── 2: the guard inside place_ai_order ───────────────────────────────────────

def _place(product_id, *, stock_db):
    """place_ai_order with everything but the stock lookup stubbed out. Returns
    the result dict, plus whether the order actually reached the INSERT."""
    inserted = {"orders": False}

    class _Row:
        lastrowid = 1
        def fetchone(s): return None
        def scalar(s): return 1

    class _DB:
        def execute(s, stmt, params=None):
            sql = str(stmt)
            if "FROM product_colors" in sql:
                return _StockRow(_on_hand(stock_db, (params or {}).get("pid")))
            if "INSERT INTO orders" in sql:
                inserted["orders"] = True
            return _Row()
        def commit(s): pass
        def rollback(s): pass
        def flush(s): pass

    class _StockRow:
        """What SQLAlchemy hands back for STOCK_SQL: .on_hand and .colour_rows."""
        def __init__(s, on_hand):
            s.on_hand     = 0 if on_hand is None else on_hand
            s.colour_rows = 0 if on_hand is None else 1
        def fetchone(s): return s

    real = (aos._fetch_product_by_sku, aos.get_product_addons,
            aos._get_or_create_offline_customer, aos._find_or_create_address,
            aos._generate_order_id)
    aos._fetch_product_by_sku = lambda sku, db: {
        "product_id": product_id, "name": "Real Time Face Detection",
        "price": 1100.0, "sale_price": 0, "delivery_cost": 0.0}
    aos.get_product_addons = lambda sku, db: {"variants": [], "combos": []}
    aos._get_or_create_offline_customer = lambda **k: 1
    aos._find_or_create_address = lambda **k: 1
    aos._generate_order_id = lambda db, cid: "TEST#1"
    try:
        result = aos.place_ai_order(
            {"name": "Ramesh", "mobile": "9851527021", "address": "12 MG Road",
             "city": "Patna", "state": "Bihar", "pincode": "800001",
             "product_name": "Real Time Face Detection", "sku": "6-8-12333-16",
             "quantity": 1},
            _DB(), phone="919851527021")
    finally:
        (aos._fetch_product_by_sku, aos.get_product_addons,
         aos._get_or_create_offline_customer, aos._find_or_create_address,
         aos._generate_order_id) = real
    return result, inserted["orders"]


def test_zero_stock_refuses_the_order_before_any_write():
    result, inserted = _place(FACE_DETECT, stock_db=_schema())
    assert result["out_of_stock"] is True
    assert result["success"] is False
    assert result["order_id"] is None
    assert not inserted, "an out-of-stock order must not write an orders row"
    assert "Real Time Face Detection" in result["message"], \
        "the customer must be told WHICH item is unavailable"


def test_stocked_product_still_orders():
    result, inserted = _place(POWER_BANK, stock_db=_schema())
    assert result["success"] is True, result.get("message")
    assert inserted

    # …and so does one whose stock we simply don't know.
    result, inserted = _place(MISC, stock_db=_schema())
    assert result["success"] is True, result.get("message")
    assert inserted


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("\nall AI order stock checks passed")
