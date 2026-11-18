"""Bulk order upload, review, and the batch workspace that follows it.

  parse    an uploaded dispatch sheet -> drafts (no writes at all)
  commit   reviewed drafts -> real orders, through routes/orders.create_order
           so a bulk order is indistinguishable from a manually keyed one
  batch    everything after confirmation, keyed on bulk_po: serials, the batch
           invoice number, the slip payloads, and the export
  slips    the branding templates those labels print with

The only thing separating a bulk order from any other is orders.bulk_po,
orders.bulk_party and orders.bulk_master_customer_id, three nullable columns
this module provisions itself. Channel
stays "offline", the order id comes from the same generator, and the items land
in order_items the same way — so bulk orders show up in the main orders table,
the dashboard and the courier flows with nothing special about them.

Serials and the courier push are deliberately *not* reimplemented here: both
delegate to the endpoints the single-order screens already use
(orders.save_serial_numbers, /couriers/push), so there is one code path per
operation and no second version to keep in step.
"""

import logging
import re
import zipfile
from datetime import datetime
from io import BytesIO
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from auth.clerk_auth import require_page
from database import SessionLocal
from routes.delhivery import build_pod_payload
from routes.orders import (
    AddressCreate,
    OrderCreate,
    OrderItemIn,
    create_customer_address,
    create_order,
    notify_order_change,
    save_serial_numbers,
)
from services.bulk_order_service import (
    TEMPLATE_HEADERS,
    TEMPLATE_WIDTHS,
    customer_name_for,
    estimate_unit_rates,
    one_line,
    parse_sheet,
    remarks_for,
    template_row,
)
from services.bulk_slip_pdf import load_logo, slip_pdf
from services.chat_media_service import save_media_bytes
from services.courier_tracking import tracking_for
from services.shipment_tracker import RTO_SQL, ensure_table as ensure_tracking_table
from services.xlsx_reader import read_rows
from services.xlsx_writer import write_sheet

logger = logging.getLogger(__name__)

# Entering orders in bulk is entering orders — no separate grant to administer.
require_bulk = require_page("create-order")

router = APIRouter(prefix="/bulk-orders", tags=["Bulk Orders"], dependencies=[Depends(require_bulk)])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ROWS = 500


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Self-provisioning schema ─────────────────────────────────────────────────
_SCHEMA_READY = False

_TEMPLATE_DDL = """
CREATE TABLE IF NOT EXISTS dispatch_templates (
    template_id       INT           NOT NULL AUTO_INCREMENT,
    name              VARCHAR(120)  NOT NULL,
    logo_url          VARCHAR(500)  NULL,
    warehouse_address VARCHAR(1000) NULL,
    created_at        DATETIME      NOT NULL,
    PRIMARY KEY (template_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


_BULK_COLUMNS = {
    "bulk_po": "ALTER TABLE orders ADD COLUMN bulk_po VARCHAR(40) NULL",
    "bulk_party": "ALTER TABLE orders ADD COLUMN bulk_party VARCHAR(120) NULL",
    # Set only on batches the operator billed to one master customer. It is
    # the same value as offline_customer_id on every row of such a batch, but
    # kept separately because it records an intent: that these consignees were
    # deliberately filed under one account, so the workspace must show each
    # address's own name rather than the shared customer's.
    "bulk_master_customer_id": "ALTER TABLE orders ADD COLUMN bulk_master_customer_id INT NULL",
    # Dispatch-desk note, per order, typed in the batch workspace: "reattempt",
    # "held at hub", "party asked to reship". Kept out of orders.remarks, which
    # this module writes and re-parses (PO | date | KO) and would clobber.
    "bulk_remark": "ALTER TABLE orders ADD COLUMN bulk_remark VARCHAR(255) NULL",
}


def _order_columns(db: Session) -> set:
    return {row[0] for row in db.execute(text("SHOW COLUMNS FROM orders")).fetchall()}


def ensure_schema(db: Session) -> None:
    """Create dispatch_templates and the two bulk columns if absent. Idempotent.

    Each ALTER is allowed to fail and is then re-checked rather than trusted:
    two gunicorn workers booting together both see a column missing and both try
    to add it, and the loser must not be left thinking the migration never
    happened. No indexes — the table is small enough that the scan is free, and
    a failed CREATE INDEX after a committed ALTER (MySQL DDL cannot roll back)
    would wedge this function into failing on every later request.
    """
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    try:
        db.execute(text(_TEMPLATE_DDL))
        db.commit()
        # The RTO columns below read it; the tracker makes it too, but later.
        ensure_tracking_table(db)

        existing = _order_columns(db)
        for column, ddl in _BULK_COLUMNS.items():
            if column in existing:
                continue
            try:
                db.execute(text(ddl))
                db.commit()
            except Exception as exc:
                db.rollback()
                if column not in _order_columns(db):
                    raise
                logger.info("bulk orders: %s added by another worker (%s)", column, exc)

        _SCHEMA_READY = True
    except Exception as exc:
        db.rollback()
        logger.error("bulk orders: schema provisioning failed: %s", exc)
        raise HTTPException(500, "Bulk order storage is not available")


# ── Payloads ─────────────────────────────────────────────────────────────────
class DraftItem(BaseModel):
    product_id: Optional[int] = None
    qty: int = 1
    unit_price: float = 0.0
    gst_percent: float = 18.0


class Draft(BaseModel):
    row: Optional[int] = None
    name: str
    mobile: str
    address_line: str
    locality: str = ""
    city: str = ""
    state_id: Optional[int] = None
    pincode: str = ""
    landmark: str = ""
    amount: float = 0.0
    # "DS/KO CODE/Bank Name" from the sheet — per row, lands in remarks.
    ko_code: str = ""
    items: List[DraftItem] = []


class CommitPayload(BaseModel):
    po_number: str = ""
    po_date: str = ""
    # The buying party for the whole batch, typed at upload. Suffixed onto every
    # consignee's customer name and stored on each order for later grouping.
    party: str = ""
    payment_type: str = "cod"
    send_whatsapp: bool = False
    # When set, every row is filed under this existing offline_customer instead
    # of one customer per mobile. For buyers who put a single contact number on
    # the whole sheet, which the per-mobile rule would otherwise reject.
    master_customer_id: Optional[int] = None
    drafts: List[Draft]


class TemplatePayload(BaseModel):
    name: str
    logo_url: Optional[str] = None
    warehouse_address: Optional[str] = None


class SlipRequest(BaseModel):
    order_ids: List[str]


class SlipPdfRequest(SlipRequest):
    template_id: Optional[int] = None
    size: str = "A5"
    zip: bool = False


class SerialEntry(BaseModel):
    item_id: int
    serials: List[str] = []


class OrderSerials(BaseModel):
    order_id: str
    entries: List[SerialEntry] = []


class BatchSerialPayload(BaseModel):
    orders: List[OrderSerials]


class InvoicePayload(BaseModel):
    invoice_number: str


class RemarkPayload(BaseModel):
    order_id: str
    remark: str = ""


class AddOrderPayload(BaseModel):
    payment_type: str = "cod"
    send_whatsapp: bool = False
    draft: Draft


# ── Blank sheet ──────────────────────────────────────────────────────────────
@router.get("/template")
def download_template(db: Session = Depends(get_db)):
    """The upload format as a real .xlsx, with one worked example row.

    Built from the parser's own header list, so what this hands out is by
    construction a file /parse accepts. The sample names products from the live
    catalogue because an example that fails to match on re-upload teaches the
    wrong thing about the format.
    """
    names = [
        row[0]
        for row in db.execute(
            text("""
                SELECT name FROM products
                WHERE name IS NOT NULL AND TRIM(name) <> ''
                ORDER BY COALESCE(is_visible, 1) DESC, product_id ASC
                LIMIT 2
            """)
        ).fetchall()
    ]

    blob = write_sheet(
        TEMPLATE_HEADERS,
        [template_row(names)],
        sheet_name="Dispatch Sheet",
        widths=TEMPLATE_WIDTHS,
    )
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="dispatch-sheet-format.xlsx"'},
    )


# ── Parse ────────────────────────────────────────────────────────────────────
@router.post("/parse")
async def parse_upload(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Read an uploaded .xlsx into reviewable drafts. Writes nothing."""
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Upload an .xlsx file")

    blob = await file.read()
    if not blob:
        raise HTTPException(400, "The uploaded file is empty")
    if len(blob) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "File is larger than 5 MB")

    try:
        rows = read_rows(BytesIO(blob))
    except Exception as exc:
        logger.warning("bulk orders: unreadable workbook %s: %s", file.filename, exc)
        raise HTTPException(400, "Could not read that workbook — is it a real .xlsx file?")

    if len(rows) > MAX_ROWS:
        raise HTTPException(400, f"Sheet has {len(rows)} rows; the limit is {MAX_ROWS}")

    result = parse_sheet(db, rows)
    if result["error"]:
        raise HTTPException(400, result["error"])
    result["filename"] = file.filename
    return result


