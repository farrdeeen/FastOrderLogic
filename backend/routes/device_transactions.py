"""
FastAPI router — device_transactions.py
Place in your routers/ or api/ directory and include in main.py:

    from routers.device_transactions import router as device_transactions_router
    app.include_router(device_transactions_router, prefix="/api")
"""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession  # swap for Session if sync

# ── Adjust this import to match your db dependency ──────────────────────────
from database import get_db  # yields AsyncSession or Session
# ─────────────────────────────────────────────────────────────────────────────

from auth.clerk_auth import require_device_entry, require_super_admin

# Both endpoints below were previously UNAUTHENTICATED — anyone who could reach
# the API could insert stock movements or read the serial ledger. The router-level
# dependency gates the whole thing on the "device-entry" page, which is now
# manager-and-above. Hiding the nav button was never access control.
router = APIRouter(
    tags=["Device Transactions"],
    dependencies=[Depends(require_device_entry)],
)

# A stock receipt whose serials haven't been scanned yet is a single placeholder
# row in device_transaction: in_out = PENDING_IN and device_srno = "PENDING:<qty>".
# It must NOT be in_out = 1 — dashboard stock recon, the last-IN-price lookups
# and serial→model lookups all filter on in_out = 1 and would count a phantom
# unit. Assigning serials replaces the placeholder with real in_out = 1 rows.
PENDING_IN = 9
PENDING_PREFIX = "PENDING:"


# ── Request / Response schemas ───────────────────────────────────────────────

class BulkDeviceTransactionIn(BaseModel):
    vendor: str = Field(..., max_length=255)
    in_out: int = Field(..., ge=1, le=3, description="1 = In, 2 = Out, 3 = Return")
    model_name: str = Field(..., max_length=100)
    price: Optional[float] = Field(None, ge=0)
    serials: List[str] = Field(..., min_items=1)
    order_id: Optional[str] = Field(None, max_length=50)
    sku_id: Optional[str] = Field(None, max_length=100)
    remarks: Optional[str] = Field(None, max_length=255)


class DeviceTransactionOut(BaseModel):
    auto_id: int
    device_srno: str
    model_name: str
    sku_id: Optional[str]
    order_id: Optional[str]
    in_out: int
    create_date: date
    price: Optional[float]
    remarks: Optional[str]
    vendor: Optional[str]

    class Config:
        from_attributes = True


class BulkInsertResult(BaseModel):
    inserted: int
    rows: List[DeviceTransactionOut]


class PendingIn(BaseModel):
    vendor: str = Field(..., max_length=255)
    model_name: str = Field(..., max_length=100)
    quantity: int = Field(..., ge=1)
    price: Optional[float] = Field(None, ge=0)
    order_id: Optional[str] = Field(None, max_length=50)
    remarks: Optional[str] = Field(None, max_length=255)


class PendingOut(DeviceTransactionOut):
    quantity: int


class AssignIn(BaseModel):
    serials: List[str] = Field(..., min_items=1)


# ── Helpers ──────────────────────────────────────────────────────────────────

INSERT_SQL = text("""
    INSERT INTO device_transaction
        (device_srno, model_name, sku_id, order_id, in_out, price, remarks, create_date, vendor)
    VALUES
        (:device_srno, :model_name, :sku_id, :order_id, :in_out, :price, :remarks,  :create_date, :vendor)
""")

FETCH_SQL = text("""
    SELECT auto_id, device_srno, model_name, sku_id, order_id,
           in_out, create_date, price, remarks, vendor
    FROM device_transaction
    WHERE auto_id = :auto_id
""")


def _clean_serials(serials: List[str]) -> List[str]:
    """Trimmed, de-duplicated (order kept); 422 if nothing usable."""
    seen = set()
    unique = [s.strip() for s in serials if s.strip() and not (s.strip() in seen or seen.add(s.strip()))]
    if not unique:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No valid serial numbers provided.",
        )
    return unique


def _insert_rows(db, fields: dict, serials: List[str]) -> List[DeviceTransactionOut]:
    """One device_transaction row per serial, all sharing *fields*. No commit."""
    rows = []
    for srno in serials:
        result = db.execute(INSERT_SQL, {**fields, "device_srno": srno})
        rows.append(DeviceTransactionOut(**db.execute(FETCH_SQL, {"auto_id": result.lastrowid}).mappings().one()))
    return rows


def _pending_out(row) -> PendingOut:
    qty = row["device_srno"][len(PENDING_PREFIX):]
    return PendingOut(**row, quantity=int(qty) if qty.isdigit() else 1)


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.post(
    "/device-transactions/bulk",
    response_model=BulkInsertResult,
    status_code=status.HTTP_201_CREATED,
    summary="Bulk insert device transactions (one row per serial number)",
)
async def bulk_create_device_transactions(
    payload: BulkDeviceTransactionIn,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_device_entry),
):
    """
    Accepts a single transaction form submission and inserts one row per
    serial number.  All rows share the same vendor, model_name, price,
    in_out, and create_date (today).
    """
    # Stock comes in only through the super admin's pending tasks now; staff
    # scan serials against those (assign_pending) but never book an IN directly.
    if payload.in_out == 1 and not user.get("fol_is_super_admin"):
        raise HTTPException(status_code=403, detail="Only the super admin can record stock in.")

    unique_serials = _clean_serials(payload.serials)

    order_id = payload.order_id.strip() if payload.order_id else None
    if payload.in_out == 3 and not order_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Order ID is required for return transactions.",
        )

    inserted_rows = _insert_rows(
        db,
        {
            "model_name": payload.model_name.strip(),
            "sku_id": payload.sku_id.strip() if payload.sku_id else None,
            "order_id": order_id,
            "in_out": payload.in_out,
            "price": payload.price,
            "remarks": payload.remarks.strip() if payload.remarks else None,
            "create_date": date.today(),
            "vendor": payload.vendor.strip(),
        },
        unique_serials,
    )
    db.commit()

    return BulkInsertResult(inserted=len(inserted_rows), rows=inserted_rows)


