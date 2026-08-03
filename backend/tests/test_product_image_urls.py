"""
tests/test_product_image_urls.py
────────────────────────────────
FULLY LOCAL checks that every consumer of a product image builds the SAME URL.
No DB, no network.

The bug this exists to prevent, found 2026-08-04:

  services/product_catalogue.py knew that mtm-store serves product photos from
  the site ROOT (/product_images/…, /uploads/…) and that "/api/static" 404s — it
  even says so in a comment. services/meta_datafeed_service.py did not, and built
  every feed image_link under /api/static on its own.

  Measured against the live store: 0 of 10 product images were fetchable via the
  datafeed's URL, 10 of 10 via the catalogue's. So Meta was being handed a
  catalogue of dead image links, while the identical photo sent to a customer
  over WhatsApp arrived fine — which is exactly why nobody noticed.

The failure is silent in both directions that matter: Meta drops products with
unfetchable images, and the marketing image model quietly falls back to
generating from the product NAME, which looks like a bad AI rather than a 404.

So the property under test is not "the URL is right" but "there is only one
answer" — three consumers, one function.

Run:  backend$ python3 tests/test_product_image_urls.py
"""

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASS, FAIL = 0, []


def check(name: str, cond: bool, detail: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


# ── Stub the media service product_catalogue imports (no filesystem needed) ────
media_stub = types.ModuleType("services.chat_media_service")
media_stub.media_public_url = lambda path: f"https://dash.example/{path}"
media_stub.save_media_bytes = lambda *a, **k: {}
sys.modules["services.chat_media_service"] = media_stub

# database is imported by meta_datafeed_service at module scope.
db_stub = types.ModuleType("database")
db_stub.SessionLocal = lambda: None
sys.modules["database"] = db_stub

from services.product_catalogue import (  # noqa: E402
    _STORE_URL, public_product_image_url,
)
from services.meta_datafeed_service import _absolute_image_url  # noqa: E402

# The two real stored path shapes, taken from production rows.
PRODUCT_IMAGES = "/product_images/6dbd5ace0d9f492882bcce295831e408_finger_scanner_2.avif"
UPLOADS = "/uploads/products/137/primary-9213cf1734674f15a12e0b7c780879d6.png"


def run():
    print("── The datafeed must agree with the WhatsApp agent ──")

    for label, stored in (("product_images", PRODUCT_IMAGES), ("uploads", UPLOADS)):
        check(f"{label}: datafeed and catalogue produce the identical URL",
              _absolute_image_url(stored) == public_product_image_url(stored),
              f"{_absolute_image_url(stored)} != {public_product_image_url(stored)}")

    print("\n── …and never under /api/static, which 404s for every shape ──")

    for label, stored in (("product_images", PRODUCT_IMAGES), ("uploads", UPLOADS)):
        built = _absolute_image_url(stored)
        check(f"{label}: feed image_link is not under /api/static",
              "/api/static" not in built, built)
        check(f"{label}: it hangs off the store root",
              built == f"{_STORE_URL}{stored}", built)

    print("\n── Shapes the normaliser has to keep handling ──")

    check("an already-absolute URL is passed through untouched",
          public_product_image_url("https://cdn.example.com/a.png")
          == "https://cdn.example.com/a.png")
    check("empty stays empty (callers treat '' as 'no reference image')",
          public_product_image_url("") == "" and public_product_image_url(None) == "")
    check("a media/product_images/ path drops the media/ segment",
          public_product_image_url("media/product_images/x.png")
          == f"{_STORE_URL}/product_images/x.png",
          public_product_image_url("media/product_images/x.png"))
    check("dashboard-hosted media/ still routes to the media host, not the store",
          public_product_image_url("media/chat/products/y.png")
          == "https://dash.example/media/chat/products/y.png",
          public_product_image_url("media/chat/products/y.png"))
    check("a path with no leading slash is handled the same way",
          public_product_image_url("product_images/z.png")
          == f"{_STORE_URL}/product_images/z.png")

    print("\n── The marketing agents read through the same function ──")

    import services.marketing.products as mkt_products
    check("services/marketing/products.py uses the shared normaliser, not its own",
          mkt_products._absolute is public_product_image_url)

    print(f"\n{'=' * 58}\n{PASS} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:", *FAIL, sep="\n  - ")
        sys.exit(1)
    print("ALL GREEN ✅")


if __name__ == "__main__":
    run()
