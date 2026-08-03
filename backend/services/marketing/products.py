"""
services/marketing/products.py
──────────────────────────────
One place that reads the product catalogue for the marketing suite.

Why this is its own module rather than staying inside tools/analytics.py: the
catalogue is now read by two callers with the same correctness requirement —
the `list_products` tool the agents call, and the product picker the admin uses
to say "make content about THESE items". If those two drifted, a human could
select a product the agent then reports as non-existent, which is precisely the
confusion the "never invent a product" rule exists to prevent.

Visibility is the rule that must not drift: hidden products are excluded
everywhere, so neither an agent nor an admin can build a campaign around
something the store has taken off sale.

Image URLs come back absolute. In the database they are root-relative
(/product_images/…, /uploads/products/…), which is fine for the dashboard's own
<img> tags but not for the two consumers that matter here: the image model, which
fetches the reference picture from the public internet, and the picker's
thumbnails.

URLs are built by services/product_catalogue.py::public_product_image_url, which
is the same function the WhatsApp agent uses to send a customer a product photo.
That matters because a URL the image model cannot fetch does not fail loudly — it
silently drops the reference image and the render goes back to guessing from the
product's name, which reads as "the AI drew the wrong product" rather than as a
broken link.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import bindparam, text

from database import SessionLocal
from services.product_catalogue import public_product_image_url as _absolute

logger = logging.getLogger(__name__)


# The price/image joins mirror meta_datafeed_service._fetch_store_prices and
# _fetch_product_images: cheapest live colour price, lowest-id image as the hero.
_BASE_SQL = (
    "SELECT p.product_id, p.name, p.model_number, p.brand, p.short_description, "
    "       pc.price, pi.image_url "
    "FROM products p "
    "LEFT JOIN (SELECT product_id, "
    "                  MIN(COALESCE(NULLIF(price,0), NULLIF(original_price,0))) AS price "
    "           FROM product_colors "
    "           WHERE product_id IS NOT NULL AND (price > 0 OR original_price > 0) "
    "           GROUP BY product_id) pc ON pc.product_id = p.product_id "
    "LEFT JOIN (SELECT pim.product_id, pim.image_url FROM product_images pim "
    "           JOIN (SELECT product_id, MIN(image_id) AS image_id FROM product_images "
    "                 WHERE image_url IS NOT NULL AND image_url <> '' "
    "                 GROUP BY product_id) f ON f.image_id = pim.image_id) pi "
    "       ON pi.product_id = p.product_id "
    "WHERE COALESCE(p.is_visible, 1) = 1 AND p.name IS NOT NULL AND p.name <> ''"
)

MAX_LIMIT = 100


def _row_to_product(row: Any) -> Dict[str, Any]:
    return {
        "product_id": row["product_id"],
        "name": row["name"],
        "model": row["model_number"],
        "brand": row["brand"],
        "short_description": row["short_description"],
        "price_inr": float(row["price"]) if row["price"] is not None else None,
        "image_url": _absolute(row["image_url"] or ""),
    }


def search(query: str = "", limit: int = 15) -> List[Dict[str, Any]]:
    """Visible catalogue products matching `query`, best-preference first."""
    limit = max(1, min(int(limit or 15), MAX_LIMIT))
    sql = _BASE_SQL
    params: Dict[str, Any] = {"limit": limit}
    query = (query or "").strip()
    if query:
        sql += " AND (p.name LIKE :q OR p.model_number LIKE :q OR p.brand LIKE :q)"
        params["q"] = f"%{query}%"
    sql += " ORDER BY COALESCE(p.preference, 0) DESC, p.name ASC LIMIT :limit"

    db = SessionLocal()
    try:
        rows = db.execute(text(sql), params).mappings().all()
    finally:
        db.close()
    return [_row_to_product(r) for r in rows]


def by_ids(product_ids: Sequence[Any]) -> List[Dict[str, Any]]:
    """Resolve explicit product ids, preserving the caller's order.

    Order is preserved because the admin's first pick is the one the agent should
    lead with, and re-sorting here would quietly discard that intent.
    """
    wanted = []
    for raw in product_ids or []:
        try:
            wanted.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not wanted:
        return []
    wanted = wanted[:MAX_LIMIT]

    stmt = text(_BASE_SQL + " AND p.product_id IN :ids").bindparams(
        bindparam("ids", expanding=True)
    )
    db = SessionLocal()
    try:
        rows = db.execute(stmt, {"ids": wanted}).mappings().all()
    finally:
        db.close()

    found = {r["product_id"]: _row_to_product(r) for r in rows}
    return [found[pid] for pid in wanted if pid in found]


def find_one(reference: str) -> Optional[Dict[str, Any]]:
    """Best match for a free-text product reference an agent wrote.

    The agent names a product in prose ("DaSh Portable Smart Projector"); this
    turns that back into the catalogue row so the real photograph can be used as
    the image model's reference. An exact name or model match wins over a partial
    one, because "Mix 2" must not resolve to "Mix 2000".
    """
    reference = (reference or "").strip()
    if not reference:
        return None

    db = SessionLocal()
    try:
        exact = db.execute(
            text(_BASE_SQL + " AND (p.name = :ref OR p.model_number = :ref) LIMIT 1"),
            {"ref": reference},
        ).mappings().first()
        if exact:
            return _row_to_product(exact)
        loose = db.execute(
            text(
                _BASE_SQL
                + " AND (p.name LIKE :q OR p.model_number LIKE :q) "
                "ORDER BY COALESCE(p.preference, 0) DESC, CHAR_LENGTH(p.name) ASC LIMIT 1"
            ),
            {"q": f"%{reference}%"},
        ).mappings().first()
        return _row_to_product(loose) if loose else None
    finally:
        db.close()


def as_context_block(items: List[Dict[str, Any]]) -> str:
    """Render selected products as a system-prompt block for an agent run.

    Stated as facts already looked up, with an explicit instruction not to widen
    the selection: the admin picking three products is a narrowing decision, and
    an agent that "helpfully" adds a fourth has overridden a human choice.
    """
    if not items:
        return ""
    lines = [
        "The admin selected these catalogue products for this task. They are real "
        "and already verified — use them as given, and do not substitute or add "
        "others. Work only on these unless the instruction says otherwise.",
    ]
    for item in items:
        price = (
            f"₹{item['price_inr']:,.0f}" if item.get("price_inr") is not None
            else "price not set"
        )
        parts = [f"- [id {item['product_id']}] {item['name']}"]
        if item.get("model"):
            parts.append(f"model {item['model']}")
        if item.get("brand"):
            parts.append(str(item["brand"]))
        parts.append(price)
        line = " · ".join(parts)
        if item.get("short_description"):
            line += f"\n    {str(item['short_description'])[:300]}"
        lines.append(line)
    lines.append(
        "When you call create_creative for one of these, pass its product_id so "
        "the real product photograph is used as the reference image."
    )
    return "\n".join(lines)
