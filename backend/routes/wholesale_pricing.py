"""
routes/wholesale_pricing.py
───────────────────────────
Wholesale price book — the reference staff quote from when a wholesale buyer
asks for a price. One row per (product, MOQ) slab: at that minimum order
quantity the sellable band is min_price … max_price.

Read access is every dashboard user (admins search and quote).
Write access is super admin only — gated server-side by `wholesale-pricing:edit`,
because hiding the edit button is not access control.

GET    /wholesale-pricing/products      — product list + their price slabs (paged)
POST   /wholesale-pricing/entries       — add a slab            (super admin)
PUT    /wholesale-pricing/entries/{id}  — update a slab         (super admin)
DELETE /wholesale-pricing/entries/{id}  — remove a slab         (super admin)

The `wholesale_price` table self-provisions on first use (same pattern as
services/reels/store.py), so a fresh deploy needs no manual migration step.
"""

import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import bindparam, text

from database import SessionLocal
from auth.clerk_auth import get_current_user as require_user, require_feature

logger = logging.getLogger(__name__)

# Every dashboard user may read the price book; only super admins (or an admin
# explicitly granted the feature via `fol_features`) may change a price.
require_pricing_edit = require_feature("wholesale-pricing:edit")

router = APIRouter(prefix="/wholesale-pricing", tags=["Wholesale Pricing"])

_PROVISIONED = False

