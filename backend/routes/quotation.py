"""
routes/quotation.py
───────────────────
Quotation tab on the dashboard — build a corporate quotation from store products
(photo, specs, retail price, variants, add-ons), print it to PDF, and keep it by
subject for re-use.

GET    /quotation/products?q=      search the store catalogue
GET    /quotation/products/{id}    one product, ready to drop into a quotation
POST   /quotation/pdf              quotation payload → PDF
GET    /quotation/order/{order_id} an order's lines as a quotation PDF (order lightbox)
GET    /quotation/saved?q=         saved quotations (no payload)
GET    /quotation/saved/{id}       one saved quotation, with payload
POST   /quotation/saved            {id?, name, kit, bank, payload} — id = overwrite
DELETE /quotation/saved/{id}

Store tables are read only. The payload carries its own prices, so editing a
price here never touches product_colors — see [[wholesale-pricing-feature]].
"""

import json
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import bindparam, text

from auth.clerk_auth import get_current_user, require_feature
from database import SessionLocal
from services.product_catalogue import public_product_image_url
from services.quotation_pdf import render_quotation

require_quote = require_feature("quotation")
router = APIRouter(prefix="/quotation", tags=["Quotation"])


def _json_list(raw) -> list:
    """products.variants / combo_offers are JSON stored as a JSON *string* — unwrap until a list."""
    value = raw
    for _ in range(3):
        if isinstance(value, list):
            return value
        if not isinstance(value, str) or not value.strip():
            return []
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


# Effective retail price, same rule as routes/pricing.py: offer price, else MRP.
_PRICE = "COALESCE(NULLIF(pc.price, 0), NULLIF(pc.original_price, 0), 0)"


def _images(db, product_ids: list) -> dict:
    """product_id → best photo URL: the 'primary' upload first, AVIF last (reportlab can't read it)."""
    if not product_ids:
        return {}
    rows = db.execute(text(
        "SELECT product_id, image_url FROM product_images "
        "WHERE product_id IN :ids AND image_url IS NOT NULL AND image_url <> '' "
        "ORDER BY product_id, image_url LIKE '%.avif', image_url NOT LIKE '%primary%', "
        "sort_order IS NULL, sort_order, image_id"
    ).bindparams(bindparam("ids", expanding=True)), {"ids": [int(i) for i in product_ids]}).all()
    out = {}
    for pid, url in rows:
        out.setdefault(pid, public_product_image_url(url))
    return out


@router.get("/products")
def search_products(q: str = "", _=Depends(require_quote)):
    words = [w for w in re.split(r"\s+", q.strip().lower()) if w][:6]
    where = " AND ".join(f"(LOWER(p.name) LIKE :w{n} OR LOWER(p.sku_id) LIKE :w{n})" for n in range(len(words)))
    params = {f"w{n}": f"%{w}%" for n, w in enumerate(words)}
    with SessionLocal() as db:
        rows = db.execute(text(
            f"SELECT p.product_id, p.name, p.sku_id, p.is_visible, "
            f"(SELECT {_PRICE} FROM product_colors pc WHERE pc.product_id = p.product_id "
            f" ORDER BY pc.color_id LIMIT 1) AS price "
            f"FROM products p {'WHERE ' + where if where else ''} "
            f"ORDER BY p.is_visible DESC, p.name LIMIT 30"
        ), params).mappings().all()
        images = _images(db, [r["product_id"] for r in rows])
    return [
        {"product_id": r["product_id"], "name": r["name"], "sku": r["sku_id"],
         "hidden": not r["is_visible"], "price": float(r["price"] or 0),
         "image_url": images.get(r["product_id"], "")}
        for r in rows
    ]


