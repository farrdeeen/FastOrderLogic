"""
FastAPI router — device_transactions.py
Place in your routers/ or api/ directory and include in main.py:

    from routers.device_transactions import router as device_transactions_router
    app.include_router(device_transactions_router, prefix="/api")
"""

import uuid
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

# Staff book stock in on the spot (item + serials, real in_out = 1 rows, so
# stock counts at once); the super admin later approves the batch with the
# vendor, invoice and price, which staff never see. Until then the batch's rows
# carry vendor = "AWAITING:<batch>" and price NULL. The last-IN-price lookups
# (dropdowns, bulk_order_service) go by sku_id, which these rows never have, so
# an unpriced row can't read as a ₹0 cost there.
AWAITING_PREFIX = "AWAITING:"


# ── Request / Response schemas ───────────────────────────────────────────────

class BulkDeviceTransactionIn(BaseModel):
    # Optional only for a staff IN, which the super admin completes on approval.
    vendor: Optional[str] = Field(None, max_length=255)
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


class AwaitingBatch(BaseModel):
    batch: str
    model_name: str
    create_date: date
    remarks: Optional[str]
    serials: List[str]


class ApproveIn(BaseModel):
    vendor: str = Field(..., max_length=255)
    model_name: str = Field(..., max_length=100)
    price: Optional[float] = Field(None, ge=0)
    order_id: Optional[str] = Field(None, max_length=50)
    remarks: Optional[str] = Field(None, max_length=255)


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


def _strip(value: Optional[str]) -> Optional[str]:
    return value.strip() or None if value else None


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

    A staff IN books the stock now, but vendor, price and invoice are dropped
    here and filled in by approve_awaiting.
    """
    unique_serials = _clean_serials(payload.serials)

    if payload.in_out == 1 and not user.get("fol_is_super_admin"):
        fields = {
            "model_name": payload.model_name.strip(),
            "sku_id": None,
            "order_id": None,
            "in_out": 1,
            "price": None,
            "remarks": _strip(payload.remarks),
            "create_date": date.today(),
            "vendor": f"{AWAITING_PREFIX}{uuid.uuid4().hex[:12]}",
        }
    else:
        vendor = _strip(payload.vendor)
        order_id = _strip(payload.order_id)
        if not vendor:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Vendor is required.")
        if payload.in_out == 3 and not order_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Order ID is required for return transactions.",
            )
        fields = {
            "model_name": payload.model_name.strip(),
            "sku_id": _strip(payload.sku_id),
            "order_id": order_id,
            "in_out": payload.in_out,
            "price": payload.price,
            "remarks": _strip(payload.remarks),
            "create_date": date.today(),
            "vendor": vendor,
        }

    inserted_rows = _insert_rows(db, fields, unique_serials)
    db.commit()

    return BulkInsertResult(inserted=len(inserted_rows), rows=inserted_rows)


# ── Staff IN awaiting approval ───────────────────────────────────────────────
# Every write below matches on the AWAITING: vendor marker, which approval
# overwrites — so an approved batch can't be approved twice or rejected; the
# second writer just gets a 404.

@router.get("/device-transactions/awaiting", response_model=List[AwaitingBatch])
async def list_awaiting(db: AsyncSession = Depends(get_db)):
    rows = db.execute(
        text("""
            SELECT device_srno, model_name, create_date, remarks, vendor
            FROM device_transaction
            WHERE in_out = 1 AND vendor LIKE :marker
            ORDER BY auto_id
        """),
        {"marker": f"{AWAITING_PREFIX}%"},
    ).mappings().all()
    batches: dict = {}
    for r in rows:
        b = batches.setdefault(r["vendor"], {
            "batch": (r["vendor"] or "")[len(AWAITING_PREFIX):],
            "model_name": r["model_name"],
            "create_date": r["create_date"],
            "remarks": r["remarks"],
            "serials": [],
        })
        b["serials"].append(r["device_srno"])
    return list(reversed(batches.values()))  # newest batch first


@router.post(
    "/device-transactions/awaiting/{batch}/approve",
    dependencies=[Depends(require_super_admin)],
)
async def approve_awaiting(batch: str, payload: ApproveIn, db: AsyncSession = Depends(get_db)):
    """Fill in what staff couldn't: one UPDATE over every serial in the batch.
    The rows keep their create_date — the day staff received the stock."""
    vendor, model_name = _strip(payload.vendor), _strip(payload.model_name)
    if not vendor or not model_name:
        raise HTTPException(status_code=422, detail="Vendor and Item Name are required.")
    result = db.execute(
        text("""
            UPDATE device_transaction
            SET vendor = :vendor, model_name = :model_name,
                price = :price, order_id = :order_id, remarks = :remarks
            WHERE vendor = :marker AND in_out = 1
        """),
        {
            "marker": f"{AWAITING_PREFIX}{batch}",
            "vendor": vendor,
            "model_name": model_name,
            "price": payload.price,
            "order_id": _strip(payload.order_id),
            "remarks": _strip(payload.remarks),
        },
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Batch not found (already approved or rejected).")
    db.commit()
    return {"approved": result.rowcount}


@router.delete(
    "/device-transactions/awaiting/{batch}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_super_admin)],
)
async def reject_awaiting(batch: str, db: AsyncSession = Depends(get_db)):
    result = db.execute(
        text("DELETE FROM device_transaction WHERE vendor = :marker AND in_out = 1"),
        {"marker": f"{AWAITING_PREFIX}{batch}"},
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Batch not found (already approved or rejected).")
    db.commit()
