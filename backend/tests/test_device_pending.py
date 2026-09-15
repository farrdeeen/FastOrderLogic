"""
tests/test_device_pending.py
────────────────────────────
Pending IN tasks on Bulk Device In/Out, run against an in-memory SQLite so the
real SQL in routes/device_transactions.py executes. Pins:

  1. A task is a placeholder row nothing else counts: in_out = 9, never 1.
  2. Assigning serials yields one in_out = 1 row per serial carrying the TASK's
     create_date (receipt day), and the placeholder is gone.
  3. Assign / edit / delete on an already-assigned id is a 404 — no double stock.

Run: python tests/test_device_pending.py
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


print("\n1. create task")
task = run(dt.create_pending(dt.PendingIn(vendor="FIA", model_name="Raivens_SBI-", quantity=3,
                                          price=2660, order_id="INV-77", remarks="box 2"), db))
check("stored as in_out = 9 (never 1)", count("in_out = 9") == 1 and count("in_out = 1") == 0)
check("placeholder serial carries the qty", task.device_srno == "PENDING:3" and task.quantity == 3)
listed = run(dt.list_pending(db))
check("list shows it with parsed quantity", len(listed) == 1 and listed[0].quantity == 3)

print("\n2. edit before assignment")
edited = run(dt.update_pending(task.auto_id, dt.PendingIn(vendor="FIA", model_name="Raivens_SBI-",
                                                          quantity=2, price=2700, order_id="INV-77"), db))
check("qty and price updated", edited.quantity == 2 and float(edited.price) == 2700)

print("\n3. assign serials")
# Backdate the task so the test proves the IN rows inherit ITS date, not today.
db.execute(text("UPDATE device_transaction SET create_date = '2026-09-01' WHERE auto_id = :id"), {"id": task.auto_id})
db.commit()
res = run(dt.assign_pending(task.auto_id, dt.AssignIn(serials=[" S1 ", "S2", "S2", ""]), db))
check("one IN row per unique serial", res.inserted == 2 and count("in_out = 1") == 2)
check("placeholder gone", count("in_out = 9") == 0)
rows = db.execute(text("SELECT device_srno, vendor, price, create_date, order_id FROM device_transaction WHERE in_out = 1 ORDER BY auto_id")).all()
check("rows carry the task's fields and receipt date",
      [r[0] for r in rows] == ["S1", "S2"]
      and all(r[1] == "FIA" and float(r[2]) == 2700 and str(r[3]) == "2026-09-01" and r[4] == "INV-77" for r in rows))


def raises_404(fn):
    try:
        run(fn())
    except HTTPException as e:
        return e.status_code == 404
    return False


print("\n4. already-assigned id is inert")
check("assign again → 404", raises_404(lambda: dt.assign_pending(task.auto_id, dt.AssignIn(serials=["S9"]), db)))
check("edit → 404", raises_404(lambda: dt.update_pending(task.auto_id, dt.PendingIn(vendor="x", model_name="y", quantity=1), db)))
check("delete → 404", raises_404(lambda: dt.delete_pending(task.auto_id, db)))
check("no extra rows leaked", count("1=1") == 2)

print("\n5. staff cannot book stock in directly")
STAFF = {"fol_is_super_admin": False}
SUPER = {"fol_is_super_admin": True}
bulk_in = dt.BulkDeviceTransactionIn(vendor="FIA", in_out=1, model_name="Raivens_SBI-", serials=["S7"])
try:
    run(dt.bulk_create_device_transactions(bulk_in, db, STAFF)); check("staff IN → 403", False)
except HTTPException as e:
    check("staff IN → 403", e.status_code == 403)
run(dt.bulk_create_device_transactions(dt.BulkDeviceTransactionIn(vendor="Shop", in_out=2, model_name="Raivens_SBI-", serials=["S1"]), db, STAFF))
check("staff OUT still works", count("in_out = 2") == 1)
run(dt.bulk_create_device_transactions(bulk_in, db, SUPER))
check("super admin IN works", count("in_out = 1 AND device_srno = 'S7'") == 1)

print("\n6. delete an open task")
t2 = run(dt.create_pending(dt.PendingIn(vendor="Proedge", model_name="DaSh_antenna", quantity=10), db))
run(dt.delete_pending(t2.auto_id, db))
check("deleted", count("in_out = 9") == 0)

print(f"\n{PASS} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