# ── Commit ───────────────────────────────────────────────────────────────────
@router.post("/commit")
async def commit_drafts(payload: CommitPayload, db: Session = Depends(get_db)):
    """Create one real order per reviewed draft.

    Rows are independent: a draft that fails validation is reported back and the
    rest still land. Re-uploading the same sheet would duplicate the orders —
    the review screen is the guard against that, not the server.
    """
    ensure_schema(db)
    if not payload.drafts:
        raise HTTPException(400, "Nothing to create")

    # bulk_po is what the Slips tab finds these orders by, so a sheet that
    # carries no PO still gets a batch label — otherwise its orders would be
    # created and then be unreachable from the page that made them.
    po_number = (
        re.sub(r"[^A-Za-z0-9._-]", "", payload.po_number or "")[:40]
        or f"BATCH-{datetime.now():%Y%m%d-%H%M}"
    )
    party = one_line(payload.party)[:120]
    created, failed = [], []

    # offline_customer.mobile is UNIQUE, so two rows with the same number are one
    # customer, and committing both hands that customer two orders out of a single
    # batch. The review grid flags it first; this is the gate that actually holds,
    # since the grid can be bypassed by calling the API directly.
    #
    # A master customer makes that whole question moot: nothing is looked up by
    # mobile, so a repeated number is expected rather than a collision.
    seen_mobiles: dict = {}
    master_id = payload.master_customer_id

    for draft in payload.drafts:
        mobile = re.sub(r"\D", "", draft.mobile or "")[-10:]
        if mobile and not master_id and mobile in seen_mobiles:
            failed.append({
                "row": draft.row,
                "name": draft.name,
                "error": f"mobile {mobile} already used by row {seen_mobiles[mobile]} "
                         "in this batch — one customer cannot take two orders",
            })
            continue

        try:
            order_id, customer_name, reused_as = await _create_one(
                db, draft, payload, po_number, party
            )
            if mobile:
                seen_mobiles[mobile] = draft.row
            entry = {"row": draft.row, "order_id": order_id, "name": customer_name}
            if reused_as:
                # Same mobile already on file under a different name. The order
                # is correct — say so rather than let it look like a clean run.
                entry["note"] = f"mobile already on file as “{reused_as}” — customer record shared"
            created.append(entry)
        except HTTPException as exc:
            db.rollback()
            failed.append({"row": draft.row, "name": draft.name, "error": str(exc.detail)})
        except Exception as exc:
            db.rollback()
            logger.exception("bulk orders: row %s failed", draft.row)
            failed.append({"row": draft.row, "name": draft.name, "error": str(exc)})

    return {"created": created, "failed": failed, "po_number": po_number, "party": party}


