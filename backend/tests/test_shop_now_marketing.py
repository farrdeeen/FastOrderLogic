"""
tests/test_shop_now_marketing.py
────────────────────────────────
FULLY LOCAL checks on the staff-initiated `shop_now` marketing template (the
chat sidebar's "+" button). No network, no DB, no WhatsApp.

What makes this worth pinning: the send is irreversible and goes to a customer.
There is no draft state, no recall, and the number may belong to someone who has
never written to us. So every guard has to hold *before* anything leaves:

  1. THE PREVIEW IS THE MESSAGE. Staff approve a card on screen and the template
     goes out with those params. Both are built by _shop_now_fields() and nowhere
     else — if that function is ever forked, the thing approved and the thing sent
     stop being the same thing.

  2. PRICE PARITY WITH THE AFFILIATE FLOW. affiliate_lead_poller quotes product +
     delivery. The same product advertised at two prices depending on which flow
     sent it is a customer-facing contradiction, so the arithmetic is pinned here.

  3. META REJECTS DIRTY PARAMS. A template parameter carrying a newline, tab or
     4+ consecutive spaces is refused by the API — the send fails at Meta, after
     the staffer has already hit the button.

  4. INCOMPLETE PRODUCTS DO NOT SEND. A catalogue row with no photo, price or slug
     cannot fill the template; that has to be a refusal with a readable reason,
     not a half-built card. But "incomplete" must mean the same thing on both
     steps: the product picker resolves its thumbnails through
     get_product_images_by_sku, which falls back to the product_images table, so
     the preview has to look there too. It once didn't, and a product with a DB
     photo but no catalogue photo showed staff a thumbnail, then dead-ended at the
     preview with Send greyed out and no way forward.

  5. NO GUARD MAY DEPEND ON THE DATABASE. Phone, product and completeness are all
     checked before the first DB call, so a bad request can never create a chat
     session as a side effect. The tests below pass a db that detonates on use.
     The blind spot in that: SQL the guards never reach is SQL nothing here runs.
     The preview shipped selecting `customer_name` off chat_sessions, which is a
     DERIVED field and not a column, so every preview 500'd and the dialog could
     not be got past — with every test above still green. Hence section 7.

  6. A DOUBLE-CLICK IS NOT TWO MESSAGES. Scoped to the same product, so sending a
     second, different product straight after still works.

  7. THE PREVIEW'S SQL RUNS AGAINST THE REAL COLUMN SET. Built here in SQLite from
     the columns production actually has (verified against the live schema), so a
     query naming a field that isn't there fails in this file rather than on a
     staffer's screen.

Run: python tests/test_shop_now_marketing.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import text  # noqa: E402

import routes.chat as chat  # noqa: E402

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


def expect_http(label, status, fn):
    try:
        asyncio.run(fn())
        check(label, False)
    except HTTPException as exc:
        check(label, exc.status_code == status)


class ExplodingDB:
    """Any DB access is a test failure: the guards must not need one."""

    def execute(self, *_a, **_kw):
        raise AssertionError("database touched before the request was validated")


# The columns chat_sessions ACTUALLY has, read off the live table on 2026-08-09.
# `customer_name` is deliberately absent — it is derived from the customer /
# offline_customer tables, and believing otherwise is what broke the preview.
LIVE_CHAT_SESSION_COLUMNS = [
    "id", "phone_number", "customer_id", "offline_customer_id", "wa_contact_name",
    "last_message", "last_message_at", "status", "created_at", "updated_at",
    "is_human", "flag", "preferred_language", "last_followup_at",
    "current_product_sku", "current_product_name", "lead_source", "affiliate_name",
    "affiliate_lead_id", "interaction_style", "style_score", "wholesale_sku",
    "wholesale_qty", "wholesale_stage", "wholesale_unit_price",
    "wholesale_free_delivery", "indiamart_lead_id",
]


def sqlite_sessions_db(rows=()):
    """A chat_sessions table with production's exact columns, via SQLAlchemy.

    SQLite, so it runs anywhere — the point is the COLUMN SET, not the engine.
    Any query naming a field production does not have fails here too.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite://")
    db = sessionmaker(bind=engine)()
    cols = ", ".join(
        f"{c} INTEGER PRIMARY KEY" if c == "id" else f"{c} TEXT"
        for c in LIVE_CHAT_SESSION_COLUMNS
    )
    db.execute(text(f"CREATE TABLE chat_sessions ({cols})"))
    for sid, phone, wa_name in rows:
        db.execute(
            text(
                "INSERT INTO chat_sessions (id, phone_number, wa_contact_name) "
                "VALUES (:i, :p, :w)"
            ),
            {"i": sid, "p": phone, "w": wa_name},
        )
    db.commit()
    return db


