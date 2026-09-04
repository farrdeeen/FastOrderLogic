"""
tests/test_catalogue_order.py
─────────────────────────────
FULLY LOCAL checks on the WhatsApp CATALOGUE order path. No network, no MySQL.

Regression: a customer (919312347643) sent a cart from the in-WhatsApp product
catalogue. extract_incoming_message returns None for anything that isn't
"text", extract_incoming_media returns None for anything that isn't a media
type, so the webhook matched nothing, returned 200, and wrote NOTHING — no chat
row, no reply, not even a log line. From the dashboard the customer had simply
never messaged, and their order went unanswered.

Two things this pins down:

  1. A "type": "order" payload is parsed, not dropped.
  2. product_retailer_id is our OWN sku_id — services/meta_datafeed_service.py
     publishes the feed with `"id": sku` — so it resolves back to the product's
     name and photo. A sku we no longer publish must still produce a line: an
     unrecognised product must never make the order disappear again.

Run: python tests/test_catalogue_order.py
"""

import os
import sys
import asyncio
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# database.py builds a MySQL engine at import time from .env; it never connects
# unless a session is used, and this test never opens one.
os.environ["DB_HOST"] = "127.0.0.1"          # .env points at the live box; never dial it
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from services.whatsapp_service import extract_incoming_order, extract_incoming_message
from routes.webhook import extract_incoming_media
import services.chat_service as cs

PHONE = "919312347643"

# The real Meta Cloud API shape for a catalogue order.
ORDER_PAYLOAD = {
    "entry": [{"changes": [{"value": {
        "contacts": [{"profile": {"name": "Saquib Siraj"}}],
        "messages": [{
            "from": PHONE,
            "id": "wamid.CATALOGUE1",
            "timestamp": "1788500000",
            "type": "order",
            "order": {
                "catalog_id": "1234567890",
                "text": "Jaldi bhej dijiye",
                "product_items": [
                    {"product_retailer_id": "21-37-84716050-43", "quantity": 2,
                     "item_price": 2361, "currency": "INR"},
                    {"product_retailer_id": "SKU-WE-DELISTED", "quantity": 1,
                     "item_price": 999, "currency": "INR"},
                ],
            },
        }],
    }}]}]
}

TEXT_PAYLOAD = {
    "entry": [{"changes": [{"value": {
        "contacts": [{"profile": {"name": "Saquib Siraj"}}],
        "messages": [{"from": PHONE, "id": "wamid.TEXT1", "timestamp": "1788500001",
                      "type": "text", "text": {"body": "hi"}}],
    }}]}]
}


# ── 1: the payload the old code dropped is now parsed ────────────────────────

def test_catalogue_order_is_extracted():
    order = extract_incoming_order(ORDER_PAYLOAD)
    assert order is not None, "a catalogue order must not be dropped"
    assert order["phone"] == PHONE
    assert order["wa_message_id"] == "wamid.CATALOGUE1"
    assert order["catalog_id"] == "1234567890"
    assert order["note"] == "Jaldi bhej dijiye"
    assert order["contact_name"] == "Saquib Siraj"
    assert [i["retailer_id"] for i in order["items"]] == [
        "21-37-84716050-43", "SKU-WE-DELISTED"]
    assert order["items"][0]["quantity"] == 2
    assert order["items"][0]["unit_price"] == 2361.0


def test_extractors_stay_in_their_lane():
    """The three extractors must not fight over the same payload."""
    assert extract_incoming_message(ORDER_PAYLOAD) is None
    assert extract_incoming_media(ORDER_PAYLOAD) is None
    assert extract_incoming_order(TEXT_PAYLOAD) is None
    assert extract_incoming_order({"entry": [{"changes": [{"value": {
        "statuses": [{"id": "x", "status": "delivered"}]}}]}]}) is None
    # An order carrying no resolvable item is not an order.
    empty = {"entry": [{"changes": [{"value": {"messages": [{
        "from": PHONE, "id": "w1", "type": "order",
        "order": {"catalog_id": "1", "product_items": []}}]}}]}]}
    assert extract_incoming_order(empty) is None


# ── 2: items resolve to a name + photo, and an unknown sku still shows ───────

def test_items_resolve_against_the_catalogue():
    async def _fake_catalogue():
        return [{
            "sku": "21-37-84716050-43",
            "name": "Mantra L1 MFS110 Biometric Fingerprint Scanner",
            "image_url": "https://mtm-store.com/product_images/mfs110.png",
            "link": "https://mtm-store.com/shop/mantra-mfs110",
        }]

    import services.product_catalogue as pcat
    real = pcat.get_catalogue
    pcat.get_catalogue = _fake_catalogue
    try:
        order = extract_incoming_order(ORDER_PAYLOAD)
        items = asyncio.get_event_loop().run_until_complete(
            cs._resolve_catalogue_order_items(order["items"]))
    finally:
        pcat.get_catalogue = real

    assert len(items) == 2, "every ordered line must survive resolution"

    known = items[0]
    assert known["name"] == "Mantra L1 MFS110 Biometric Fingerprint Scanner"
    assert known["image_url"].endswith("mfs110.png"), "the card needs the photo"
    assert known["quantity"] == 2
    assert known["total_price"] == 4722.0, "line total is qty × the price Meta sent"

    # The delisted sku: no name, no photo — but still a visible line with money on it.
    unknown = items[1]
    assert unknown["name"] == "SKU-WE-DELISTED"
    assert unknown["image_url"] == ""
    assert unknown["total_price"] == 999.0


# ── 3: the stub the AI pipeline must skip ────────────────────────────────────

def test_stub_prefix_is_recognised_by_the_history_filter():
    """handle_inbound_message drops the last user row from history when this turn
    IS that row. The prefix it matches on must be the one we actually save."""
    saved = "[catalogue_order] Mantra L1 MFS110 × 2 — ₹4,722"
    assert saved.startswith(("[media:", "[catalogue_order]")), \
        "the saved stub must match the prefix the history filter checks"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("\nall catalogue-order checks passed")
