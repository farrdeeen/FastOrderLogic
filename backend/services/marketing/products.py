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

Two read shapes, deliberately:

  search() / by_ids()  — light rows: name, brand, model, hero image. What the
    picker grid and the agents' list_products tool need. Cheap enough to run for
    every keystroke.
  detail()             — everything the catalogue knows: the long description,
    key_benefits, use_cases, compatible_with, industries, certifications, the
    product_specifications key/values, and several photographs. Expensive (three
    queries), so it runs only where it pays for itself: writing the agent's brief
    and rendering the creative.

Splitting them matters because detail() on 24 picker rows would ship ~10x the
payload for data nothing on that screen displays.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import bindparam, text

from database import SessionLocal
from services.product_catalogue import _STORE_URL
from services.product_catalogue import public_product_image_url as _absolute

logger = logging.getLogger(__name__)

# The catalogue's list-shaped columns. Every one is stored as JSON *text*, and
# some rows are double-encoded (a JSON string containing JSON), so parsing has to
# tolerate both rather than assuming the column type.
_LIST_COLUMNS = (
    "key_benefits", "use_cases", "compatible_with", "industries", "certifications",
)

# How many photographs to hand the image model as references. More than three
# stops improving fidelity and starts costing input tokens on every generation.
MAX_REFERENCE_IMAGES = 3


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


def _parse_list(value: Any) -> List[str]:
    """Read one of the catalogue's JSON list columns.

    These arrive in three shapes depending on how the row was written: a real
    list, a JSON string, or a JSON string that itself contains JSON. A plain
    json.loads() therefore returns the *string* "[]" for a good many rows, which
    is truthy and silently poisons anything counting them as populated.
    """
    if value is None:
        return []
    parsed: Any = value
    for _ in range(2):
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except (TypeError, ValueError):
                return []
        else:
            break
    if not isinstance(parsed, (list, tuple)):
        return []
    out = []
    for item in parsed:
        text_value = " ".join(str(item).split()).strip()
        if text_value:
            out.append(text_value)
    return out


_DETAIL_SQL = (
    "SELECT p.product_id, p.name, p.slug, p.model_number, p.brand, p.manufacturer, "
    "       p.short_description, p.description, p.warranty_months, p.ribbon_text, "
    "       p.key_benefits, p.use_cases, p.compatible_with, p.industries, "
    "       p.certifications "
    "FROM products p "
    "WHERE COALESCE(p.is_visible, 1) = 1 AND p.product_id IN :ids"
)


def product_url(slug: Any, name: Any = "") -> str:
    """The storefront page for a product — what a caption's "order here" links to.

    Falls back to the shop index rather than guessing a slug: a caption carrying a
    404 is worse than one carrying a generic link, and the agent cannot tell the
    difference from the text alone.
    """
    slug = str(slug or "").strip().strip("/")
    if slug:
        return f"{_STORE_URL}/shop/{slug}"
    return f"{_STORE_URL}/shop"