# A catalogue row in the shape services/product_catalogue._normalise_product emits.
SCANNER = {
    "id": 1,
    "name": "Handheld Scanner X1",
    "sku": "SCN-X1",
    "slug": "handheld-scanner-x1",
    "price_amount": 16000.0,      # MRP, because on_sale is True
    "sale_price_amount": 14500.0,  # what the customer actually pays
    "on_sale": True,
    "delivery_cost": 150.0,
    "image_url": "https://store.example/uploads/scanner.png",
    "og_image_url": "https://store.example/product_images/scanner_sq.png",
    "link": "https://store.example/shop/handheld-scanner-x1",
}

PRINTER = {
    "id": 2,
    "name": "Label\tPrinter    P9\n",  # deliberately dirty
    "sku": "prn-p9",
    "slug": "label-printer-p9",
    "price_amount": 26000.0,
    "sale_price_amount": None,
    "on_sale": False,
    "delivery_cost": None,
    "image_url": "https://store.example/uploads/printer.png",
    "og_image_url": "",
    "link": "https://store.example/shop/label-printer-p9",
}

BROKEN = {
    "id": 3,
    "name": "Spare Battery",
    "sku": "BAT-01",
    "slug": "",
    "price_amount": None,
    "sale_price_amount": None,
    "on_sale": False,
    "delivery_cost": None,
    "image_url": "",
    "og_image_url": "",
    "link": "",
}

# Sendable in every respect EXCEPT that the catalogue carries no photo for it —
# the shape that used to dead-end at the preview. Its photo lives in the
# product_images table, which is where the picker already found the thumbnail.
NO_CATALOGUE_PHOTO = {
    "id": 4,
    "name": "Barcode Ribbon R2",
    "sku": "RBN-R2",
    "slug": "barcode-ribbon-r2",
    "price_amount": 900.0,
    "sale_price_amount": None,
    "on_sale": False,
    "delivery_cost": 0,
    "image_url": "",
    "og_image_url": "",
    "link": "https://store.example/shop/barcode-ribbon-r2",
}

CATALOGUE = [SCANNER, PRINTER, BROKEN, NO_CATALOGUE_PHOTO]

# Stands in for the product_images table. BROKEN is absent on purpose: a product
# with no photo anywhere must still be refused.
DB_PHOTOS = {"RBN-R2": ["https://store.example/product_images/ribbon.png"]}


async def _fake_catalogue(*_a, **_kw):
    return CATALOGUE


async def _fake_images_by_sku(sku, product_name=""):
    return list(DB_PHOTOS.get(sku, []))


def _fake_public_url(raw_url):
    # The real one rewrites paths onto the store root; identity keeps this test
    # local and independent of how the host is configured.
    return raw_url