async def _create_one(
    db: Session, draft: Draft, payload: CommitPayload, po_number: str, party: str
) -> tuple:
    items = [i for i in draft.items if i.product_id and i.qty > 0]
    if not items:
        raise HTTPException(400, "No matched products on this row")
    if not draft.state_id:
        raise HTTPException(400, "State is not set")
    if len(re.sub(r"\D", "", draft.pincode)) != 6:
        raise HTTPException(400, "Pincode must be 6 digits")
    mobile = re.sub(r"\D", "", draft.mobile)[-10:]
    if len(mobile) != 10:
        raise HTTPException(400, "Mobile must be 10 digits")
    if not draft.name.strip():
        raise HTTPException(400, "Consignee name is blank")
    if not (draft.address_line or "").strip():
        raise HTTPException(400, "Address is blank")

    customer_name = customer_name_for(draft.name, party)

    # A master customer short-circuits the whole per-mobile identity dance: the
    # operator already named the account these consignees belong to. The
    # address still carries this row's own name and number, which is what the
    # slip, the courier and (for such a batch) the workspace table all show.
    if payload.master_customer_id:
        master = db.execute(
            text("SELECT customer_id FROM offline_customer WHERE customer_id = :cid"),
            {"cid": payload.master_customer_id},
        ).scalar()
        if not master:
            raise HTTPException(400, f"Master customer {payload.master_customer_id} not found")
        address = create_customer_address(
            AddressCreate(
                offline_customer_id=master,
                name=customer_name,
                mobile=mobile,
                pincode=re.sub(r"\D", "", draft.pincode),
                locality=(draft.locality or "").strip() or " ",
                address_line=(draft.address_line or "").strip(),
                city=(draft.city or "").strip(),
                state_id=draft.state_id,
                landmark=(draft.landmark or "").strip() or None,
                address_type="HOME",
            ),
            db,
        )
        try:
            return await _finish_order(
                db, draft, payload, po_number, party, master, address, items,
                customer_name, "",
            )
        except Exception:
            # Only the address is ours to undo — the master customer is
            # pre-existing and shared by every other row in the batch.
            _discard_partial_row(db, address["address_id"], None)
            raise

    # offline_customer.mobile is UNIQUE, so one mobile is exactly one customer.
    # Matching on the composed name as well (as this first did) misses the
    # existing row and then trips that index on the insert — which is how a
    # whole batch failed once. Two consignees who genuinely share a number
    # therefore share the customer record; dispatch sheets do contain that,
    # where a fallback number was pasted onto several rows. It costs nothing
    # operationally: the per-dispatch name, mobile and destination live on the
    # address, and that is what the slip and the courier actually use.
    existing = db.execute(
        text(
            "SELECT customer_id, name FROM offline_customer "
            "WHERE RIGHT(REGEXP_REPLACE(mobile, '[^0-9]', ''), 10) = :mobile "
            "ORDER BY customer_id LIMIT 1"
        ),
        {"mobile": mobile},
    ).mappings().first()

    reused_as = ""
    if existing:
        customer_id = existing["customer_id"]
        # Reported back, not silently swallowed — and the stored name is left
        # alone, since renaming a customer would rewrite their older orders too.
        if one_line(existing["name"]) != customer_name:
            reused_as = existing["name"] or ""
    else:
        result = db.execute(
            text("INSERT INTO offline_customer (name, mobile) VALUES (:name, :mobile)"),
            {"name": customer_name, "mobile": mobile},
        )
        customer_id = result.lastrowid
        db.commit()

    # From here on this row owns rows in the DB. If the order insert fails, they
    # have to go — the failed run that prompted this fix left ~45 orphan
    # customers and addresses behind for rows that never became orders.
    made_customer_id = None if existing else customer_id
    made_address_id = None

    try:
        # A fresh address every time on purpose: the sheet carries where *this*
        # dispatch goes, and a consignee's previous address is often a different site.
        address = create_customer_address(
            AddressCreate(
                offline_customer_id=customer_id,
                name=customer_name,
                mobile=mobile,
                pincode=re.sub(r"\D", "", draft.pincode),
                locality=(draft.locality or "").strip() or " ",
                address_line=(draft.address_line or "").strip(),
                city=(draft.city or "").strip(),
                state_id=draft.state_id,
                landmark=(draft.landmark or "").strip() or None,
                address_type="HOME",
            ),
            db,
        )
        made_address_id = address["address_id"]
        return await _finish_order(
            db, draft, payload, po_number, party, customer_id, address, items,
            customer_name, reused_as,
        )
    except Exception:
        _discard_partial_row(db, made_address_id, made_customer_id)
        raise


def _discard_partial_row(db: Session, address_id, customer_id) -> None:
    """Undo the address/customer this row created before it failed.

    Both are already committed by the time we get here, so this is a delete, not
    a rollback. Each is guarded on nothing referencing it: a row can fail *after*
    its order landed (the order_items loop, say), and deleting the address out
    from under a real order would be worse than the orphan this cleans up.
    """
    db.rollback()
    try:
        if address_id:
            db.execute(
                text(
                    "DELETE FROM address WHERE address_id = :aid "
                    "AND NOT EXISTS (SELECT 1 FROM orders WHERE address_id = :aid)"
                ),
                {"aid": address_id},
            )
        if customer_id:
            db.execute(
                text(
                    "DELETE FROM offline_customer WHERE customer_id = :cid "
                    "AND NOT EXISTS (SELECT 1 FROM orders WHERE offline_customer_id = :cid) "
                    "AND NOT EXISTS (SELECT 1 FROM address WHERE offline_customer_id = :cid)"
                ),
                {"cid": customer_id},
            )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("bulk orders: could not clean up a failed row: %s", exc)


async def _finish_order(
    db: Session, draft: Draft, payload: CommitPayload, po_number: str, party: str,
    customer_id: int, address: dict, items: list, customer_name: str, reused_as: str,
) -> tuple:

    # Merge again here, not only in the parser: the reviewer can resolve two
    # unmatched lines to the same product. Two order_items rows for one product
    # both claim its sku_id, and save_serial_numbers() deletes device_transaction
    # rows by (order_id, sku_id) — the second row would erase the first's serials.
    by_product: dict = {}
    for item in items:
        if item.product_id in by_product:
            by_product[item.product_id].qty += item.qty
        else:
            by_product[item.product_id] = item.model_copy()

    order_items, subtotal, gst_total = [], 0.0, 0.0
    for item in by_product.values():
        line = round(item.unit_price * item.qty, 2)
        gst = round(line * item.gst_percent / 100, 2)
        subtotal += line
        gst_total += gst
        order_items.append(
            OrderItemIn(
                product_id=item.product_id,
                qty=item.qty,
                final_unit_price=round(item.unit_price, 2),
                line_total=line,
                gst_amount=gst,
            )
        )

    # Packet amount is what the consignee is charged, exactly like the manual
    # form's "override subtotal" — subtotal stays the sum of the priced lines.
    total_amount = round(draft.amount, 2) if draft.amount > 0 else round(subtotal, 2)

    result = await create_order(
        OrderCreate(
            offline_customer_id=customer_id,
            address_id=address["address_id"],
            total_items=sum(i.qty for i in order_items),
            subtotal=round(subtotal, 2),
            gst=round(gst_total, 2),
            delivery_charge=0,
            total_amount=total_amount,
            payment_type=payload.payment_type,
            channel="offline",
            send_whatsapp=payload.send_whatsapp,
            items=order_items,
        ),
        db,
    )

    order_id = result["order_id"]
    db.execute(
        text(
            "UPDATE orders SET bulk_po = :po, bulk_party = :party, remarks = :remarks, "
            "bulk_master_customer_id = :master WHERE order_id = :oid"
        ),
        {
            "po": po_number,
            "party": party or None,
            "remarks": remarks_for(po_number, payload.po_date, draft.ko_code) or None,
            "master": payload.master_customer_id,
            "oid": order_id,
        },
    )
    db.commit()
    return order_id, customer_name, reused_as