@router.get(
    "/device-transactions",
    response_model=List[DeviceTransactionOut],
    summary="List recent device transactions",
)
async def list_device_transactions(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
):
    result = db.execute(
        text("SELECT * FROM device_transaction ORDER BY auto_id DESC LIMIT :limit"),
        {"limit": limit},
    )
    return [DeviceTransactionOut(**row) for row in result.mappings().all()]


# ── Pending IN tasks ─────────────────────────────────────────────────────────
# Super admin records the receipt (no serials); any device-entry user scans the
# serials later. Every write below is guarded by `AND in_out = PENDING_IN`, so a
# task that has already been assigned can't be edited, deleted or assigned twice —
# the second writer just gets a 404.

@router.get("/device-transactions/pending", response_model=List[PendingOut])
async def list_pending(db: AsyncSession = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT auto_id, device_srno, model_name, sku_id, order_id,
                   in_out, create_date, price, remarks, vendor
            FROM device_transaction
            WHERE in_out = :pending
            ORDER BY auto_id DESC
        """),
        {"pending": PENDING_IN},
    ).mappings().all()
    return [_pending_out(r) for r in rows]


@router.post(
    "/device-transactions/pending",
    response_model=PendingOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_super_admin)],
)
async def create_pending(payload: PendingIn, db: AsyncSession = Depends(get_db)):
    result = db.execute(
        INSERT_SQL,
        {
            "device_srno": f"{PENDING_PREFIX}{payload.quantity}",
            "model_name": payload.model_name.strip(),
            "sku_id": None,
            "order_id": payload.order_id.strip() if payload.order_id else None,
            "in_out": PENDING_IN,
            "price": payload.price,
            "remarks": payload.remarks.strip() if payload.remarks else None,
            "create_date": date.today(),
            "vendor": payload.vendor.strip(),
        },
    )
    row = db.execute(FETCH_SQL, {"auto_id": result.lastrowid}).mappings().one()
    db.commit()
    return _pending_out(row)


@router.put(
    "/device-transactions/pending/{auto_id}",
    response_model=PendingOut,
    dependencies=[Depends(require_super_admin)],
)
async def update_pending(auto_id: int, payload: PendingIn, db: AsyncSession = Depends(get_db)):
    result = db.execute(
        text("""
            UPDATE device_transaction
            SET device_srno = :device_srno, model_name = :model_name, order_id = :order_id,
                price = :price, remarks = :remarks, vendor = :vendor
            WHERE auto_id = :auto_id AND in_out = :pending
        """),
        {
            "auto_id": auto_id,
            "pending": PENDING_IN,
            "device_srno": f"{PENDING_PREFIX}{payload.quantity}",
            "model_name": payload.model_name.strip(),
            "order_id": payload.order_id.strip() if payload.order_id else None,
            "price": payload.price,
            "remarks": payload.remarks.strip() if payload.remarks else None,
            "vendor": payload.vendor.strip(),
        },
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Pending task not found (already assigned or deleted).")
    row = db.execute(FETCH_SQL, {"auto_id": auto_id}).mappings().one()
    db.commit()
    return _pending_out(row)


@router.delete(
    "/device-transactions/pending/{auto_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_super_admin)],
)
async def delete_pending(auto_id: int, db: AsyncSession = Depends(get_db)):
    result = db.execute(
        text("DELETE FROM device_transaction WHERE auto_id = :auto_id AND in_out = :pending"),
        {"auto_id": auto_id, "pending": PENDING_IN},
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Pending task not found (already assigned or deleted).")
    db.commit()


@router.post(
    "/device-transactions/pending/{auto_id}/assign",
    response_model=BulkInsertResult,
    status_code=status.HTTP_201_CREATED,
)
async def assign_pending(auto_id: int, payload: AssignIn, db: AsyncSession = Depends(get_db)):
    """Replace the placeholder with one in_out = 1 row per serial.

    The IN rows keep the task's create_date — the day the stock was received,
    not the day someone got round to scanning it.
    """
    unique_serials = _clean_serials(payload.serials)

    task = db.execute(
        text("""
            SELECT model_name, sku_id, order_id, price, remarks, create_date, vendor
            FROM device_transaction
            WHERE auto_id = :auto_id AND in_out = :pending
        """),
        {"auto_id": auto_id, "pending": PENDING_IN},
    ).mappings().first()
    if task is None:
        raise HTTPException(status_code=404, detail="Pending task not found (already assigned or deleted).")

    inserted_rows = _insert_rows(db, {**task, "in_out": 1}, unique_serials)
    # Two managers scanning the same task at once: only one DELETE hits a row,
    # the other rolls its inserts back — no duplicate serials.
    deleted = db.execute(
        text("DELETE FROM device_transaction WHERE auto_id = :auto_id AND in_out = :pending"),
        {"auto_id": auto_id, "pending": PENDING_IN},
    ).rowcount
    if deleted == 0:
        db.rollback()
        raise HTTPException(status_code=409, detail="Someone else just assigned this task.")
    db.commit()

    return BulkInsertResult(inserted=len(inserted_rows), rows=inserted_rows)
