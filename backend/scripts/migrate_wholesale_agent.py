#!/usr/bin/env python3
"""
scripts/migrate_wholesale_agent.py
──────────────────────────────────
Prepares the live database for the Wholesale Agent branch.

What it changes
  chat_sessions  + wholesale_sku   VARCHAR(120) NULL   which SKU is being negotiated
                 + wholesale_qty   INT NULL            for how many pieces
                 + wholesale_stage INT NOT NULL DEF 0  which rung of the ladder
                 + wholesale_unit_price   DECIMAL(12,2) the price last QUOTED
                 + wholesale_free_delivery TINYINT(1)   delivery conceded in it
                 + wholesale_at   DATETIME NULL       last ladder touch (expiry)

The last two are what the ORDER is billed at. Without them a negotiation settled a
price in chat and the order still charged the single-piece catalogue price.

What it only CHECKS (and reports on)
  • wholesale_price — the price book. Created and owned by
    routes/pricing.py, which self-provisions it; this script never
    writes to it, because the slabs are commercial data, not schema.
  • offline_customer.gst_number / customer.gst_number — already present on this
    schema; the wholesale order flow fills them in.

Everything is idempotent: the ALTERs are guarded by a column check, so running
this twice is a no-op. Nothing is dropped and no row is modified — the only
writes are ADD COLUMN.

The application also self-provisions these columns (services/wholesale_agent.py
ensure_columns), so this script exists to do it deliberately and up front rather
than on whichever customer message happens to arrive first.

Usage (backend directory, in the venv):
    venv/bin/python3 scripts/migrate_wholesale_agent.py --dry-run
    venv/bin/python3 scripts/migrate_wholesale_agent.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=BACKEND_DIR / ".env")
except Exception as exc:  # pragma: no cover
    print(f"WARNING: could not load {BACKEND_DIR / '.env'}: {exc}", file=sys.stderr)

# (table, column, DDL) — added only when the column is absent.
COLUMNS = [
    ("chat_sessions", "wholesale_sku", "VARCHAR(120) NULL "
     "COMMENT 'SKU under wholesale negotiation'"),
    ("chat_sessions", "wholesale_qty", "INT NULL "
     "COMMENT 'pieces the buyer asked for'"),
    ("chat_sessions", "wholesale_stage", "INT NOT NULL DEFAULT 0 "
     "COMMENT '0=opening quote 1=free delivery 2+=price concessions'"),
    ("chat_sessions", "wholesale_unit_price", "DECIMAL(12,2) NULL "
     "COMMENT 'per-piece price last QUOTED — what the order is billed at'"),
    ("chat_sessions", "wholesale_free_delivery", "TINYINT(1) NOT NULL DEFAULT 0 "
     "COMMENT 'delivery was conceded in that quote'"),
    ("chat_sessions", "wholesale_at", "DATETIME NULL "
     "COMMENT 'last ladder touch; idle past the TTL = negotiation over'"),
]

# (table, column) that must already exist for the feature to work end to end.
EXPECTED = [
    ("offline_customer", "gst_number"),
    ("customer", "gst_number"),
]


def columns_of(db, table: str) -> set[str]:
    from sqlalchemy import text
    try:
        return {r[0] for r in db.execute(text(f"SHOW COLUMNS FROM {table}")).fetchall()}
    except Exception as exc:
        print(f"  ! cannot read {table}: {exc}")
        return set()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="report only; change nothing")
    args = ap.parse_args()

    from sqlalchemy import text
    from database import SessionLocal

    db = SessionLocal()
    try:
        print("Schema changes")
        pending = []
        for table, column, ddl in COLUMNS:
            have = columns_of(db, table)
            if not have:
                raise SystemExit(f"Table {table} is unreadable — aborting.")
            if column in have:
                print(f"  = {table}.{column} already present")
            else:
                pending.append((table, column, ddl))
                print(f"  + {table}.{column} will be added")

        print("\nPrerequisites")
        for table, column in EXPECTED:
            have = columns_of(db, table)
            print(f"  {'✓' if column in have else '✗'} {table}.{column}"
                  + ("" if column in have else "  — MISSING, the wholesale order flow "
                                               "cannot store a GSTIN without it"))
        try:
            n = db.execute(text("SELECT COUNT(*) FROM wholesale_price")).scalar()
            skus = db.execute(text(
                "SELECT COUNT(DISTINCT sku_id) FROM wholesale_price WHERE sku_id IS NOT NULL"
            )).scalar()
            print(f"  ✓ wholesale_price — {n} slab(s) across {skus} SKU(s)")
            bad = db.execute(text(
                "SELECT sku_id, moq, min_price, max_price FROM wholesale_price "
                "WHERE min_price <= 0 OR max_price <= 0 OR min_price > max_price"
            )).mappings().all()
            for row in bad:
                print(f"  ! slab {row['sku_id']} @MOQ {row['moq']} is unusable "
                      f"(min={row['min_price']} max={row['max_price']}) — it will be skipped, "
                      "so that product falls back to retail pricing")
            missing_sku = db.execute(text(
                "SELECT COUNT(*) FROM wholesale_price WHERE sku_id IS NULL OR sku_id = ''"
            )).scalar()
            if missing_sku:
                print(f"  ! {missing_sku} slab(s) have no sku_id — the agent matches on SKU, "
                      "so those products will never negotiate")
        except Exception as exc:
            print(f"  ✗ wholesale_price is not reachable: {exc}")

        if args.dry_run:
            print(f"\nDRY RUN — {len(pending)} column(s) would be added. Nothing was changed.")
            return

        for table, column, ddl in pending:
            db.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            print(f"  added {table}.{column}")
        db.commit()

        have = columns_of(db, "chat_sessions")
        ok = all(c in have for _, c, _ in COLUMNS)
        print(f"\n{'Done' if ok else 'INCOMPLETE'} — chat_sessions wholesale columns "
              f"{'all present' if ok else 'MISSING'}.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