# ── Bulk order list ──────────────────────────────────────────────────────────
@router.get("/orders")
def list_bulk_orders(po_number: Optional[str] = None, limit: int = 500, db: Session = Depends(get_db)):
    """Orders created through this page, newest first."""
    ensure_schema(db)
    clause = "o.bulk_po = :po" if po_number else "o.bulk_po IS NOT NULL AND o.bulk_po <> ''"
    rows = db.execute(
        text(
            f"""
            SELECT o.order_id, o.bulk_po, o.bulk_party, o.remarks, o.created_at,
                   o.total_items, o.total_amount,
                   o.awb_number, o.courier_partner, o.payment_status, o.delivery_status,
                   oc.name AS customer_name, oc.mobile AS customer_mobile,
                   a.city, a.pincode
            FROM orders o
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN address a ON a.address_id = o.address_id
            WHERE {clause}
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT :lim
            """
        ),
        {"po": po_number, "lim": max(1, min(limit, 2000))},
    ).mappings().all()
    return [dict(r) for r in rows]


# "Pushed" means a courier gave us a real AWB. The placeholder the order form
# writes at creation is not one, and every count in this module has to agree
# with the workspace table, which reads the same rule.
_PUSHED_SQL = "(awb_number IS NOT NULL AND awb_number <> '' AND awb_number <> 'To be assigned')"
_INVOICED_SQL = "(invoice_number IS NOT NULL AND invoice_number <> '')"


@router.get("/po-numbers")
def list_po_numbers(db: Session = Depends(get_db)):
    """One row per batch, with enough to draw a tile without opening it."""
    ensure_schema(db)
    rows = db.execute(
        text(
            f"""
            SELECT bulk_po, MAX(bulk_party) AS bulk_party,
                   COUNT(*) AS orders, MAX(created_at) AS last_at,
                   MIN(remarks) AS any_remarks,
                   COALESCE(SUM(total_items), 0) AS units,
                   COALESCE(SUM(total_amount), 0) AS amount,
                   SUM(CASE WHEN {_PUSHED_SQL} THEN 1 ELSE 0 END) AS pushed,
                   SUM(CASE WHEN {_INVOICED_SQL} THEN 1 ELSE 0 END) AS invoiced
            FROM orders
            WHERE bulk_po IS NOT NULL AND bulk_po <> ''
            GROUP BY bulk_po
            ORDER BY last_at DESC
            LIMIT 100
            """
        )
    ).mappings().all()
    out = []
    for row in rows:
        entry = dict(row)
        entry["po_date"] = _split_remarks(entry.pop("any_remarks", None))["date"]
        entry["amount"] = float(entry["amount"] or 0)
        for key in ("orders", "units", "pushed", "invoiced"):
            entry[key] = int(entry[key] or 0)
        out.append(entry)
    return out


# How many pending rows the summary panel is willing to name. A batch that has
# just been created is entirely "pending push", and listing 500 of those would
# make the panel useless as well as heavy — past this the tile shows the count
# and says the rest are in the batch itself.
_PENDING_ROW_LIMIT = 400


@router.get("/pending-summary")
def pending_summary(db: Session = Depends(get_db)):
    """What is still owed across every batch: not pushed, not invoiced, or
    returned (RTO) and waiting for a re-dispatch AWB.

    Counts come from their own GROUP BY so they stay right no matter how many
    detail rows the limit below allows through.
    """
    ensure_schema(db)
    counts = db.execute(
        text(
            f"""
            SELECT bulk_po, MAX(bulk_party) AS bulk_party, MAX(created_at) AS last_at,
                   SUM(CASE WHEN NOT {_PUSHED_SQL} THEN 1 ELSE 0 END) AS pending_push,
                   SUM(CASE WHEN NOT {_INVOICED_SQL} THEN 1 ELSE 0 END) AS pending_invoice,
                   SUM(CASE WHEN {RTO_SQL} THEN 1 ELSE 0 END) AS pending_rto
            FROM orders o
            WHERE bulk_po IS NOT NULL AND bulk_po <> ''
              AND LEFT(UPPER(COALESCE(order_status,'')),3) <> 'REJ'
            GROUP BY bulk_po
            HAVING pending_push > 0 OR pending_invoice > 0 OR pending_rto > 0
            ORDER BY last_at DESC
            LIMIT 100
            """
        )
    ).mappings().all()
    if not counts:
        return []

    rows = db.execute(
        text(
            f"""
            SELECT o.bulk_po, o.order_id, o.bulk_remark, o.awb_number, o.invoice_number,
                   o.total_amount, o.delivery_status,
                   CASE WHEN o.bulk_master_customer_id IS NOT NULL
                        THEN a.name ELSE oc.name END AS customer_name,
                   a.city,
                   NOT {_PUSHED_SQL.replace("awb_number", "o.awb_number")} AS pending_push,
                   NOT {_INVOICED_SQL.replace("invoice_number", "o.invoice_number")} AS pending_invoice,
                   {RTO_SQL} AS rto
            FROM orders o
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN address a ON a.address_id = o.address_id
            WHERE o.bulk_po IS NOT NULL AND o.bulk_po <> ''
              AND LEFT(UPPER(COALESCE(o.order_status,'')),3) <> 'REJ'
              AND (NOT {_PUSHED_SQL.replace("awb_number", "o.awb_number")}
                   OR NOT {_INVOICED_SQL.replace("invoice_number", "o.invoice_number")}
                   OR {RTO_SQL})
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT :lim
            """
        ),
        {"lim": _PENDING_ROW_LIMIT},
    ).mappings().all()

    by_po: dict = {}
    for row in rows:
        by_po.setdefault(row["bulk_po"], []).append(
            {
                "order_id": row["order_id"],
                "customer_name": row["customer_name"] or "",
                "city": row["city"] or "",
                "bulk_remark": row["bulk_remark"] or "",
                "total_amount": float(row["total_amount"] or 0),
                "delivery_status": row["delivery_status"] or "",
                "pending_push": bool(row["pending_push"]),
                "pending_invoice": bool(row["pending_invoice"]),
                "rto": bool(row["rto"]),
            }
        )

    return [
        {
            "bulk_po": c["bulk_po"],
            "bulk_party": c["bulk_party"] or "",
            "pending_push": int(c["pending_push"] or 0),
            "pending_invoice": int(c["pending_invoice"] or 0),
            "pending_rto": int(c["pending_rto"] or 0),
            "orders": by_po.get(c["bulk_po"], []),
        }
        for c in counts
    ]


