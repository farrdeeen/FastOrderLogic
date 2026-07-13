"""
services/customer_category.py
─────────────────────────────
Customer classification shared by the chat dashboard and the AI order flow.

Categories (stored in customer.category and offline_customer.category):
  1 = Wholesaler  (an order of more than 25 pcs)
  2 = Retailer    (an order of more than 1 pc)
  3 = Consumer    (single-quantity orders)

Rules:
  • Auto-classified from the TOTAL pieces of an order the moment it is placed.
  • UPGRADE-ONLY by default: a Wholesaler who later buys 1 pc stays a Wholesaler
    (lower number = higher tier; we keep the MIN).
  • The admin can override manually from the chat info panel (no upgrade guard).

Both customer tables are matched by the last-10-digit mobile tail, so numbers
saved with or without the 91 prefix hit the same person.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

WHOLESALER = 1
RETAILER = 2
CONSUMER = 3

CATEGORY_LABELS = {WHOLESALER: "Wholesaler", RETAILER: "Retailer", CONSUMER: "Consumer"}

_COLUMNS_READY = False


def ensure_category_columns(db: Session) -> None:
    """Add customer.category / offline_customer.category (INT NULL) if missing —
    same runtime-migration pattern as ensure_chat_session_columns."""
    global _COLUMNS_READY
    if _COLUMNS_READY:
        return
    for table in ("customer", "offline_customer"):
        try:
            cols = {r[0] for r in db.execute(text(f"SHOW COLUMNS FROM {table}")).fetchall()}
            if "category" not in cols:
                db.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN category INT NULL "
                    "COMMENT '1=wholesaler 2=retailer 3=consumer'"
                ))
                db.commit()
                logger.info("customer_category: added category column to %s", table)
        except Exception as exc:
            logger.debug("customer_category: migration skipped for %s: %s", table, exc)
            db.rollback()
    _COLUMNS_READY = True


def _tail(phone: str) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


def category_from_quantity(total_pieces: int) -> int:
    """Order size → category: >25 pcs wholesaler, >1 retailer, 1 consumer."""
    try:
        n = int(total_pieces or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 25:
        return WHOLESALER
    if n > 1:
        return RETAILER
    return CONSUMER


def update_customer_category(
    db: Session, phone: str, category: int, upgrade_only: bool = True,
) -> bool:
    """Write the category to BOTH customer tables for this mobile (tail match).

    upgrade_only=True (the AI/order path): never downgrade — keeps MIN(existing,
    new) since 1=wholesaler outranks 3=consumer. upgrade_only=False (admin
    override from the dashboard) sets the value unconditionally."""
    tail = _tail(phone)
    if len(tail) != 10 or category not in CATEGORY_LABELS:
        return False
    ensure_category_columns(db)
    ok = False
    # Suffix LIKE matches both storage formats ('xxxxxxxxxx' and '91xxxxxxxxxx')
    # — same pattern customer_rag uses; works on any MySQL version.
    tailpat = f"%{tail}"
    for table in ("customer", "offline_customer"):
        try:
            if upgrade_only:
                db.execute(text(f"""
                    UPDATE {table}
                    SET category = CASE
                        WHEN category IS NULL THEN :cat
                        ELSE LEAST(category, :cat)
                    END
                    WHERE COALESCE(mobile,'') LIKE :tailpat
                """), {"cat": int(category), "tailpat": tailpat})
            else:
                db.execute(text(f"""
                    UPDATE {table} SET category = :cat
                    WHERE COALESCE(mobile,'') LIKE :tailpat
                """), {"cat": int(category), "tailpat": tailpat})
            db.commit()
            ok = True
        except Exception as exc:
            logger.debug("customer_category: update failed on %s: %s", table, exc)
            db.rollback()
    if ok:
        logger.info("customer_category: %s → %s (upgrade_only=%s)",
                    tail, CATEGORY_LABELS.get(category), upgrade_only)
    return ok


def get_customer_record(db: Session, phone: str) -> Optional[dict]:
    """The saved customer for this phone — searched in BOTH tables, with and
    without the 91 prefix (tail match). Returns {name, category, source} with
    the online `customer` row taking precedence, or None if not saved."""
    tail = _tail(phone)
    if len(tail) < 7:
        return None
    ensure_category_columns(db)
    tailpat = f"%{tail}"
    try:
        row = db.execute(text("""
            SELECT c.name AS c_name, c.category AS c_cat,
                   oc.name AS oc_name, oc.category AS oc_cat
            FROM (SELECT 1) AS one
            LEFT JOIN customer c ON COALESCE(c.mobile,'') LIKE :tailpat
            LEFT JOIN offline_customer oc ON COALESCE(oc.mobile,'') LIKE :tailpat
            LIMIT 1
        """), {"tailpat": tailpat}).mappings().first()
    except Exception as exc:
        logger.debug("customer_category: lookup failed: %s", exc)
        return None
    if not row:
        return None
    name = (row.get("c_name") or row.get("oc_name") or "").strip()
    cats = [c for c in (row.get("c_cat"), row.get("oc_cat")) if c]
    category = min(cats) if cats else None
    if not name and not category:
        return None
    return {
        "name": name,
        "category": category,
        "category_label": CATEGORY_LABELS.get(category) if category else None,
        "source": "customer" if row.get("c_name") else "offline_customer",
    }
