"""
tests/test_wholesale_chat_leaks.py
──────────────────────────────────
Regressions from the Grace Infoline / Necola wholesale chats (Oct 2026):
raw order JSON reaching the customer, and misspelt model names resolving to
the wrong product. Fully local. Run: python tests/test_wholesale_chat_leaks.py
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DB_HOST"] = "127.0.0.1"          # never dial the live box
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from services import ai_service as ai
from services import product_catalogue as pc

# Grace, 17 Oct 17:32 — a bare list, no fence; it went out verbatim.
GRACE = ('[{"name":"Pramod","mobile":"9810075158","pincode":"110019",'
         '"sku":"21-37-84716050-43","quantity":5,"gst_number":"07EDSPS0901R1ZQ"}]')
# Necola, 12 Oct 17:43 — fenced, sent from the cancel path.
NECOLA = ('Great! Aapka order place kar raha hoon. \n\n```json\n'
          '{"name":"Necola Technologies","mobile":"...","sku":"21-37-84716050-43",'
          '"quantity":50}\n```\nShukriya!')


def test_order_json_found_fenced_or_not():
    assert ai.extract_order_json(GRACE)["quantity"] == 5
    assert ai.extract_order_json(NECOLA)["name"] == "Necola Technologies"
    two = '[{"sku":"A","quantity":2},{"sku":"B","quantity":3}]'
    assert ai.extract_order_json(two)["items"] == [{"sku": "B", "quantity": 3}]
    # Prose with braces but no order is not an order.
    assert ai.extract_order_json("Price {approx} ₹2,250 [incl. GST]") is None


def test_strip_never_leaves_json():
    assert ai.strip_order_json(GRACE) == ""
    out = ai.strip_order_json(NECOLA)
    assert "{" not in out and "```" not in out
    assert out.startswith("Great!") and out.endswith("Shukriya!")
    assert ai.strip_order_json("Aapka order hai: ₹2,250") == "Aapka order hai: ₹2,250"


CATALOGUE = [
    {"name": "Mantra L1 MFS110 Biometric Fingerprint Scanner", "sku": "m", "in_stock": True},
    {"name": "Morpho L1 MSO 1300 E3 IDEMIA Biometric Fingerprint Scanner", "sku": "p", "in_stock": True},
    {"name": "Feitian F20 FP2 POS Android Machine", "sku": "f", "in_stock": True},
]


def test_fuzzy_names_the_misspelt_model():
    async def _cat():
        return CATALOGUE
    real, pc.get_catalogue = pc.get_catalogue, _cat
    try:
        top = lambda q, **k: asyncio.run(pc.search_products(q, 1, **k))[0]["sku"]
        assert top("marfo l1", fuzzy=True) == "p", "marfo is Morpho, not Mantra"
        assert top("mfs 110 l1", fuzzy=True) == "m"
        assert top("marfo l1") == "m", "retail (fuzzy off) must keep its old ranking"
    finally:
        pc.get_catalogue = real


def test_stale_catalogue_served_while_refreshing():
    """The hourly refresh must not sit inside a customer's reply."""
    from datetime import datetime, timedelta
    calls = []

    async def _slow_fetch():
        calls.append("fetch")
        await asyncio.sleep(0.2)
        pc._catalogue, pc._last_fetched = CATALOGUE[:1], datetime.now()

    async def _run():
        pc._catalogue, pc._last_fetched = CATALOGUE, datetime.now() - timedelta(days=1)
        t0 = asyncio.get_running_loop().time()
        got = await pc.get_catalogue()
        assert asyncio.get_running_loop().time() - t0 < 0.1, "waited on the refresh"
        assert got is CATALOGUE, "stale catalogue should be served as-is"
        await pc._bg_refresh
        assert calls == ["fetch"] and pc._catalogue == CATALOGUE[:1]

    real, pc._fetch_catalogue = pc._fetch_catalogue, _slow_fetch
    try:
        asyncio.run(_run())
    finally:
        pc._fetch_catalogue, pc._catalogue, pc._last_fetched, pc._bg_refresh = real, [], None, None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
    print("\nall wholesale chat leak checks passed")