@router.get("/estimate-rates")
def estimate_rates(number: str, db: Session = Depends(get_db)):
    """GST-exclusive item rates from a Zoho Books estimate, to fill the batch
    workspace's invoice-rate overrides. Read-only on Zoho; still hand-editable."""
    import requests
    from routes.zoho import ZOHO_API_BASE, zoho_headers

    number = number.strip()
    if not number:
        raise HTTPException(400, "Enter an estimate number")
    found = requests.get(f"{ZOHO_API_BASE}/estimates", headers=zoho_headers(),
                         params={"estimate_number_contains": number}, timeout=20).json()
    if found.get("code") != 0:
        raise HTTPException(502, f"Zoho: {found.get('message') or 'lookup failed'}")
    # "EST NO-000767" or just "767": the full number, else the same trailing digits.
    digits = lambda v: str(int(re.sub(r"\D", "", v) or 0))
    ests = found.get("estimates") or []
    match = next((e for e in ests if str(e.get("estimate_number", "")).lower() == number.lower()), None) \
        or next((e for e in ests if digits(str(e.get("estimate_number", ""))) == digits(number)), None)
    if not match:
        raise HTTPException(404, f"Estimate {number} not found in Zoho")
    detail = requests.get(f"{ZOHO_API_BASE}/estimates/{match['estimate_id']}",
                          headers=zoho_headers(), timeout=20).json()
    if detail.get("code") != 0:
        raise HTTPException(502, f"Zoho: {detail.get('message') or 'could not read estimate'}")
    products = db.execute(text("SELECT product_id, name, zoho_sku FROM products")).mappings().all()
    rates, unmatched = estimate_unit_rates(detail.get("estimate") or {}, products)
    return {"estimate_number": match.get("estimate_number"), "customer_name": match.get("customer_name"),
            "rates": {str(k): v for k, v in rates.items()}, "unmatched": unmatched}


@router.get("/parties")
def list_parties(db: Session = Depends(get_db)):
    """Parties used on earlier batches, so the upload field can offer them back
    instead of relying on everyone spelling 'Vakrangee Limited' the same way."""
    ensure_schema(db)
    rows = db.execute(
        text(
            "SELECT bulk_party, MAX(created_at) AS last_at FROM orders "
            "WHERE bulk_party IS NOT NULL AND bulk_party <> '' "
            "GROUP BY bulk_party ORDER BY last_at DESC LIMIT 50"
        )
    ).mappings().all()
    return [r["bulk_party"] for r in rows]


# ── Batch workspace ──────────────────────────────────────────────────────────
# Everything that happens after the orders exist: serial entry, courier choice,
# the push, the batch invoice number, and the export. One batch = one bulk_po.

# The date segment must refuse a KO segment. remarks_for() drops the date when
# the sheet had none ("PO 094 | KO: BOB"), and without the lookahead the date
# group swallowed "KO: BOB" — which then printed as the Date column of the
# export and as the PO date on the batch tile.
_REMARKS_RE = re.compile(
    r"^(?:PO\s+(?P<po>[^|]*?))?\s*(?:\|(?!\s*KO:)\s*(?P<date>[^|]*?))?\s*(?:\|\s*KO:\s*(?P<ko>.*))?$"
)


def _split_remarks(remarks: Optional[str]) -> dict:
    """Pull PO / date / KO back out of the remarks line this module wrote.

    Best-effort by design: remarks stay editable from the order lightbox, and an
    operator who rewrites one gets blank cells in those export columns rather
    than a failed export.
    """
    match = _REMARKS_RE.match(one_line(remarks)) if remarks else None
    if not match:
        return {"po": "", "date": "", "ko": ""}
    return {
        "po": one_line(match.group("po")),
        "date": one_line(match.group("date")),
        "ko": one_line(match.group("ko")),
    }


def _batch_order_ids(db: Session, po_number: str) -> list:
    """Just the ids. _batch_orders() joins items and serials — far too much work
    when the caller only needs to know which orders belong to the batch."""
    rows = db.execute(
        text("SELECT order_id FROM orders WHERE bulk_po = :po ORDER BY created_at, order_id"),
        {"po": po_number},
    ).fetchall()
    return [r[0] for r in rows]


def _batch_orders(db: Session, po_number: str) -> list:
    """Every order in the batch, with its items and the serials assigned so far."""
    rows = db.execute(
        text(
            """
            SELECT o.order_id, o.bulk_po, o.bulk_party, o.remarks, o.created_at,
                   o.total_amount, o.awb_number, o.courier_partner, o.courier_wbn,
                   o.payment_status, o.payment_type, o.delivery_status, o.invoice_number,
                   o.bulk_master_customer_id, o.bulk_remark,
                   -- Under a master customer every row shares one customer
                   -- record, so its name says nothing about who this parcel is
                   -- for. The address does. Batches without one are unchanged.
                   CASE WHEN o.bulk_master_customer_id IS NOT NULL
                        THEN a.name ELSE oc.name END AS customer_name,
                   CASE WHEN o.bulk_master_customer_id IS NOT NULL
                        THEN a.mobile ELSE oc.mobile END AS customer_mobile,
                   a.address_line, a.locality, a.city, a.pincode, a.landmark,
                   s.name AS state_name
            FROM orders o
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN address a ON a.address_id = o.address_id
            LEFT JOIN state s ON s.state_id = a.state_id
            WHERE o.bulk_po = :po
            ORDER BY o.created_at ASC, o.order_id ASC
            """
        ),
        {"po": po_number},
    ).mappings().all()
    if not rows:
        return []

    # Items and their serials for the whole batch in one pass — a per-order query
    # would be 50+ round trips every time this screen refreshes.
    item_rows = db.execute(
        text(
            """
            SELECT oi.order_id, oi.item_id, oi.product_id, oi.quantity, oi.unit_price,
                   p.name AS product_name, p.sku_id, dt.device_srno
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            LEFT JOIN products p ON p.product_id = oi.product_id
            LEFT JOIN device_transaction dt
                ON dt.order_id = oi.order_id AND dt.sku_id = p.sku_id AND dt.in_out = 2
            WHERE o.bulk_po = :po
            ORDER BY oi.order_id, oi.item_id, dt.auto_id
            """
        ),
        {"po": po_number},
    ).mappings().all()

    items_by_order: dict = {}
    seen_items: dict = {}
    for row in item_rows:
        bucket = items_by_order.setdefault(row["order_id"], [])
        item = seen_items.get(row["item_id"])
        if item is None:
            item = {
                "item_id": row["item_id"],
                "product_id": row["product_id"],
                "product_name": row["product_name"] or "",
                "sku_id": row["sku_id"] or "",
                "quantity": int(row["quantity"] or 0),
                "unit_price": float(row["unit_price"] or 0),
                "serials": [],
            }
            seen_items[row["item_id"]] = item
            bucket.append(item)
        if row["device_srno"]:
            item["serials"].append(row["device_srno"])

    orders = []
    for row in rows:
        order = dict(row)
        order["items"] = items_by_order.get(row["order_id"], [])
        order["tracking"] = tracking_for(row)
        required = sum(i["quantity"] for i in order["items"])
        assigned = sum(len(i["serials"]) for i in order["items"])
        order["serials_required"] = required
        order["serials_assigned"] = assigned
        order["serial_status"] = (
            "complete" if assigned and assigned >= required else "partial" if assigned else "none"
        )
        order["pushed"] = bool(
            order.get("awb_number") and order["awb_number"] != "To be assigned"
        )
        orders.append(order)
    return orders


