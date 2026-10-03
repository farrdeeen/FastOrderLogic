"""
tests/test_device_awaiting.py
─────────────────────────────
Staff IN awaiting the super admin's approval on Bulk Device In/Out, run against
an in-memory SQLite so the real SQL in routes/device_transactions.py executes.
Pins:

  1. A staff IN books stock at once (in_out = 1) but drops any vendor / price /
     invoice staff sent — those are the super admin's, added on approval.
  2. Approval fills in the admin's fields, keeping the day staff received it;
     a second approve / reject is a 404.
  3. Batches stay apart even for the same item on the same day.

Run: python tests/test_device_awaiting.py
"""

import asyncio
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import routes.device_transactions as dt  # noqa: E402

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


engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
Session = sessionmaker(bind=engine)
with engine.begin() as conn:
    conn.execute(text("""
        CREATE TABLE device_transaction (
            auto_id     INTEGER PRIMARY KEY AUTOINCREMENT,
            device_srno TEXT NOT NULL,
            model_name  TEXT NOT NULL,
            sku_id      TEXT,
            order_id    TEXT,
            in_out      INTEGER NOT NULL,
            create_date DATE NOT NULL,
            price       NUMERIC,
            remarks     TEXT,
            vendor      TEXT
        )
    """))

db = Session()
run = asyncio.run


def count(where):
    return db.execute(text(f"SELECT COUNT(*) FROM device_transaction WHERE {where}")).scalar()


STAFF = {"fol_is_super_admin": False}
SUPER = {"fol_is_super_admin": True}


def raises(code, fn):
    try:
        run(fn())
    except HTTPException as e:
        return e.status_code == code
    return False


print("\n1. staff IN books stock now, details later")
res = run(dt.bulk_create_device_transactions(dt.BulkDeviceTransactionIn(
    vendor="FIA", in_out=1, model_name="Raivens_SBI-", price=2660, order_id="INV-77",
    remarks="box 2", serials=[" S1 ", "S2", "S2", ""]), db, STAFF))
check("one row per unique serial", res.inserted == 2)
check("stored as in_out = 1 — stock counts at once", count("in_out = 1") == 2)
check("staff's vendor / price / invoice dropped",
      count("price IS NOT NULL OR order_id IS NOT NULL OR vendor = 'FIA'") == 0)
run(dt.bulk_create_device_transactions(dt.BulkDeviceTransactionIn(
    in_out=1, model_name="Raivens_SBI-", serials=["S3"]), db, STAFF))
batches = run(dt.list_awaiting(db))
check("same item, same day → still two batches, newest first",
      [b["serials"] for b in batches] == [["S3"], ["S1", "S2"]])
first = batches[1]
check("batch carries item + remarks", first["model_name"] == "Raivens_SBI-" and first["remarks"] == "box 2")

print("\n2. approve")
# Backdate so the test proves approval keeps the receipt day, not today.
db.execute(text("UPDATE device_transaction SET create_date = '2026-09-01' WHERE device_srno IN ('S1','S2')"))
db.commit()
check("blank vendor → 422", raises(422, lambda: dt.approve_awaiting(
    first["batch"], dt.ApproveIn(vendor="  ", model_name="Raivens_SBI"), db)))
out = run(dt.approve_awaiting(first["batch"], dt.ApproveIn(
    vendor="FIA", model_name="Raivens_SBI", price=2700, order_id="INV-77", remarks="box 2"), db))
check("both serials approved", out == {"approved": 2})
rows = db.execute(text("SELECT device_srno, vendor, price, create_date, order_id, model_name "
                       "FROM device_transaction WHERE device_srno IN ('S1','S2') ORDER BY auto_id")).all()
check("IN rows carry the admin's fields and the receipt date",
      [r[0] for r in rows] == ["S1", "S2"]
      and all(r[1] == "FIA" and float(r[2]) == 2700 and str(r[3]) == "2026-09-01"
              and r[4] == "INV-77" and r[5] == "Raivens_SBI" for r in rows))
check("other batch untouched", count("vendor LIKE 'AWAITING:%'") == 1)
check("approved batch off the awaiting list", [b["serials"] for b in run(dt.list_awaiting(db))] == [["S3"]])
check("approve again → 404", raises(404, lambda: dt.approve_awaiting(
    first["batch"], dt.ApproveIn(vendor="x", model_name="y"), db)))
check("reject approved → 404", raises(404, lambda: dt.reject_awaiting(first["batch"], db)))

print("\n3. reject")
run(dt.reject_awaiting(batches[0]["batch"], db))
check("rejected batch gone", count("vendor LIKE 'AWAITING:%'") == 0 and count("1=1") == 2)

print("\n4. other directions unchanged")
run(dt.bulk_create_device_transactions(dt.BulkDeviceTransactionIn(
    vendor="Shop", in_out=2, model_name="Raivens_SBI-", serials=["S1"]), db, STAFF))
check("staff OUT still works", count("in_out = 2") == 1)
check("OUT without vendor → 422", raises(422, lambda: dt.bulk_create_device_transactions(
    dt.BulkDeviceTransactionIn(in_out=2, model_name="m", serials=["S1"]), db, STAFF)))
run(dt.bulk_create_device_transactions(dt.BulkDeviceTransactionIn(
    vendor="FIA", in_out=1, model_name="Raivens_SBI-", price=10, serials=["S7"]), db, SUPER))
check("super admin IN books directly", count("in_out = 1 AND device_srno = 'S7' AND price = 10") == 1)

print(f"\n{PASS} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