@router.get("/products/{product_id}")
def product_detail(product_id: int, _=Depends(require_quote)):
    with SessionLocal() as db:
        p = db.execute(text(
            "SELECT p.product_id, p.name, p.short_description, p.variants, p.combo_offers, "
            "c.name AS category "
            "FROM products p LEFT JOIN categories c ON c.category_id = p.category_id "
            "WHERE p.product_id = :id"
        ), {"id": product_id}).mappings().first()
        if not p:
            raise HTTPException(status_code=404, detail="Product not found")
        colours = db.execute(text(
            f"SELECT name, {_PRICE} AS price FROM product_colors pc WHERE product_id = :id ORDER BY color_id"
        ), {"id": product_id}).mappings().all()
        specs = db.execute(text(
            "SELECT `key`, value FROM product_specifications WHERE product_id = :id ORDER BY spec_id"
        ), {"id": product_id}).all()

        addons = [a for a in _json_list(p["combo_offers"]) if isinstance(a, dict) and a.get("product_id")]
        images = _images(db, [product_id] + [int(a["product_id"]) for a in addons])

    base = float(colours[0]["price"]) if colours else 0.0
    groups = []
    if len(colours) > 1:  # colours become one more variant group, priced as a difference
        groups.append({"name": "Colour", "options": [
            {"label": c["name"], "price": float(c["price"]) - base} for c in colours]})
    for v in _json_list(p["variants"]):
        if not isinstance(v, dict) or not v.get("options"):
            continue
        prices = v.get("prices") or {}
        groups.append({"name": v.get("name") or "Option", "options": [
            {"label": str(o), "price": float(prices.get(o) or 0)} for o in v["options"]]})

    return {
        "product_id": p["product_id"],
        "name": p["name"],
        "category": p["category"] or "",
        "description": p["short_description"] or "",
        "image_url": images.get(product_id, ""),
        "base_price": base,
        "specs": [[k, v] for k, v in specs],
        "variant_groups": groups,
        "addons": [
            {"product_id": int(a["product_id"]), "name": a.get("label") or "",
             "price": float(a.get("combo_price") or 0), "image_url": images.get(int(a["product_id"]), "")}
            for a in addons
        ],
    }


# ─── PDF ─────────────────────────────────────────────────────────────────────
class Quote(BaseModel):
    heading: str = ""  # document title; blank = "Quotation"
    subject: str = ""
    ref: str = ""
    date: str = ""
    valid_until: str = ""
    shipping: dict = {}  # {mode: "single" | "per_set" | "", charge, method} — see services/quotation_pdf.py
    notes: str = ""
    client: dict = {}
    items: list = []


def _filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "", name or "").strip() or "Quotation"


@router.post("/pdf")
def quotation_pdf(body: Quote, _=Depends(require_quote)):
    if not body.items:
        raise HTTPException(status_code=400, detail="Add at least one product")
    pdf = render_quotation(body.model_dump())
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{_filename(body.subject)}.pdf"'})


@router.get("/order/{order_id:path}")
def order_quotation_pdf(order_id: str, _=Depends(get_current_user)):
    """The order lightbox's Quote button: the order's own lines and prices as a
    quotation, client from the order's customer + address. Any signed-in user,
    like the Zoho quote it replaces."""
    from routes.zoho import _load_order, _order_customer_row
    with SessionLocal() as db:
        order = _load_order(order_id, db)
        cust = _order_customer_row(order, db)
        addr = db.execute(text(
            "SELECT a.name, a.mobile, a.address_line, a.city, a.pincode, s.name AS state "
            "FROM address a LEFT JOIN state s ON s.state_id = a.state_id WHERE a.address_id = :aid"
        ), {"aid": order.address_id}).mappings().first() or {}
        lines = db.execute(text(
            "SELECT product_id, quantity, unit_price FROM order_items WHERE order_id = :oid ORDER BY item_id"
        ), {"oid": order_id}).mappings().all()
    if not lines:
        raise HTTPException(status_code=400, detail="Order has no items")

    items = []
    for line in lines:
        try:
            p = product_detail(int(line["product_id"]), None)
        except HTTPException:
            p = {"name": f"Product {line['product_id']}"}
        items.append({**{k: p.get(k) for k in ("name", "category", "description", "image_url", "specs")},
                      "qty": line["quantity"], "unit_price": float(line["unit_price"] or 0)})
    place = ", ".join(str(x) for x in (addr.get("address_line"), addr.get("city"), addr.get("state"),
                                       addr.get("pincode")) if x)
    pdf = render_quotation({
        "ref": order_id,
        "client": {"name": cust.get("name") or addr.get("name"), "address": place,
                   "phone": cust.get("mobile") or addr.get("mobile"), "email": cust.get("email"),
                   "gstin": cust.get("gst_number")},
        "items": items,
    })
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Quotation {_filename(order_id)}.pdf"'})