@router.get("/batch/{po_number}")
def get_batch(po_number: str, db: Session = Depends(get_db)):
    """The whole post-confirmation workspace for one batch."""
    ensure_schema(db)
    orders = _batch_orders(db, po_number)
    if not orders:
        raise HTTPException(404, f"No orders found for batch {po_number}")

    # Item + quantity summary across the batch — what actually has to leave the
    # warehouse, regardless of how it was split across consignees.
    summary: dict = {}
    for order in orders:
        for item in order["items"]:
            key = item["product_id"]
            entry = summary.setdefault(
                key,
                {
                    "product_id": key,
                    "product_name": item["product_name"],
                    "sku_id": item["sku_id"],
                    "quantity": 0,
                    "serials_assigned": 0,
                },
            )
            entry["quantity"] += item["quantity"]
            entry["serials_assigned"] += len(item["serials"])

    meta = _split_remarks(orders[0].get("remarks"))
    invoices = {o["invoice_number"] for o in orders if o["invoice_number"]}

    master_id = orders[0].get("bulk_master_customer_id")
    master_name = master_email = ""
    if master_id:
        row = db.execute(
            text("SELECT name, email FROM offline_customer WHERE customer_id = :cid"),
            {"cid": master_id},
        ).fetchone()
        if row:
            master_name, master_email = row.name or "", (row.email or "").strip()

    return {
        "po_number": po_number,
        "party": orders[0].get("bulk_party") or "",
        # Present only on batches filed under one account. The workspace uses it
        # to say so, and to explain why the consignee column reads off addresses.
        "master_customer_id": master_id,
        "master_customer_name": master_name,
        # Pre-fills the workspace's Zoho-customer email; the operator can change it.
        "master_customer_email": master_email,
        "po_date": meta["date"],
        "order_count": len(orders),
        "total_amount": sum(float(o["total_amount"] or 0) for o in orders),
        "total_qty": sum(s["quantity"] for s in summary.values()),
        "pushed_count": sum(1 for o in orders if o["pushed"]),
        "serials_done": sum(1 for o in orders if o["serial_status"] == "complete"),
        # One invoice number across the batch is the normal case; more than one
        # means it was set per order elsewhere, and the field shows blank rather
        # than pretending one of them speaks for all.
        "invoice_number": next(iter(invoices)) if len(invoices) == 1 else "",
        "summary": sorted(summary.values(), key=lambda s: s["product_name"]),
        "orders": orders,
    }


@router.post("/batch/{po_number}/serials")
def save_batch_serials(po_number: str, payload: BatchSerialPayload, db: Session = Depends(get_db)):
    """Save serials for many orders at once.

    Delegates per order to routes.orders.save_serial_numbers so bulk entry writes
    device_transaction exactly the way the order lightbox does — same in_out=2
    rows, same model-name lookup, same replace-by-SKU semantics.
    """
    ensure_schema(db)
    known = set(_batch_order_ids(db, po_number))
    saved, failed = [], []

    for entry in payload.orders:
        if entry.order_id not in known:
            failed.append({"order_id": entry.order_id, "error": "not in this batch"})
            continue
        rows = [
            {"item_id": e.item_id, "serials": [s.strip() for s in e.serials if s and s.strip()]}
            for e in entry.entries
        ]
        if not rows:
            continue
        try:
            result = save_serial_numbers(entry.order_id, {"entries": rows}, db)
            saved.append({"order_id": entry.order_id, "serial_status": result["serial_status"]})
        except HTTPException as exc:
            db.rollback()
            failed.append({"order_id": entry.order_id, "error": str(exc.detail)})
        except Exception as exc:
            db.rollback()
            logger.exception("bulk orders: serial save failed for %s", entry.order_id)
            failed.append({"order_id": entry.order_id, "error": str(exc)})

    return {"saved": saved, "failed": failed}


@router.post("/batch/{po_number}/order")
async def add_batch_order(po_number: str, payload: AddOrderPayload, db: Session = Depends(get_db)):
    """One more order in an existing batch — for a row the sheet upload missed.

    Goes through the exact same _create_one path a normal commit uses (same
    validation, same offline_customer reuse-by-mobile, same address/order
    creation), so the result is indistinguishable from the rest of the batch —
    just skipping the sheet-parsing step since there's no row to parse.
    """
    ensure_schema(db)
    row = db.execute(
        text(
            "SELECT bulk_party, remarks, bulk_master_customer_id "
            "FROM orders WHERE bulk_po = :po LIMIT 1"
        ),
        {"po": po_number},
    ).mappings().first()
    if not row:
        raise HTTPException(404, f"No orders found for batch {po_number}")

    party = row["bulk_party"] or ""
    po_date = _split_remarks(row["remarks"])["date"]
    commit_payload = CommitPayload(
        po_number=po_number, po_date=po_date, party=party,
        payment_type=payload.payment_type, send_whatsapp=payload.send_whatsapp,
        # Inherited, not asked for again: a row added to a master-customer batch
        # belongs to the same account as the rest of it.
        master_customer_id=row["bulk_master_customer_id"],
        drafts=[payload.draft],
    )

    order_id, customer_name, reused_as = await _create_one(
        db, payload.draft, commit_payload, po_number, party
    )
    result = {"order_id": order_id, "name": customer_name}
    if reused_as:
        result["note"] = f"mobile already on file as “{reused_as}” — customer record shared"
    return result


@router.post("/batch/{po_number}/invoice")
def set_batch_invoice(po_number: str, payload: InvoicePayload, db: Session = Depends(get_db)):
    """Stamp one invoice number onto every order in the batch."""
    ensure_schema(db)
    invoice = one_line(payload.invoice_number)[:30]
    if not invoice:
        raise HTTPException(400, "Invoice number cannot be empty")

    order_ids = _batch_order_ids(db, po_number)
    if not order_ids:
        raise HTTPException(404, f"No orders found for batch {po_number}")

    db.execute(
        text("UPDATE orders SET invoice_number = :inv, updated_at = :now WHERE bulk_po = :po"),
        {"inv": invoice, "now": datetime.now(), "po": po_number},
    )
    db.commit()
    # The main orders table is live over a websocket; without this the invoice
    # column there stays blank until someone reloads the page.
    for order_id in order_ids:
        notify_order_change(order_id, "updated")
    return {"success": True, "invoice_number": invoice, "orders": len(order_ids)}


