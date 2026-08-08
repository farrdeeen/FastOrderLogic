"""
tests/test_pricing.py
─────────────────────
FULLY LOCAL checks on the Pricing tab's retail half. No network, no MySQL — an
in-memory SQLite stands in for the store schema, so the actual SQL in
routes/pricing.py is executed rather than mocked.

Retail is the half worth testing hardest, because unlike the wholesale book it
writes to a table this app does not own: `product_colors` is the storefront's,
an UPDATE lands in front of customers on their next page load, and the table
keeps no history of its own. The properties pinned here are the ones whose
failure would be expensive and silent:

  1. EFFECTIVE PRICE IS THE STOREFRONT'S RULE. A colour with price = 0 is not
     free — the store quotes the MRP (meta_datafeed_service._fetch_store_prices
     does exactly this). A dashboard that showed ₹0 there would have staff
     "fixing" a price that was never broken.

  2. A COLOUR IS REPRICED ONLY UNDER ITS OWN PRODUCT. color_id is a global key;
     one wrong id in a payload would silently reprice a device nobody had open.

  3. VALIDATION HAPPENS BEFORE THE FIRST WRITE. Repricing three colours must not
     be able to land as one-and-a-half because the third price was a typo.

  4. THE JOURNAL IS THE ONLY HISTORY. Every change writes what the price was
     next to what it became; that row is also what the "Updated" column reads.

  5. A NO-OP SAVE RINGS NOBODY. The version counter drives a live refresh on
     every open dashboard, so bumping it for a save that changed nothing would
     make every other browser refetch the whole page for no reason.

Run: python tests/test_pricing.py
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and every session here is redirected to SQLite.
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import routes.pricing as pricing  # noqa: E402

PASS = 0
FAIL = []


def check(label, condition):
    global PASS
    if condition:
        PASS += 1
        print(f"  ✅ {label}")
    else:
        FAIL.append(label)
        print(f"  ❌ {label}")


# ─── Schema ───────────────────────────────────────────────────────────────────
# Only the columns routes/pricing.py actually touches. product_colors mirrors the
# store's own shape as used across the codebase (color_id, product_id, name,
# price, original_price) — see services/ai_order_service.py and routes/dashboard.py.
_SQLITE_DDL = [
    """
    CREATE TABLE products (
        product_id  INTEGER PRIMARY KEY,
        name        TEXT,
        sku_id      TEXT,
        is_visible  INTEGER DEFAULT 1,
        preference  INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE product_colors (
        color_id        INTEGER PRIMARY KEY,
        product_id      INTEGER,
        name            TEXT,
        price           NUMERIC DEFAULT 0,
        original_price  NUMERIC DEFAULT 0
    )
    """,
    """
    CREATE TABLE wholesale_price (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id  INTEGER NOT NULL,
        sku_id      TEXT,
        moq         INTEGER NOT NULL DEFAULT 1,
        min_price   NUMERIC NOT NULL DEFAULT 0,
        max_price   NUMERIC NOT NULL DEFAULT 0,
        updated_by  TEXT,
        created_at  TIMESTAMP,
        updated_at  TIMESTAMP
    )
    """,
    """
    CREATE TABLE wholesale_price_meta (
        id          INTEGER PRIMARY KEY,
        version     INTEGER NOT NULL DEFAULT 0,
        updated_at  TIMESTAMP
    )
    """,
    """
    CREATE TABLE retail_price_audit (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id  INTEGER NOT NULL,
        color_id    INTEGER NOT NULL,
        old_price   NUMERIC,
        new_price   NUMERIC NOT NULL,
        updated_by  TEXT,
        created_at  TIMESTAMP
    )
    """,
]

SEED = """
INSERT INTO products (product_id, name, sku_id, is_visible, preference) VALUES
    (1, 'Handheld Scanner X1', 'SCN-X1', 1, 10),
    (2, 'Label Printer P9',    'PRN-P9', 1, 5),
    (3, 'Spare Battery',       'BAT-01', 1, 1);

-- Product 1: two real colours, one of them with no offer price (quoted at MRP).
INSERT INTO product_colors (color_id, product_id, name, price, original_price) VALUES
    (11, 1, 'Black',   14500, 16000),
    (12, 1, 'Grey',        0, 16500),
-- Product 2: the store's placeholder colour, priced normally.
    (21, 2, 'DEFAULT', 26000, 28000),
-- Product 3: nothing a customer could be charged.
    (31, 3, 'DEFAULT',     0,     0);
"""


def _statements(script):
    """Split on ';', dropping comment lines — a statement that merely *starts*
    with a comment is still a statement."""
    for raw in script.split(";"):
        body = "\n".join(
            line for line in raw.splitlines() if not line.strip().startswith("--")
        ).strip()
        if body:
            yield body


def build_db():
    engine = create_engine("sqlite://")
    Session = sessionmaker(bind=engine)
    db = Session()
    for ddl in _SQLITE_DDL:
        db.execute(text(ddl))
    for statement in _statements(SEED):
        db.execute(text(statement))
    db.execute(
        text("INSERT INTO wholesale_price_meta (id, version, updated_at) VALUES (1, 0, :n)"),
        {"n": pricing._now()},
    )
    db.commit()
    db.close()

    # Every endpoint opens its own session; hand them all the same SQLite engine.
    pricing.SessionLocal = Session
    # The real _ensure_table speaks MySQL DDL (ENGINE=InnoDB); the tables are
    # already here.
    pricing._PROVISIONED = True
    return Session


def price_of(Session, color_id):
    db = Session()
    try:
        return float(
            db.execute(
                text("SELECT price FROM product_colors WHERE color_id = :c"),
                {"c": color_id},
            ).scalar()
            or 0
        )
    finally:
        db.close()


def version_now(Session):
    db = Session()
    try:
        return pricing._read_version(db)
    finally:
        db.close()


USER = {"sub": "user_test_super"}


def run():
    Session = build_db()

    print("\n── Reading the book ──")
    page = pricing.list_products()
    by_id = {item["product_id"]: item for item in page["items"]}

    check("every product comes back with a retail list", len(page["items"]) == 3)

    scanner = by_id[1]
    black = next(v for v in scanner["retail"] if v["color_id"] == 11)
    grey = next(v for v in scanner["retail"] if v["color_id"] == 12)

    check("a colour with an offer price quotes that price",
          black["effective_price"] == 14500 and black["price"] == 14500)
    check("a colour with price 0 is quoted at MRP, not at zero",
          grey["price"] == 0 and grey["effective_price"] == 16500)
    check("MRP travels beside the offer price", black["mrp"] == 16000)
    check("the store's DEFAULT placeholder is not shown as a colour name",
          by_id[2]["retail"][0]["color"] == "")
    check("a real colour keeps its name", black["color"] == "Black")
    check("a product nobody has priced still lists its variant",
          by_id[3]["retail"][0]["effective_price"] == 0)

    print("\n── The 'no retail price' filter ──")
    unpriced = pricing.list_products(status="no_retail")
    ids = [item["product_id"] for item in unpriced["items"]]
    check("only the product with neither price nor MRP is listed", ids == [3])
    check("its total matches the rows returned", unpriced["total"] == 1)

    print("\n── Repricing ──")
    before = version_now(Session)
    result = pricing.update_retail(
        pricing.RetailBody(
            product_id=1,
            items=[
                pricing.RetailItem(color_id=11, price=13999),
                pricing.RetailItem(color_id=12, price=15250),
            ],
        ),
        user=USER,
    )
    check("both colours were written", result["changed"] == 2)
    check("the storefront row now holds the new price", price_of(Session, 11) == 13999)
    check("a colour that had no offer price gets one", price_of(Session, 12) == 15250)
    check("the response carries the repainted variants",
          {v["color_id"]: v["price"] for v in result["retail"]} == {11: 13999, 12: 15250})
    check("the version counter moved", result["version"] > before)

    db = Session()
    audit = db.execute(
        text("SELECT color_id, old_price, new_price, updated_by FROM retail_price_audit "
             "ORDER BY color_id")
    ).mappings().all()
    db.close()
    check("every change is journalled", len(audit) == 2)
    check("the journal remembers what the price was",
          float(audit[0]["old_price"]) == 14500 and float(audit[0]["new_price"]) == 13999)
    check("the journal remembers who changed it",
          audit[0]["updated_by"] == "user_test_super")

    refreshed = next(
        v for v in pricing.list_products(q="SCN-X1")["items"][0]["retail"]
        if v["color_id"] == 11
    )
    check("the list surfaces who last repriced a colour",
          refreshed["updated_by"] == "user_test_super" and refreshed["updated_at"])

    print("\n── A save that changes nothing ──")
    steady = version_now(Session)
    same = pricing.update_retail(
        pricing.RetailBody(
            product_id=1, items=[pricing.RetailItem(color_id=11, price=13999)]
        ),
        user=USER,
    )
    check("no row is rewritten", same["changed"] == 0)
    check("no dashboard is rung", version_now(Session) == steady)

    print("\n── Guards ──")
    stray_before = price_of(Session, 21)
    try:
        pricing.update_retail(
            pricing.RetailBody(
                product_id=1, items=[pricing.RetailItem(color_id=21, price=1)]
            ),
            user=USER,
        )
        check("a colour from another product is refused", False)
    except HTTPException as exc:
        check("a colour from another product is refused", exc.status_code == 400)
    check("and that other product's price is untouched",
          price_of(Session, 21) == stray_before)

    try:
        pricing.update_retail(
            pricing.RetailBody(
                product_id=1, items=[pricing.RetailItem(color_id=99, price=1)]
            ),
            user=USER,
        )
        check("an unknown colour is a 404", False)
    except HTTPException as exc:
        check("an unknown colour is a 404", exc.status_code == 404)

    try:
        pricing.update_retail(
            pricing.RetailBody(product_id=99, items=[pricing.RetailItem(color_id=11, price=1)]),
            user=USER,
        )
        check("an unknown product is a 404", False)
    except HTTPException as exc:
        check("an unknown product is a 404", exc.status_code == 404)

    # The important half of validation: the good price must not already be in the
    # table when the bad one is rejected.
    good_before = price_of(Session, 11)
    try:
        pricing.update_retail(
            pricing.RetailBody(
                product_id=1,
                items=[
                    pricing.RetailItem(color_id=11, price=12000),
                    pricing.RetailItem(color_id=12, price=-5),
                ],
            ),
            user=USER,
        )
        check("a negative price is refused", False)
    except HTTPException as exc:
        check("a negative price is refused", exc.status_code == 400)
    check("a bad price in the batch leaves the good one unwritten",
          price_of(Session, 11) == good_before)

    try:
        pricing.update_retail(pricing.RetailBody(product_id=1, items=[]), user=USER)
        check("an empty save is refused", False)
    except HTTPException as exc:
        check("an empty save is refused", exc.status_code == 400)

    try:
        pricing.update_retail(
            pricing.RetailBody(
                product_id=1,
                items=[
                    pricing.RetailItem(color_id=11, price=1)
                    for _ in range(pricing.MAX_RETAIL_ITEMS + 1)
                ],
            ),
            user=USER,
        )
        check("an oversized payload is refused", False)
    except HTTPException as exc:
        check("an oversized payload is refused", exc.status_code == 400)

    print("\n── Zero is a real value ──")
    pricing.update_retail(
        pricing.RetailBody(product_id=1, items=[pricing.RetailItem(color_id=11, price=0)]),
        user=USER,
    )
    black_again = next(
        v for v in pricing.list_products(q="SCN-X1")["items"][0]["retail"]
        if v["color_id"] == 11
    )
    check("clearing the offer price is allowed", price_of(Session, 11) == 0)
    check("and the device falls back to its MRP",
          black_again["effective_price"] == 16000)

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