# ─── Saved quotations ────────────────────────────────────────────────────────
_PROVISIONED = False


def _ensure_table(db):
    global _PROVISIONED
    if _PROVISIONED:
        return
    db.execute(text("""
        CREATE TABLE IF NOT EXISTS quotation_saved (
            id          INT AUTO_INCREMENT PRIMARY KEY,
            name        VARCHAR(160) NOT NULL,
            kit         VARCHAR(120) NOT NULL DEFAULT '',
            bank        VARCHAR(120) NOT NULL DEFAULT '',
            payload     MEDIUMTEXT NOT NULL,
            created_by  VARCHAR(64) NULL,
            updated_at  DATETIME NOT NULL,
            KEY ix_kit_bank (kit, bank)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """))
    db.commit()
    _PROVISIONED = True


class SavedIn(BaseModel):
    id: Optional[int] = None
    name: str
    kit: str = ""
    bank: str = ""
    payload: dict


@router.get("/saved")
def list_saved(q: str = "", _=Depends(require_quote)):
    with SessionLocal() as db:
        _ensure_table(db)
        rows = db.execute(text(
            "SELECT id, name, kit, bank, updated_at FROM quotation_saved "
            "WHERE :q = '' OR name LIKE :like OR kit LIKE :like OR bank LIKE :like "
            "ORDER BY kit, bank, name"
        ), {"q": q.strip(), "like": f"%{q.strip()}%"}).mappings().all()
    return [{**r, "updated_at": r["updated_at"].isoformat()} for r in rows]


@router.get("/saved/{quote_id}")
def get_saved(quote_id: int, _=Depends(require_quote)):
    with SessionLocal() as db:
        _ensure_table(db)
        r = db.execute(text("SELECT id, name, kit, bank, payload FROM quotation_saved WHERE id = :id"),
                       {"id": quote_id}).mappings().first()
    if not r:
        raise HTTPException(status_code=404, detail="Saved quotation not found")
    return {**r, "payload": json.loads(r["payload"])}


@router.post("/saved")
def save_quote(body: SavedIn, user=Depends(require_quote)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    params = {"id": body.id, "name": name[:160], "kit": body.kit.strip()[:120], "bank": body.bank.strip()[:120],
              "payload": json.dumps(body.payload), "by": user.get("sub"), "now": datetime.now()}
    with SessionLocal() as db:
        _ensure_table(db)
        if body.id:
            res = db.execute(text(
                "UPDATE quotation_saved SET name=:name, kit=:kit, bank=:bank, payload=:payload, "
                "updated_at=:now WHERE id=:id"), params)
            if not res.rowcount:
                raise HTTPException(status_code=404, detail="Saved quotation not found")
            new_id = body.id
        else:
            new_id = db.execute(text(
                "INSERT INTO quotation_saved (name, kit, bank, payload, created_by, updated_at) "
                "VALUES (:name, :kit, :bank, :payload, :by, :now)"), params).lastrowid
        db.commit()
    return {"id": new_id}


@router.delete("/saved/{quote_id}")
def delete_saved(quote_id: int, _=Depends(require_quote)):
    with SessionLocal() as db:
        _ensure_table(db)
        db.execute(text("DELETE FROM quotation_saved WHERE id = :id"), {"id": quote_id})
        db.commit()
    return {"ok": True}