@router.post("/batch/{po_number}/remark")
def set_order_remark(po_number: str, payload: RemarkPayload, db: Session = Depends(get_db)):
    """One order's dispatch-desk note. Saved on its own, the way a serial box is.

    Scoped to the batch on purpose: this endpoint is reachable from the
    workspace, so it may only write to orders that batch actually contains.
    """
    ensure_schema(db)
    if payload.order_id not in set(_batch_order_ids(db, po_number)):
        raise HTTPException(404, f"{payload.order_id} is not in batch {po_number}")

    remark = one_line(payload.remark)[:255]
    db.execute(
        text("UPDATE orders SET bulk_remark = :r, updated_at = :now WHERE order_id = :oid"),
        {"r": remark or None, "now": datetime.now(), "oid": payload.order_id},
    )
    db.commit()
    notify_order_change(payload.order_id, "updated")
    return {"success": True, "order_id": payload.order_id, "bulk_remark": remark}


# ── Concise cross-batch report ───────────────────────────────────────────────
_REPORT_HEADERS = [
    "PO Number", "PO Date", "Party", "Order ID", "Consignee", "Mobile",
    "City", "State", "Pincode", "Items", "Srno", "Amount", "Courier", "AWB",
    "Tracking Link", "Invoice No.", "Remark", "Payment", "Delivery Status",
]
_REPORT_WIDTHS = [11, 12, 22, 16, 26, 14, 16, 16, 10, 40, 20, 12, 13, 20, 48, 14, 30, 11, 14]


def _report_item_lines(items: list) -> list:
    """(Items, Srno) cells for one order: a line per serial, "Name * 1" each,
    then whatever quantity is still unserialled as one "Name * n" line."""
    lines = []
    for item in items:
        for srno in item["serials"][: item["quantity"]]:
            lines.append((f"{item['name']} * 1", srno))
        left = item["quantity"] - len(item["serials"])
        if left > 0:
            lines.append((f"{item['name']} * {left}", ""))
    return lines or [("", "")]


@router.get("/report")
def batch_report(party: Optional[str] = None, db: Session = Depends(get_db)):
    """Every bulk order on one sheet, one line each, PO number in column A.

    The per-batch export stays the full dispatch sheet; this is the short view
    across batches, filtered to a party when the list is.
    """
    ensure_schema(db)
    clause = "o.bulk_po IS NOT NULL AND o.bulk_po <> ''"
    if party:
        clause += " AND o.bulk_party = :party"
    rows = db.execute(
        text(
            f"""
            SELECT o.order_id, o.bulk_po, o.bulk_party, o.remarks, o.bulk_remark,
                   o.total_amount, o.awb_number, o.courier_partner,
                   o.invoice_number, o.payment_status, o.delivery_status,
                   CASE WHEN o.bulk_master_customer_id IS NOT NULL
                        THEN a.name ELSE oc.name END AS customer_name,
                   CASE WHEN o.bulk_master_customer_id IS NOT NULL
                        THEN a.mobile ELSE oc.mobile END AS customer_mobile,
                   a.city, a.pincode, s.name AS state_name
            FROM orders o
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN address a ON a.address_id = o.address_id
            LEFT JOIN state s ON s.state_id = a.state_id
            WHERE {clause}
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT 5000
            """
        ),
        {"party": party} if party else {},
    ).mappings().all()

    # Items and their dispatched serials, same join as _batch_orders().
    item_rows = db.execute(
        text(
            f"""
            SELECT oi.order_id, oi.item_id, oi.quantity, p.name, dt.device_srno
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            LEFT JOIN products p ON p.product_id = oi.product_id
            LEFT JOIN device_transaction dt
                ON dt.order_id = oi.order_id AND dt.sku_id = p.sku_id AND dt.in_out = 2
            WHERE {clause}
            ORDER BY oi.order_id, oi.item_id, dt.auto_id
            """
        ),
        {"party": party} if party else {},
    ).mappings().all()
    items_by_order: dict = {}
    seen_items: dict = {}
    for r in item_rows:
        item = seen_items.get(r["item_id"])
        if item is None:
            item = {"name": r["name"] or "", "quantity": int(r["quantity"] or 0), "serials": []}
            seen_items[r["item_id"]] = item
            items_by_order.setdefault(r["order_id"], []).append(item)
        if r["device_srno"]:
            item["serials"].append(r["device_srno"])

    sheet_rows = []
    for row in rows:
        meta = _split_remarks(row["remarks"])
        tracking = tracking_for(row)
        pushed = bool(row["awb_number"] and row["awb_number"] != "To be assigned")
        lines = _report_item_lines(items_by_order.get(row["order_id"], []))
        sheet_rows.append([
            row["bulk_po"] or "",
            meta["date"],
            row["bulk_party"] or "",
            row["order_id"],
            row["customer_name"] or "",
            row["customer_mobile"] or "",
            row["city"] or "",
            row["state_name"] or "",
            row["pincode"] or "",
            *lines[0],
            float(row["total_amount"] or 0),
            tracking["label"] if pushed else "",
            tracking["awb"] if pushed else "",
            tracking["link"],
            row["invoice_number"] or "",
            row["bulk_remark"] or "",
            row["payment_status"] or "",
            row["delivery_status"] or "",
        ])
        # Further items/serials sit under the order on their own rows, order cells blank.
        for name, srno in lines[1:]:
            sheet_rows.append([None] * 9 + [name, srno] + [None] * (len(_REPORT_HEADERS) - 11))

    label = re.sub(r"[^A-Za-z0-9._-]+", "-", party or "all-parties").strip("-") or "all"
    blob = write_sheet(
        _REPORT_HEADERS, sheet_rows, sheet_name="Bulk orders", widths=_REPORT_WIDTHS
    )
    filename = f"bulk-orders-{label}-{datetime.now():%Y%m%d}.xlsx"
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# Mirrors the uploaded sheet's columns, then everything the batch gained since.
_EXPORT_HEADERS = [
    "Sr. No.", "Date", "PO Number", "Party", "Consignee NAME", "Consignee MOBILE NO.",
    "DS/KO CODE/Bank Name", "Address", "POST OFFICE", "DISTRICT", "STATE", "PINCODE",
    "LANDMARK", "ITEM NAME * Quantity", "Amount on Packet",
    "Order ID", "Courier Partner", "AWB / Tracking No.", "Tracking Link",
    "Serial Numbers", "Invoice No.", "Remark", "Payment", "Delivery Status",
]
_EXPORT_WIDTHS = [7, 12, 11, 20, 28, 16, 18, 44, 20, 18, 16, 10, 22, 34, 14,
                  16, 14, 20, 48, 34, 14, 30, 11, 14]