_DDL = """
CREATE TABLE IF NOT EXISTS wholesale_price (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    product_id  INT NOT NULL,
    sku_id      VARCHAR(100) NULL,
    moq         INT NOT NULL DEFAULT 1,
    min_price   DECIMAL(12,2) NOT NULL DEFAULT 0,
    max_price   DECIMAL(12,2) NOT NULL DEFAULT 0,
    updated_by  VARCHAR(64) NULL,
    created_at  DATETIME NOT NULL,
    updated_at  DATETIME NOT NULL,
    UNIQUE KEY uq_wholesale_product_moq (product_id, moq),
    INDEX idx_wholesale_sku (sku_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_MAX_PRICE = Decimal("9999999999.99")


def _now():
    return datetime.utcnow()


def _ensure_table(db) -> None:
    """Create wholesale_price if missing. Idempotent + cheap (once per process)."""
    global _PROVISIONED
    if _PROVISIONED:
        return
    try:
        db.execute(text(_DDL))
        db.commit()
        _PROVISIONED = True
    except Exception as exc:  # pragma: no cover - provisioning is best-effort
        db.rollback()
        logger.warning("wholesale_price: table provisioning failed: %s", exc)


def _money(value) -> float:
    return float(value or 0)


def _iso(value) -> Optional[str]:
    """DATETIME → ISO string, tolerating drivers that hand back a plain string."""
    if not value:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


class EntryBody(BaseModel):
    product_id: int
    sku_id: Optional[str] = None
    moq: int = 1
    min_price: float = 0
    max_price: float = 0


class EntryPatch(BaseModel):
    moq: Optional[int] = None
    min_price: Optional[float] = None
    max_price: Optional[float] = None


def _validate(moq: int, min_price, max_price) -> tuple:
    """Normalise + reject the combinations that would mislead a quoting staffer."""
    try:
        moq = int(moq)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="MOQ must be a whole number")
    if moq < 1:
        raise HTTPException(status_code=400, detail="MOQ must be at least 1")

    try:
        lo = Decimal(str(min_price)).quantize(Decimal("0.01"))
        hi = Decimal(str(max_price)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Prices must be numbers")

    if lo < 0 or hi < 0:
        raise HTTPException(status_code=400, detail="Prices cannot be negative")
    if lo > _MAX_PRICE or hi > _MAX_PRICE:
        raise HTTPException(status_code=400, detail="Price is out of range")
    if hi < lo:
        raise HTTPException(
            status_code=400, detail="Max price must be greater than or equal to min price"
        )
    # Bound as strings: DECIMAL takes them verbatim, and no DBAPI has to be
    # taught how to adapt a Decimal.
    return moq, str(lo), str(hi)


@router.get("/products")
def list_products(
    q: str = "",
    status: str = "all",          # all | priced | unpriced
    limit: int = 50,
    offset: int = 0,
    _=Depends(require_user),
):
    """Paged product list, each with its wholesale slabs. Searchable by name/SKU.

    Hidden products stay out of the list unless they already carry a wholesale
    price — an existing price must never silently disappear from the book.
    """
    db = SessionLocal()
    try:
        _ensure_table(db)

        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        term = (q or "").strip().lower()
        status = (status or "all").strip().lower()

        where = [
            "(COALESCE(p.is_visible, 1) = 1 "
            " OR EXISTS (SELECT 1 FROM wholesale_price w WHERE w.product_id = p.product_id))"
        ]
        params = {"limit": limit, "offset": offset}

        if term:
            where.append("(LOWER(p.name) LIKE :like OR LOWER(COALESCE(p.sku_id,'')) LIKE :like)")
            params["like"] = f"%{term}%"

        if status == "priced":
            where.append(
                "EXISTS (SELECT 1 FROM wholesale_price w2 WHERE w2.product_id = p.product_id)"
            )
        elif status == "unpriced":
            where.append(
                "NOT EXISTS (SELECT 1 FROM wholesale_price w2 WHERE w2.product_id = p.product_id)"
            )

        where_sql = " AND ".join(where)

        total = db.execute(
            text(f"SELECT COUNT(*) FROM products p WHERE {where_sql}"), params
        ).scalar() or 0

        rows = db.execute(
            text(
                f"""
                SELECT p.product_id, p.name, p.sku_id
                FROM products p
                WHERE {where_sql}
                ORDER BY COALESCE(p.preference, 0) DESC, p.name ASC
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        ).mappings().all()

        items = [
            {
                "product_id": r["product_id"],
                "name": r["name"],
                "sku_id": r["sku_id"] or "",
                "slabs": [],
            }
            for r in rows
        ]

        ids = [item["product_id"] for item in items]
        if ids:
            by_product = {item["product_id"]: item for item in items}
            slabs = db.execute(
                text(
                    """
                    SELECT id, product_id, sku_id, moq, min_price, max_price,
                           updated_by, updated_at
                    FROM wholesale_price
                    WHERE product_id IN :ids
                    ORDER BY moq ASC
                    """
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": ids},
            ).mappings().all()
            for s in slabs:
                target = by_product.get(s["product_id"])
                if not target:
                    continue
                target["slabs"].append(
                    {
                        "id": s["id"],
                        "moq": s["moq"],
                        "sku_id": s["sku_id"] or "",
                        "min_price": _money(s["min_price"]),
                        "max_price": _money(s["max_price"]),
                        "updated_by": s["updated_by"],
                        "updated_at": _iso(s["updated_at"]),
                    }
                )

        return {
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "items": items,
        }
    finally:
        db.close()


def _product_or_404(db, product_id: int):
    row = db.execute(
        text("SELECT product_id, name, sku_id FROM products WHERE product_id = :pid"),
        {"pid": product_id},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return row


def _slab_payload(row):
    return {
        "id": row["id"],
        "product_id": row["product_id"],
        "sku_id": row["sku_id"] or "",
        "moq": row["moq"],
        "min_price": _money(row["min_price"]),
        "max_price": _money(row["max_price"]),
        "updated_by": row["updated_by"],
        "updated_at": _iso(row["updated_at"]),
    }


def _fetch_slab(db, entry_id: int):
    return db.execute(
        text(
            """
            SELECT id, product_id, sku_id, moq, min_price, max_price, updated_by, updated_at
            FROM wholesale_price WHERE id = :id
            """
        ),
        {"id": entry_id},
    ).mappings().first()


@router.post("/entries")
def create_entry(body: EntryBody, user=Depends(require_pricing_edit)):
    """Add a price slab. One slab per (product, MOQ) — a repeat MOQ is a 409."""
    db = SessionLocal()
    try:
        _ensure_table(db)
        product = _product_or_404(db, body.product_id)
        moq, lo, hi = _validate(body.moq, body.min_price, body.max_price)

        clash = db.execute(
            text("SELECT id FROM wholesale_price WHERE product_id = :pid AND moq = :moq"),
            {"pid": body.product_id, "moq": moq},
        ).first()
        if clash:
            raise HTTPException(
                status_code=409, detail=f"A price for MOQ {moq} already exists on this product"
            )

        now = _now()
        db.execute(
            text(
                """
                INSERT INTO wholesale_price
                    (product_id, sku_id, moq, min_price, max_price, updated_by, created_at, updated_at)
                VALUES (:pid, :sku, :moq, :lo, :hi, :by, :now, :now)
                """
            ),
            {
                "pid": body.product_id,
                # SKU is denormalised from products so the price book reads
                # standalone; the request may override it for SKU variants.
                "sku": (body.sku_id or product["sku_id"] or "")[:100] or None,
                "moq": moq,
                "lo": lo,
                "hi": hi,
                "by": (user.get("sub") if isinstance(user, dict) else None),
                "now": now,
            },
        )
        entry_id = db.execute(text("SELECT LAST_INSERT_ID()")).scalar()
        db.commit()
        return _slab_payload(_fetch_slab(db, entry_id))
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: create failed")
        raise HTTPException(status_code=500, detail=f"Could not save price: {exc}")
    finally:
        db.close()


@router.put("/entries/{entry_id}")
def update_entry(entry_id: int, body: EntryPatch, user=Depends(require_pricing_edit)):
    """Update MOQ and/or the price band on an existing slab."""
    db = SessionLocal()
    try:
        _ensure_table(db)
        current = _fetch_slab(db, entry_id)
        if not current:
            raise HTTPException(status_code=404, detail="Price entry not found")

        moq, lo, hi = _validate(
            body.moq if body.moq is not None else current["moq"],
            body.min_price if body.min_price is not None else current["min_price"],
            body.max_price if body.max_price is not None else current["max_price"],
        )

        if moq != current["moq"]:
            clash = db.execute(
                text(
                    "SELECT id FROM wholesale_price "
                    "WHERE product_id = :pid AND moq = :moq AND id <> :id"
                ),
                {"pid": current["product_id"], "moq": moq, "id": entry_id},
            ).first()
            if clash:
                raise HTTPException(
                    status_code=409,
                    detail=f"A price for MOQ {moq} already exists on this product",
                )

        db.execute(
            text(
                """
                UPDATE wholesale_price
                SET moq = :moq, min_price = :lo, max_price = :hi,
                    updated_by = :by, updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "moq": moq,
                "lo": lo,
                "hi": hi,
                "by": (user.get("sub") if isinstance(user, dict) else None),
                "now": _now(),
                "id": entry_id,
            },
        )
        db.commit()
        return _slab_payload(_fetch_slab(db, entry_id))
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: update failed")
        raise HTTPException(status_code=500, detail=f"Could not update price: {exc}")
    finally:
        db.close()


@router.delete("/entries/{entry_id}")
def delete_entry(entry_id: int, _=Depends(require_pricing_edit)):
    db = SessionLocal()
    try:
        _ensure_table(db)
        result = db.execute(
            text("DELETE FROM wholesale_price WHERE id = :id"), {"id": entry_id}
        )
        db.commit()
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Price entry not found")
        return {"ok": True, "id": entry_id}
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("wholesale_price: delete failed")
        raise HTTPException(status_code=500, detail=f"Could not delete price: {exc}")
    finally:
        db.close()