def run():
    import services.product_catalogue as catalogue_module

    catalogue_module.get_catalogue = _fake_catalogue
    catalogue_module.get_product_images_by_sku = _fake_images_by_sku
    catalogue_module.public_product_image_url = _fake_public_url

    print("\n── Template parameters Meta will accept ──")
    check("newlines are flattened", "\n" not in chat._template_safe("a\nb"))
    check("tabs are flattened", "\t" not in chat._template_safe("a\tb"))
    check("4+ spaces collapse", chat._template_safe("a     b") == "a b")
    check("a 2-space gap is left alone", chat._template_safe("a  b") == "a  b")
    check("surrounding whitespace is trimmed", chat._template_safe("  hi  ") == "hi")
    check(
        "a dirty product name comes out clean",
        chat._shop_now_fields(PRINTER)["product_name"] == "Label Printer P9",
    )

    print("\n── The card staff approve ──")
    fields = chat._shop_now_fields(SCANNER)
    check("the sale price wins over the MRP, and delivery is added",
          fields["offer_price"] == "₹14,650")
    check("a product with no delivery cost quotes the price alone",
          chat._shop_now_fields(PRINTER)["offer_price"] == "₹26,000")
    check("the header image is the catalogue's primary photo",
          fields["image_url"] == SCANNER["image_url"])
    check("'View Details' points at the product page",
          fields["view_details_suffix"] == "handheld-scanner-x1")
    check("'Order Now' goes straight to buy",
          fields["order_now_suffix"] == "handheld-scanner-x1?buy=1")
    check("no affiliate lead token rides along on a staff send",
          "lt=" not in fields["order_now_suffix"] + fields["view_details_suffix"])
    check("a complete product reports nothing missing", fields["missing"] == [])

    broken = chat._shop_now_fields(BROKEN)
    check("an incomplete product names everything it lacks",
          set(broken["missing"]) == {"image", "price", "product page"})
    check("and builds no half-formed button URL", broken["order_now_suffix"] == "")

    print("\n── The photo the header carries ──")
    check("the catalogue photo wins when there is one",
          asyncio.run(chat._shop_now_image_url(SCANNER)) == SCANNER["image_url"])

    ribbon_photo = asyncio.run(chat._shop_now_image_url(NO_CATALOGUE_PHOTO))
    check("a product with no catalogue photo falls back to product_images",
          ribbon_photo == DB_PHOTOS["RBN-R2"][0])
    check("so the picker's thumbnail no longer dead-ends at the preview",
          chat._shop_now_fields(NO_CATALOGUE_PHOTO, ribbon_photo)["missing"] == [])
    check("and that photo is what the template header will carry",
          chat._shop_now_fields(NO_CATALOGUE_PHOTO, ribbon_photo)["image_url"]
          == ribbon_photo)
    check("a product with no photo anywhere is still refused",
          asyncio.run(chat._shop_now_image_url(BROKEN)) == ""
          and "image" in chat._shop_now_fields(BROKEN, "")["missing"])

    print("\n── Finding the product ──")
    found = asyncio.run(chat._resolve_catalogue_product(product_id="2"))
    check("a product id matches", (found or {}).get("sku") == "prn-p9")
    found = asyncio.run(chat._resolve_catalogue_product(sku="SCN-X1"))
    check("a SKU matches", (found or {}).get("id") == 1)
    found = asyncio.run(chat._resolve_catalogue_product(sku="PRN-P9"))
    check("SKU matching ignores case", (found or {}).get("id") == 2)
    check("an unknown SKU finds nothing",
          asyncio.run(chat._resolve_catalogue_product(sku="NOPE")) is None)
    check("an empty request finds nothing",
          asyncio.run(chat._resolve_catalogue_product()) is None)

    print("\n── Guards, none of which may touch the database ──")
    db = ExplodingDB()

    expect_http(
        "a short number is refused", 400,
        lambda: chat.send_shop_now_marketing(
            chat.ShopNowSendPayload(phone="12345", sku="SCN-X1"), db=db
        ),
    )
    expect_http(
        "an empty number is refused", 400,
        lambda: chat.send_shop_now_marketing(
            chat.ShopNowSendPayload(phone="", sku="SCN-X1"), db=db
        ),
    )
    expect_http(
        "letters are not a phone number", 400,
        lambda: chat.send_shop_now_marketing(
            chat.ShopNowSendPayload(phone="not a number", sku="SCN-X1"), db=db
        ),
    )
    expect_http(
        "an unknown product is a 404", 404,
        lambda: chat.send_shop_now_marketing(
            chat.ShopNowSendPayload(phone="9311886444", sku="NOPE"), db=db
        ),
    )
    expect_http(
        "a product that cannot fill the template is refused", 400,
        lambda: chat.send_shop_now_marketing(
            chat.ShopNowSendPayload(phone="9311886444", sku="BAT-01"), db=db
        ),
    )

    # The reason has to be readable: whoever hit Send is the one who must fix it.
    try:
        asyncio.run(
            chat.send_shop_now_marketing(
                chat.ShopNowSendPayload(phone="9311886444", sku="BAT-01"), db=db
            )
        )
        check("the refusal says what is missing", False)
    except HTTPException as exc:
        check("the refusal says what is missing",
              "image" in exc.detail and "price" in exc.detail)

    print("\n── The preview's lookup, against production's real columns ──")
    db = sqlite_sessions_db(rows=[(2337, "918603344411", "Chandan")])

    found = chat._existing_conversation(db, "918603344411")
    check("a number that already has a chat is reported, not 500'd",
          (found or {}).get("session_id") == 2337)
    check("and falls back to the WhatsApp name when nothing is saved",
          (found or {}).get("name") == "Chandan")
    check("a number with no chat starts a new one",
          chat._existing_conversation(db, "919000000001") is None)

    # The regression itself: the shipped query named a field chat_sessions has
    # never had, so it threw on every call — including for brand-new numbers.
    try:
        db.execute(
            text("SELECT id, phone_number, wa_contact_name, customer_name "
                 "FROM chat_sessions WHERE phone_number = :ph"),
            {"ph": "918603344411"},
        ).first()
        check("selecting customer_name off chat_sessions is caught here", False)
    except Exception:
        db.rollback()
        check("selecting customer_name off chat_sessions is caught here", True)
    db.close()

    print("\n── The double-click guard ──")

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    class RecentDB:
        def __init__(self, rows):
            self.rows = rows

        def execute(self, *_a, **_kw):
            return FakeResult(self.rows)

    same = RecentDB([json.dumps({"flow": "operator_shop_now", "sku": "SCN-X1"})])
    other = RecentDB([json.dumps({"flow": "operator_shop_now", "sku": "PRN-P9"})])
    junk = RecentDB(["not json at all", None])

    check("the same product moments ago is blocked",
          chat._recent_shop_now_sku(same, 1, "SCN-X1") is True)
    check("a different product is allowed straight after",
          chat._recent_shop_now_sku(other, 1, "SCN-X1") is False)
    check("an unreadable meta blob never blocks a send",
          chat._recent_shop_now_sku(junk, 1, "SCN-X1") is False)
    check("a product with no SKU skips the check entirely",
          chat._recent_shop_now_sku(ExplodingDB(), 1, "") is False)

    print("\n── Meta's error messages reach the staffer ──")
    from services.whatsapp_service import extract_error_detail, looks_like_not_on_whatsapp

    class FakeResponse:
        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    class FakeWaError(Exception):
        def __init__(self, body):
            super().__init__("Client error '400 Bad Request'")
            self.response = FakeResponse(body)

    pacing = FakeWaError({"error": {"code": 131049, "message": "Message failed to send because of pacing"}})
    detail = extract_error_detail(pacing)
    check("Meta's pacing cap is reported with its code",
          "131049" in detail and "pacing" in detail.lower())
    check("and is not mistaken for a dead number",
          looks_like_not_on_whatsapp(pacing) is False)

    dead = FakeWaError({"error": {"code": 131026, "message": "Receiver is incapable"}})
    check("a number that is not on WhatsApp is recognised",
          looks_like_not_on_whatsapp(dead) is True)
    check("an exception with no response falls back to its own text",
          extract_error_detail(RuntimeError("boom")) == "boom")

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