@router.get("/batch/{po_number}/export")
def export_batch(po_number: str, db: Session = Depends(get_db)):
    """The uploaded sheet handed back with the order id, courier, AWB and
    tracking link filled in — one row per consignee, same order as upload."""
    ensure_schema(db)
    orders = _batch_orders(db, po_number)
    if not orders:
        raise HTTPException(404, f"No orders found for batch {po_number}")

    rows = []
    for index, order in enumerate(orders, start=1):
        meta = _split_remarks(order.get("remarks"))
        tracking = order["tracking"]
        rows.append([
            index,
            meta["date"],
            order.get("bulk_po") or po_number,
            order.get("bulk_party") or "",
            order.get("customer_name") or "",
            order.get("customer_mobile") or "",
            meta["ko"],
            order.get("address_line") or "",
            order.get("locality") or "",
            order.get("city") or "",
            order.get("state_name") or "",
            order.get("pincode") or "",
            order.get("landmark") or "",
            # Rebuilt in the sheet's own "Name * Qty" shape so the file round-trips.
            "\n".join(f"{i['product_name']} * {i['quantity']}" for i in order["items"]),
            float(order["total_amount"] or 0),
            order["order_id"],
            tracking["label"] if order["pushed"] else "",
            tracking["awb"] if order["pushed"] else "",
            tracking["link"],
            "\n".join(
                f"{i['sku_id'] or i['product_name']}: {', '.join(i['serials'])}"
                for i in order["items"] if i["serials"]
            ),
            order.get("invoice_number") or "",
            order.get("bulk_remark") or "",
            order.get("payment_status") or "",
            order.get("delivery_status") or "",
        ])

    blob = write_sheet(
        _EXPORT_HEADERS, rows, sheet_name=f"PO {po_number}"[:31], widths=_EXPORT_WIDTHS
    )
    safe_po = re.sub(r"[^A-Za-z0-9._-]+", "-", po_number).strip("-") or "batch"
    filename = f"dispatch-{safe_po}-{datetime.now():%Y%m%d}.xlsx"
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Slip data ────────────────────────────────────────────────────────────────
@router.post("/slips")
def slip_data(payload: SlipRequest, db: Session = Depends(get_db)):
    """Label payloads for a whole selection, in the order they were selected."""
    if not payload.order_ids:
        raise HTTPException(400, "Select at least one order")
    if len(payload.order_ids) > 200:
        raise HTTPException(400, "Print at most 200 slips at a time")
    slips = [p for oid in payload.order_ids if (p := build_pod_payload(db, oid))]
    if not slips:
        raise HTTPException(404, "None of those orders were found")
    return slips


def _slip_filename(slip: dict) -> str:
    """"06209#08793" + "Ravi K/Sons" → "06209-08793 - Ravi K-Sons.pdf"."""
    def clean(v):
        return re.sub(r"\s+", " ", re.sub(r'[#/\\:*?"<>|]+', "-", str(v or ""))).strip()
    name = clean((slip.get("address") or {}).get("name"))
    return f"{clean(slip['order_id'])}{' - ' + name if name else ''}.pdf"


@router.post("/slips/pdf")
def slip_pdfs(payload: SlipPdfRequest, db: Session = Depends(get_db)):
    """Vector PDF slips, one file per order: a lone PDF for one order without
    zip, otherwise a zip of them. The print-together job stays HTML (/slips)."""
    slips = slip_data(payload, db)
    template = None
    if payload.template_id:
        row = db.execute(
            text("SELECT name, logo_url, warehouse_address FROM dispatch_templates WHERE template_id = :t"),
            {"t": payload.template_id},
        ).mappings().first()
        template = dict(row) if row else None
    logo = load_logo(template.get("logo_url")) if template else None
    files = [(_slip_filename(s), slip_pdf(s, template, payload.size, logo)) for s in slips]

    if len(files) == 1 and not payload.zip:
        name, blob = files[0]
        media_type = "application/pdf"
    else:
        buf = BytesIO()
        # PDFs are already compressed; order ids lead every name, so none collide.
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            for fname, pdf in files:
                zf.writestr(fname, pdf)
        blob = buf.getvalue()
        name = f"slips-{datetime.now():%Y%m%d-%H%M}.zip"
        media_type = "application/zip"
    # filename* carries non-ASCII names; the plain one is the ASCII fallback.
    ascii_name = name.encode("ascii", "replace").decode().replace("?", "_")
    return Response(
        content=blob,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}',
        },
    )


# ── Templates ────────────────────────────────────────────────────────────────
@router.get("/templates")
def list_templates(db: Session = Depends(get_db)):
    ensure_schema(db)
    rows = db.execute(
        text(
            "SELECT template_id, name, logo_url, warehouse_address "
            "FROM dispatch_templates ORDER BY name ASC"
        )
    ).mappings().all()
    return [dict(r) for r in rows]


@router.post("/templates")
def save_template(payload: TemplatePayload, template_id: Optional[int] = None, db: Session = Depends(get_db)):
    ensure_schema(db)
    name = (payload.name or "").strip()[:120]
    if not name:
        raise HTTPException(400, "Template name is required")

    fields = {
        "name": name,
        "logo": (payload.logo_url or "").strip()[:500] or None,
        "address": (payload.warehouse_address or "").strip()[:1000] or None,
    }
    if template_id:
        db.execute(
            text(
                "UPDATE dispatch_templates SET name = :name, logo_url = :logo, "
                "warehouse_address = :address WHERE template_id = :tid"
            ),
            {**fields, "tid": template_id},
        )
    else:
        result = db.execute(
            text(
                "INSERT INTO dispatch_templates (name, logo_url, warehouse_address, created_at) "
                "VALUES (:name, :logo, :address, :now)"
            ),
            {**fields, "now": datetime.now()},
        )
        template_id = result.lastrowid
    db.commit()
    return {"success": True, "template_id": template_id}


@router.delete("/templates/{template_id}")
def delete_template(template_id: int, db: Session = Depends(get_db)):
    ensure_schema(db)
    db.execute(text("DELETE FROM dispatch_templates WHERE template_id = :tid"), {"tid": template_id})
    db.commit()
    return {"success": True}


@router.post("/templates/logo")
async def upload_logo(file: UploadFile = File(...)):
    """Store a template logo and hand back its public URL."""
    content_type = (file.content_type or "").lower()
    if not content_type.startswith("image/"):
        raise HTTPException(400, "Logo must be an image")
    blob = await file.read()
    if not blob:
        raise HTTPException(400, "The uploaded logo is empty")
    if len(blob) > 2 * 1024 * 1024:
        raise HTTPException(400, "Logo must be under 2 MB")
    saved = save_media_bytes(
        blob,
        filename=file.filename or "logo.png",
        folder="dispatch-templates",
        content_type=content_type,
    )
    return {"logo_url": saved["public_url"], "filename": saved["filename"]}