def detail(product_ids: Sequence[Any]) -> List[Dict[str, Any]]:
    """Everything the catalogue knows about these products, order preserved.

    This is the record a creative is built from: the long description and
    key_benefits give the agent real copy to work from instead of the product
    name, and `images` gives the image model several angles of the actual
    product so it renders the real thing rather than an approximation.
    """
    wanted: List[int] = []
    for raw in product_ids or []:
        try:
            pid = int(raw)
        except (TypeError, ValueError):
            continue
        if pid not in wanted:
            wanted.append(pid)
    if not wanted:
        return []
    wanted = wanted[:MAX_LIMIT]

    db = SessionLocal()
    try:
        rows = db.execute(
            text(_DETAIL_SQL).bindparams(bindparam("ids", expanding=True)),
            {"ids": wanted},
        ).mappings().all()

        spec_rows = db.execute(
            text(
                "SELECT product_id, `key`, `value` FROM product_specifications "
                "WHERE product_id IN :ids AND `key` IS NOT NULL AND `key` <> '' "
                "ORDER BY spec_id"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": wanted},
        ).mappings().all()

        image_rows = db.execute(
            text(
                "SELECT product_id, image_url FROM product_images "
                "WHERE product_id IN :ids AND image_url IS NOT NULL AND image_url <> '' "
                "ORDER BY product_id, image_id"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": wanted},
        ).mappings().all()

        # Categories come from two places and a product can be in both: the
        # products.category_id column and the product_categories join table. A
        # UNION rather than either one alone — 79 visible products carry the
        # column and 84 appear in the join, so reading only one loses rows.
        #
        # This matters because the category is sometimes MORE reliable than the
        # product's own use_cases. The Raivens GPS 8.0 lists "Vehicle Tracking,
        # Fleet Management" but sits in CSP Bank Hardware, and it is sold for
        # Aadhaar/AEPS geotagging at a bank counter.
        category_rows = db.execute(
            text(
                "SELECT p.product_id, c.name FROM products p "
                "JOIN categories c ON c.category_id = p.category_id "
                "WHERE p.product_id IN :ids "
                "UNION "
                "SELECT pc.product_id, c.name FROM product_categories pc "
                "JOIN categories c ON c.category_id = pc.category_id "
                "WHERE pc.product_id IN :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": wanted},
        ).fetchall()
    finally:
        db.close()

    categories: Dict[int, List[str]] = {}
    for pid, cname in category_rows:
        name = " ".join(str(cname or "").split()).strip()
        bucket = categories.setdefault(pid, [])
        if name and name not in bucket:
            bucket.append(name)

    specs: Dict[int, List[Dict[str, str]]] = {}
    for row in spec_rows:
        specs.setdefault(row["product_id"], []).append(
            {"key": str(row["key"]).strip(), "value": str(row["value"] or "").strip()}
        )

    images: Dict[int, List[str]] = {}
    for row in image_rows:
        url = _absolute(row["image_url"] or "")
        bucket = images.setdefault(row["product_id"], [])
        if url and url not in bucket:
            bucket.append(url)

    found: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        pid = row["product_id"]
        record = {
            "product_id": pid,
            "name": row["name"],
            "slug": row["slug"],
            "product_url": product_url(row["slug"], row["name"]),
            "model": row["model_number"],
            "brand": row["brand"] or row["manufacturer"],
            "short_description": row["short_description"] or "",
            "description": row["description"] or "",
            "warranty_months": (row["warranty_months"] or "").strip()
            if isinstance(row["warranty_months"], str) else row["warranty_months"],
            "ribbon_text": (row["ribbon_text"] or "").strip()
            if isinstance(row["ribbon_text"], str) else "",
            "specifications": specs.get(pid, []),
            "categories": categories.get(pid, []),
            "images": images.get(pid, []),
            "image_url": (images.get(pid) or [""])[0],
        }
        for column in _LIST_COLUMNS:
            record[column] = _parse_list(row[column])
        found[pid] = record

    return [found[pid] for pid in wanted if pid in found]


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
        "Everything below is from the product database. It is the ONLY source you "
        "may draw claims from: no benefit, use case, compatibility or specification "
        "that is not written here may appear in your copy.",
    ]
    for item in items:
        head = [f"- [id {item['product_id']}] {item['name']}"]
        if item.get("model"):
            head.append(f"model {item['model']}")
        if item.get("brand"):
            head.append(str(item["brand"]))
        if item.get("warranty_months"):
            head.append(f"warranty {item['warranty_months']}")
        lines.append(" · ".join(head))

        summary = item.get("short_description") or item.get("description") or ""
        if summary:
            lines.append(f"    about: {str(summary)[:400]}")

        for label, key, cap in (
            ("category", "categories", 4),
            ("key benefits", "key_benefits", 10),
            ("use cases", "use_cases", 8),
            ("works with", "compatible_with", 8),
            ("industries", "industries", 6),
            ("certifications", "certifications", 6),
        ):
            values = item.get(key) or []
            if values:
                lines.append(f"    {label}: {', '.join(values[:cap])}")

        specs = item.get("specifications") or []
        if specs:
            rendered = "; ".join(
                f"{s['key']}: {s['value']}" for s in specs[:14] if s.get("value")
            )
            if rendered:
                lines.append(f"    specifications: {rendered}")

        if item.get("product_url"):
            lines.append(f"    order link (put this in the caption): {item['product_url']}")

        if item.get("price_inr") is not None:
            # Available for the post CAPTION. The creative itself carries no price
            # — a rendered price goes stale the moment the store changes it, and a
            # wrong price on a published graphic cannot be quietly corrected.
            lines.append(
                f"    price (for the caption only, never on the creative): "
                f"₹{item['price_inr']:,.0f}"
            )

    lines.append(
        "When you call create_creative, pass product_ids with the id(s) above so "
        "the products' real photographs anchor the image. Put two products in one "
        "creative only when they belong together — used side by side in the same "
        "job, two models of one series, or a comparison the admin asked for. Two "
        "on a 'scene' are photographed in one place together, so they must "
        "plausibly share a counter; everything else is one creative each."
    )
    return "\n".join(lines)
