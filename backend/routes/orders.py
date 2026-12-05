import asyncio
import logging
import os
import re
from email.mime import base
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import text, or_, func, String
from sqlalchemy.exc import IntegrityError
from typing import Optional, List, Set
from datetime import datetime, timedelta
from auth.clerk_auth import get_current_user as require_user
from fastapi import Depends
from fastapi import Request
from pydantic import BaseModel
from database import SessionLocal
from models import Order
from sqlalchemy import Table, MetaData
from services.chat_service import notify_order_shipped
from services.order_notification_poller import notify_order_created_and_mark
from services.order_keys import ORDER_KEY_RETRIES, next_order_keys
from services.order_preferences import ensure_order_preference_columns, order_allows_whatsapp
from services.chat_service import normalize_phone

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orders", tags=["Orders"])

metadata = MetaData()

customer_tbl = Table("customer", metadata, autoload_with=SessionLocal().bind)
offline_customer_tbl = Table("offline_customer", metadata, autoload_with=SessionLocal().bind)


# ── Staying live across workers ──────────────────────────────────────────────
# Gunicorn runs several workers, each with its own memory, so the browser's
# websocket and the request that changes an order routinely land on DIFFERENT
# workers. An in-process broadcast therefore reaches only the clients that happen
# to share a worker with the writer, and every other open table misses the change
# silently — the same trap the price book documents at length in routes/pricing.py.
#
# Orders cannot reuse that module's single version counter: a client has to know
# WHICH order moved so it can refetch just that row, and several different orders
# can change between two probes. So the shared object is a small append-only event
# log in MySQL, which every worker can read.
_EVENT_DDL = """
CREATE TABLE IF NOT EXISTS order_change_events (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id VARCHAR(64) NULL,
    action VARCHAR(32) NOT NULL DEFAULT 'changed',
    created_at DATETIME NOT NULL,
    KEY idx_order_events_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

# How often a worker holding live clients looks for events another worker wrote.
# One indexed read of a table that is kept tiny by the pruning below.
WATCH_INTERVAL_SECONDS = max(
    0.2, float(os.getenv("ORDER_CHANGE_WATCH_SECONDS", "1") or 1)
)

# The log is a relay, not history: anything this old was delivered long ago.
EVENT_RETENTION_MINUTES = 60

# Pruned on a fixed cadence of writes rather than on a timer, so the cleanup is
# driven by the very thing that makes the table grow.
PRUNE_EVERY_EVENTS = 500

_EVENT_TABLE_READY = False


def _ensure_event_table(db) -> None:
    """Self-provision the log (same pattern as routes/pricing.py). Once/process."""
    global _EVENT_TABLE_READY
    if _EVENT_TABLE_READY:
        return
    db.execute(text(_EVENT_DDL))
    db.commit()
    _EVENT_TABLE_READY = True


class OrderChangeHub:
    def __init__(self):
        self.clients: Set[WebSocket] = set()
        self.loop = None
        # None means "not anchored yet". The watcher pins this to the newest
        # event before delivering anything: a client that has just connected
        # loaded the table fresh, so replaying the log at it would refetch every
        # order in there for nothing.
        self.last_seen: Optional[int] = None

    async def connect(self, websocket: WebSocket, since: Optional[int] = None):
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        # Re-anchor whenever this worker goes from idle to watched. While nobody
        # was connected the watcher skipped its probes, so the cursor is stale by
        # exactly the backlog the new client already has in hand.
        if not self.clients:
            self.last_seen = None
        self.clients.add(websocket)
        # A reconnecting tab says which event it saw last; the re-anchor above
        # would otherwise drop everything that moved while its socket was down.
        # The watcher may deliver some of these again — a refetch is idempotent.
        # ponytail: bounded by EVENT_RETENTION_MINUTES; a tab offline longer
        # than that needs a reload to catch up.
        missed, last_id = await asyncio.to_thread(_events_since, since)
        for payload in missed:
            await websocket.send_json(payload)
        await websocket.send_json({"type": "orders_connected", "last_id": last_id})

    def disconnect(self, websocket: WebSocket):
        self.clients.discard(websocket)

    async def broadcast(self, payload: dict):
        dead_clients = []
        for websocket in list(self.clients):
            try:
                await websocket.send_json(payload)
            except Exception:
                dead_clients.append(websocket)
        for websocket in dead_clients:
            self.disconnect(websocket)


order_change_hub = OrderChangeHub()


def notify_order_change(order_id: Optional[str] = None, action: str = "changed"):
    """Record an order change so every worker's watcher can ring its own clients.

    This deliberately does NOT also broadcast in-process. A second, faster path
    would have to be de-duplicated against the log, and the obvious way to do
    that — advancing this worker's cursor past its own event — silently swallows
    anything another worker wrote in between. One path, one delivery, no races.
    The staffer who made the change does not wait on it either way: the table
    patches their own row optimistically the moment the action returns.

    Never raises. A change that cannot be announced must still be a change that
    was made, so a failure here is logged and dropped rather than surfaced to the
    request that triggered it.
    """
    db = None
    try:
        # Inside the try: handing out a session is itself a thing that fails when
        # the database is down, and that must not reach the caller either.
        db = SessionLocal()
        _ensure_event_table(db)
        result = db.execute(
            text(
                "INSERT INTO order_change_events (order_id, action, created_at) "
                "VALUES (:order_id, :action, :now)"
            ),
            {"order_id": order_id, "action": action, "now": datetime.utcnow()},
        )
        event_id = int(result.lastrowid or 0)
        if event_id and event_id % PRUNE_EVERY_EVENTS == 0:
            db.execute(
                text("DELETE FROM order_change_events WHERE created_at < :cutoff"),
                {
                    "cutoff": datetime.utcnow()
                    - timedelta(minutes=EVENT_RETENTION_MINUTES)
                },
            )
        db.commit()
    except Exception as exc:
        logger.warning("orders: could not record change event: %s", exc)
    finally:
        if db is not None:
            db.close()


def _event_payload(row) -> dict:
    return {
        "type": "orders_changed",
        "id": int(row.id),
        "action": row.action,
        "order_id": row.order_id,
        "updated_at": (
            row.created_at.isoformat()
            if hasattr(row.created_at, "isoformat")
            else str(row.created_at)
        ),
    }


def _events_since(since: Optional[int]):
    """(payloads after `since`, newest event id). Never raises."""
    db = None
    try:
        db = SessionLocal()
        _ensure_event_table(db)
        last_id = int(
            db.execute(text("SELECT COALESCE(MAX(id), 0) FROM order_change_events")).scalar()
            or 0
        )
        if not since:
            return [], last_id
        rows = db.execute(
            text(
                "SELECT id, order_id, action, created_at FROM order_change_events "
                "WHERE id > :since ORDER BY id LIMIT 500"
            ),
            {"since": since},
        ).fetchall()
        return [_event_payload(r) for r in rows], last_id
    except Exception as exc:
        logger.warning("orders: could not replay change events: %s", exc)
        return [], None
    finally:
        if db is not None:
            db.close()


async def _watch_order_events() -> None:
    """Deliver events written by ANY worker to the clients held by THIS one.

    Only probes while someone is connected, so an idle worker costs nothing.
    """
    while True:
        try:
            await asyncio.sleep(WATCH_INTERVAL_SECONDS)
            if not order_change_hub.clients:
                continue

            db = SessionLocal()
            try:
                _ensure_event_table(db)
                if order_change_hub.last_seen is None:
                    order_change_hub.last_seen = int(
                        db.execute(
                            text("SELECT COALESCE(MAX(id), 0) FROM order_change_events")
                        ).scalar()
                        or 0
                    )
                    continue
                rows = db.execute(
                    text(
                        "SELECT id, order_id, action, created_at "
                        "FROM order_change_events WHERE id > :since ORDER BY id"
                    ),
                    {"since": order_change_hub.last_seen},
                ).fetchall()
            finally:
                db.close()

            for row in rows:
                # Advanced per row, so a send that fails midway is retried from
                # the event it stopped on rather than skipping the rest.
                order_change_hub.last_seen = int(row.id)
                await order_change_hub.broadcast(_event_payload(row))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - the watcher must never die
            logger.warning("orders: change watcher error: %s", exc)


_WATCHER: Optional[asyncio.Task] = None


def start_order_change_watcher() -> None:
    """Called once per worker from the app startup hook."""
    global _WATCHER
    if _WATCHER and not _WATCHER.done():
        return
    try:
        _WATCHER = asyncio.get_event_loop().create_task(_watch_order_events())
    except Exception as exc:  # pragma: no cover
        logger.warning("orders: could not start change watcher: %s", exc)


@router.websocket("/ws")
async def orders_ws(websocket: WebSocket):
    since = websocket.query_params.get("since")
    await order_change_hub.connect(
        websocket, int(since) if since and since.isdigit() else None
    )
    try:
        while True:
            # The client pings so it can tell a silently dead socket from a
            # quiet one; answering is all the heartbeat needs.
            if await websocket.receive_text() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        order_change_hub.disconnect(websocket)
    except Exception:
        order_change_hub.disconnect(websocket)


def get_global_suffix(db):
    result = db.execute(text("""
        SELECT CAST(SUBSTRING_INDEX(order_id, '#', -1) AS UNSIGNED) AS suffix
        FROM orders
        WHERE order_id REGEXP '^[0-9]{5}#[0-9]{5}$'
        ORDER BY suffix DESC LIMIT 1;
    """)).fetchone()
    if result and result[0] is not None:
        return int(result[0])
    return 0


def generate_order_id(db, offline_customer_id: int) -> str:
    if not offline_customer_id:
        raise ValueError("offline_customer_id is required for order_id generation")
    prefix = str(offline_customer_id).zfill(5)
    last_suffix = get_global_suffix(db)
    next_suffix = str(last_suffix + 1).zfill(5)
    return f"{prefix}#{next_suffix}"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()




# ================================
# Pydantic Models
# ================================
class OrderItemIn(BaseModel):
    product_id: int
    qty: int
    final_unit_price: float
    line_total: float
    gst_amount: float

class OrderCreate(BaseModel):
    customer_id: Optional[int] = None
    offline_customer_id: Optional[int] = None
    address_id: int
    total_items: int
    subtotal: float
    gst: float
    delivery_charge: float
    total_amount: float
    payment_type: str
    channel: str = "offline"
    items: List[OrderItemIn]
    send_whatsapp: bool = False

class UTRUpdate(BaseModel):
    utr_number: str
    # Staff ticked "full amount received": post the payment line into the accounts
    # chat so the accountant can quote-reply "received" (payment_receipt_service).
    notify_accounts: bool = False

class EmailUpdate(BaseModel):
    email: str

class MobileUpdate(BaseModel):
    mobile: str

class GstUpdate(BaseModel):
    gst_number: str = ""
    # The legal entity name printed on the GST certificate. With a GSTIN on the
    # customer, this IS the customer's name — Zoho invoices it as contact_name.
    business_name: str = ""

class ItemPriceUpdate(BaseModel):
    item_id: int
    unit_price: float

class ItemQuantityUpdate(BaseModel):
    item_id: int
    quantity: int
    remove_serials: Optional[List[str]] = None

class AddressUpdate(BaseModel):
    address_id: int

class ProductUpdate(BaseModel):
    item_id: int
    product_id: int

class AddOrderItem(BaseModel):
    product_id: int
    quantity: int
    unit_price: float

class AddressCreate(BaseModel):
    customer_id: Optional[int] = None
    offline_customer_id: Optional[int] = None
    name: str
    mobile: str
    pincode: str
    locality: str
    address_line: str
    city: str
    state_id: int
    landmark: Optional[str] = None
    alternate_phone: Optional[str] = None
    address_type: str = "HOME"
    email: Optional[str] = None
    gst: Optional[str] = None

class AWBUpdate(BaseModel):
    awb_number: str

class InvoiceNumberUpdate(BaseModel):
    invoice_number: str

class WhatsAppUpdate(BaseModel):
    send_whatsapp: bool

class DeliveryUpdate(BaseModel):
    status: str


# ================================
# OPTIMISED SQL FRAGMENT
# ─────────────────────────────────────────────────────────────────────────────
# KEY CHANGE vs original:
#   The correlated scalar subquery for serial_status was executing once per
#   row — i.e. 30 000 extra queries for a 30 k dataset, which is the
#   single biggest source of latency.
#
#   Replacement strategy: pre-aggregate device_transaction once via a
#   derived table (serial_agg) and JOIN it.  MySQL materialises this once,
#   then does a hash/index lookup per order row — O(n) instead of O(n²).
#
# Also replaced the two LEFT JOINs on customer/offline_customer with a single
# COALESCE-friendly join pattern so the query plan stays tight.
#
# Required indexes (run once in MySQL — idempotent):
#   CREATE INDEX IF NOT EXISTS idx_orders_created    ON orders (created_at DESC);
#   CREATE INDEX IF NOT EXISTS idx_orders_updated    ON orders (updated_at DESC);
#   CREATE INDEX IF NOT EXISTS idx_orders_pay        ON orders (payment_status);
#   CREATE INDEX IF NOT EXISTS idx_orders_del        ON orders (delivery_status);
#   CREATE INDEX IF NOT EXISTS idx_orders_channel    ON orders (channel);
#   CREATE INDEX IF NOT EXISTS idx_orders_cust_id    ON orders (customer_id);
#   CREATE INDEX IF NOT EXISTS idx_orders_off_id     ON orders (offline_customer_id);
#   CREATE INDEX IF NOT EXISTS idx_cust_id           ON customer (customer_id);
#   CREATE INDEX IF NOT EXISTS idx_off_cust_id       ON offline_customer (customer_id);
#   -- Covering index for the serial_agg derived table:
#   CREATE INDEX IF NOT EXISTS idx_dt_order_inout    ON device_transaction (order_id, in_out);
#   -- Covering index for order_items aggregation:
#   CREATE INDEX IF NOT EXISTS idx_oi_order          ON order_items (order_id);
# ================================
_ORDER_SELECT_SQL = """
    SELECT
        o.order_id,
        o.customer_id,
        o.offline_customer_id,
        o.address_id,
        o.total_items,
        o.total_amount,
        o.channel,
        o.payment_status,
        o.delivery_status,
        o.fulfillment_status,
        o.order_status,
        o.awb_number,
        -- Drives the courier colour-coding on the order ID and which partner the
        -- track click routes to. NULL means the order shipped before Ekart existed.
        o.courier_partner,
        -- Courier wallet deduction for this shipment, beside the AWB in the
        -- delivery cell. NULL until services/freight_sync prices it. The live
        -- column is spelled "frieght" — aliased here so the API stays readable.
        o.frieght AS freight,
        o.utr_number,
        o.invoice_number,
        o.created_at,
        o.updated_at,
        o.payment_type,
        COALESCE(o.send_whatsapp, 1) AS send_whatsapp,
        COALESCE(c.name,  oc.name)    AS cust_name,
        COALESCE(c.mobile, oc.mobile) AS cust_mobile,
        COALESCE(c.email,  oc.email)  AS cust_email,
        aff.affiliate_name AS affiliate_name,
        -- serial_status derived from pre-aggregated JOIN (replaces correlated subquery)
        CASE
            WHEN sa.total_serials IS NULL OR sa.total_serials = 0 THEN 'none'
            WHEN sa.total_serials >= oi_agg.total_qty            THEN 'complete'
            ELSE 'partial'
        END AS serial_status
    FROM orders o
    LEFT JOIN customer         c  ON c.customer_id  = o.customer_id
    LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
    -- Pre-aggregated serial counts per order (single pass over device_transaction)
    LEFT JOIN (
        SELECT order_id, COUNT(*) AS total_serials
        FROM   device_transaction
        WHERE  in_out = 2
        GROUP  BY order_id
    ) sa ON sa.order_id = o.order_id
    -- Pre-aggregated item quantity per order (single pass over order_items)
    LEFT JOIN (
        SELECT order_id, SUM(quantity) AS total_qty
        FROM   order_items
        GROUP  BY order_id
    ) oi_agg ON oi_agg.order_id = o.order_id
    -- Affiliate attribution: chat_sessions is tagged with affiliate_name when a
    -- lead comes in via services/affiliate_lead_poller.py. Matched by the last
    -- 10 digits of the mobile number (same normalisation pattern as
    -- routes/dashboard.py's _NM) since phone formats vary between tables.
    LEFT JOIN (
        SELECT
            RIGHT(REGEXP_REPLACE(phone_number COLLATE utf8mb4_0900_ai_ci, '[^0-9]', ''), 10) AS mob,
            MAX(affiliate_name) AS affiliate_name
        FROM chat_sessions
        WHERE lead_source = 'affiliate' AND affiliate_name IS NOT NULL AND affiliate_name <> ''
        GROUP BY mob
    ) aff ON aff.mob <> '' AND aff.mob = RIGHT(REGEXP_REPLACE(COALESCE(c.mobile, oc.mobile, '') COLLATE utf8mb4_0900_ai_ci, '[^0-9]', ''), 10)
"""

def _row_to_dict(row):
    """Convert a SQLAlchemy Row to the dict shape the frontend expects."""
    d = dict(row._mapping)
    cust_name   = d.pop("cust_name",   None)
    cust_mobile = d.pop("cust_mobile", None)
    cust_email  = d.pop("cust_email",  None)
    d["customer"] = (
        {"name": cust_name, "mobile": cust_mobile, "email": cust_email}
        if (cust_name or cust_mobile) else None
    )
    return d


def _get_order_summary(db: Session, order_id: str):
    row = db.execute(
        text(f"""
            {_ORDER_SELECT_SQL}
            WHERE o.order_id = :oid
            LIMIT 1
        """),
        {"oid": order_id},
    ).first()
    return _row_to_dict(row) if row else None


def initial_payment_status(channel: str, payment_type: str) -> str:
    """Status a staff-created order starts with. Offline orders are counter/B2B
    sales staff enter after the deal is done — paid whatever the type (UPI,
    online, credit…). Only prepaid used to count, which left every UPI/credit
    offline order 'pending' forever and sank the dashboard's offline conversion.
    Except an explicit "pending" type: staff chose it because the money isn't in."""
    pt = (payment_type or "").strip().lower()
    if pt == "pending":
        return "pending"
    if (channel or "").strip().lower() == "offline":
        return "paid"
    return "paid" if pt == "prepaid" else "pending"


# ================================
# CREATE ORDER
# ================================
@router.post("/create")
async def create_order(data: OrderCreate, db: Session = Depends(get_db)):
    has_send_whatsapp_column = ensure_order_preference_columns(db)
    if not data.address_id:
        raise HTTPException(status_code=400, detail="Address not selected")

    if data.offline_customer_id:
        prefix = f"{data.offline_customer_id:05d}"
    elif data.customer_id:
        prefix = f"{data.customer_id:05d}"
    else:
        raise HTTPException(400, "Customer is required")

    now = datetime.now()

    total_qty = sum(item.qty for item in data.items)
    delivery_per_unit = 0
    if data.delivery_charge and total_qty > 0:
        delivery_per_unit = round(data.delivery_charge / total_qty, 2)

    payment_status = initial_payment_status(data.channel, data.payment_type)

    # Both order_id and order_index are read-then-write, so a losing race shows
    # up as a duplicate-key error rather than bad data. Re-derive and retry.
    order = None
    order_id = ""
    for attempt in range(ORDER_KEY_RETRIES):
        order_id, order_index = next_order_keys(db, prefix)
        candidate = Order(
            order_id=order_id, customer_id=data.customer_id,
            offline_customer_id=data.offline_customer_id,
            address_id=data.address_id, total_items=data.total_items,
            subtotal=data.subtotal, gst=data.gst,
            delivery_charge=data.delivery_charge, total_amount=data.total_amount,
            channel=data.channel.lower(), payment_status=payment_status,
            delivery_status="NOT_SHIPPED", created_at=now, updated_at=now,
            order_index=order_index, payment_type=data.payment_type
        )
        db.add(candidate)
        try:
            db.commit()
            order = candidate
            break
        except IntegrityError as exc:
            db.rollback()
            logger.warning(
                "Order key collision on %s (attempt %s/%s): %s",
                order_id, attempt + 1, ORDER_KEY_RETRIES, exc.orig,
            )

    if order is None:
        raise HTTPException(
            status_code=409,
            detail="Could not allocate a unique order id — please retry",
        )

    db.refresh(order)

    if has_send_whatsapp_column:
        db.execute(
            text("UPDATE orders SET send_whatsapp = :send_whatsapp WHERE order_id = :oid"),
            {"send_whatsapp": 1 if data.send_whatsapp else 0, "oid": order_id},
        )
        db.commit()

    for it in data.items:
        new_unit_price = float(it.final_unit_price) if data.channel.lower() == "offline" else float(it.final_unit_price) + delivery_per_unit
        new_total_price = round(new_unit_price * it.qty, 2)
        result = db.execute(text("""
            INSERT INTO order_items (order_id, product_id, quantity, unit_price, total_price)
            VALUES (:oid, :pid, :qty, :unit, :line_total)
        """), {"oid": order_id, "pid": it.product_id, "qty": it.qty, "unit": new_unit_price, "line_total": new_total_price})
        item_id = result.lastrowid
        db.execute(text("""
            INSERT INTO order_details (item_id, order_id, product_id, sr_no)
            VALUES (:item_id, :order_id, :product_id, NULL)
        """), {"item_id": item_id, "order_id": order_id, "product_id": it.product_id})

    db.commit()

        # ── WhatsApp notification (non-blocking) ──────────────────────────────
    try:

        phone = None

        customer_name = ""

        address_line = ""

        if data.customer_id:

            cust = db.execute(

                text("SELECT name, mobile FROM customer WHERE customer_id = :cid"),

                {"cid": data.customer_id}

            ).first()

        elif data.offline_customer_id:

            cust = db.execute(

                text("SELECT name, mobile FROM offline_customer WHERE customer_id = :cid"),

                {"cid": data.offline_customer_id}

            ).first()

        else:

            cust = None

        if cust:

            phone = normalize_phone(cust.mobile)

            customer_name = cust.name or ""

        addr = db.execute(

            text("SELECT address_line, city, pincode FROM address WHERE address_id = :aid"),

            {"aid": data.address_id}

        ).first()

        if addr:

            address_line = f"{addr.address_line}, {addr.city} — {addr.pincode}"

        if phone and data.send_whatsapp:

            asyncio.create_task(

                notify_order_created_and_mark(
                    order_id=order_id,
                    phone=phone,
                    customer_name=customer_name,
                    amount=f"₹{data.total_amount:,.0f}",
                    address_line=address_line,
                    payment_status=payment_status,
                    source="orders_create",
                    send_followup_messages=False,
                )

            )

    except Exception as exc:

        import logging

        logging.getLogger(__name__).warning("WA notify_order_created failed: %s", exc)
    # ── END WhatsApp hook ─────────────────────────────────────────────────

    # Email the customer + admin for every manual order too (off-thread, no-op
    # unless SMTP is configured).
    try:
        import asyncio as _a
        from services.chat_service import _email_order_bg
        _a.create_task(_a.to_thread(_email_order_bg, order_id))
    except Exception as _exc:
        import logging as _lg
        _lg.getLogger(__name__).warning("order email schedule failed: %s", _exc)

    notify_order_change(order_id, "created")
    return {"success": True, "order_id": order_id}


# ================================
# COUNT ENDPOINT (fast, for skeleton hint)
# ================================
@router.get("/count")
def count_orders(
    _=Depends(require_user),
    payment_status: Optional[str] = Query(None),
    delivery_status: Optional[str] = Query(None),
    channel: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Ultra-fast row count (index-only scan).
    Recommended indexes:
        CREATE INDEX idx_orders_created_at ON orders (created_at DESC);
        CREATE INDEX idx_orders_payment    ON orders (payment_status);
        CREATE INDEX idx_orders_delivery   ON orders (delivery_status);
        CREATE INDEX idx_orders_channel    ON orders (channel);
    """
    query = db.query(func.count(Order.order_id))
    if payment_status:
        query = query.filter(func.lower(Order.payment_status) == payment_status.lower())
    if delivery_status:
        query = query.filter(func.lower(Order.delivery_status) == delivery_status.lower())
    if channel:
        query = query.filter(func.lower(Order.channel) == channel.lower())
    if date_from:
        query = query.filter(Order.created_at >= datetime.strptime(date_from, "%Y-%m-%d"))
    if date_to:
        query = query.filter(Order.created_at <= datetime.strptime(date_to, "%Y-%m-%d"))
    return {"count": query.scalar()}


# ================================
# RECENT CHANGES  — delta-sync endpoint
# ================================
@router.get("/recent-changes")
def recent_changes(
    _=Depends(require_user),
    since: str = Query(..., description="ISO 8601 datetime; returns rows with updated_at > since"),
    db: Session = Depends(get_db),
):
    """
    Lightweight delta-sync endpoint kept as a manual/fallback refresh path.
    Uses the same optimised _ORDER_SELECT_SQL so serial_status is consistent.
    """
    try:
        since_dt = datetime.fromisoformat(since.replace("Z", "+00:00").replace("+00:00", ""))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid 'since' datetime format")

    sql = text(f"""
        {_ORDER_SELECT_SQL}
        WHERE o.updated_at > :since
        ORDER BY o.updated_at DESC
        LIMIT 200
    """)
    rows = db.execute(sql, {"since": since_dt}).fetchall()
    return [_row_to_dict(r) for r in rows]


@router.get("/summary/{order_id:path}")
def order_summary(order_id: str, _=Depends(require_user), db: Session = Depends(get_db)):
    row = _get_order_summary(db, order_id)
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return row


# ================================
# LIST ORDERS  (optimised for 30k+ rows)
# ─────────────────────────────────────────────────────────────────────────────
# Performance notes vs original:
#   • serial_status now uses pre-aggregated JOINs instead of a correlated
#     subquery — reduces from O(n²) to O(n) database work.
#   • The derived tables (sa, oi_agg) are computed once by MySQL and then
#     hash-joined, typically <100 ms even at 30 k rows.
#   • Pagination (limit/offset) stays the same so the frontend streams pages.
#
# Run these indexes once:
#   CREATE INDEX IF NOT EXISTS idx_orders_created    ON orders (created_at DESC);
#   CREATE INDEX IF NOT EXISTS idx_orders_updated    ON orders (updated_at DESC);
#   CREATE INDEX IF NOT EXISTS idx_orders_pay        ON orders (payment_status);
#   CREATE INDEX IF NOT EXISTS idx_orders_del        ON orders (delivery_status);
#   CREATE INDEX IF NOT EXISTS idx_orders_channel    ON orders (channel);
#   CREATE INDEX IF NOT EXISTS idx_orders_cust_id    ON orders (customer_id);
#   CREATE INDEX IF NOT EXISTS idx_orders_off_id     ON orders (offline_customer_id);
#   CREATE INDEX IF NOT EXISTS idx_cust_id           ON customer (customer_id);
#   CREATE INDEX IF NOT EXISTS idx_off_cust_id       ON offline_customer (customer_id);
#   CREATE INDEX IF NOT EXISTS idx_dt_order_inout    ON device_transaction (order_id, in_out);
#   CREATE INDEX IF NOT EXISTS idx_oi_order          ON order_items (order_id);
# ================================
@router.get("")
def list_orders(
    request: Request,
    _=Depends(require_user),
    payment_status: Optional[str] = Query(None),
    delivery_status: Optional[str] = Query(None),
    channel: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    limit: int = Query(300, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db)
):
    conditions = ["1=1"]
    params: dict = {"lim": limit, "off": offset}

    if payment_status:
        conditions.append("LOWER(o.payment_status) = :pay_status")
        params["pay_status"] = payment_status.lower()

    if delivery_status:
        conditions.append("LOWER(o.delivery_status) = :del_status")
        params["del_status"] = delivery_status.lower()

    if channel:
        conditions.append("LOWER(o.channel) = :channel")
        params["channel"] = channel.lower()

    if date_from:
        conditions.append("o.created_at >= :date_from")
        params["date_from"] = datetime.strptime(date_from, "%Y-%m-%d")

    if date_to:
        conditions.append("o.created_at <= :date_to")
        params["date_to"] = datetime.strptime(date_to, "%Y-%m-%d")

    if search:
        s = f"%{search.lower().strip()}%"
        params["search"] = s
        conditions.append("""(
            LOWER(o.order_id)        LIKE :search OR
            LOWER(o.payment_status)  LIKE :search OR
            LOWER(o.delivery_status) LIKE :search OR
            LOWER(CAST(o.awb_number AS CHAR)) LIKE :search OR
            LOWER(CAST(o.utr_number AS CHAR)) LIKE :search OR
            LOWER(COALESCE(c.name,  '')) LIKE :search OR
            LOWER(CAST(COALESCE(c.mobile, '') AS CHAR)) LIKE :search OR
            LOWER(COALESCE(oc.name, ''))  LIKE :search OR
            LOWER(CAST(COALESCE(oc.mobile,'') AS CHAR)) LIKE :search
        )""")

    where_clause = " AND ".join(conditions)

    sql = text(f"""
        {_ORDER_SELECT_SQL}
        WHERE {where_clause}
        ORDER BY o.created_at DESC
        LIMIT :lim OFFSET :off
    """)

    rows = db.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


# ================================
# PRODUCTS LIST (for dropdowns)
# ================================
@router.get("/products/list")
def list_products_for_orders(search: Optional[str] = Query(None), db: Session = Depends(get_db)):
    if search:
        like = f"%{search.lower()}%"
        rows = db.execute(text("""
            SELECT product_id AS id, name, sku_id, category_id FROM products
            WHERE is_visible = 1 AND (LOWER(name) LIKE :like OR LOWER(sku_id) LIKE :like)
            ORDER BY preference DESC, name ASC LIMIT 100
        """), {"like": like}).fetchall()
    else:
        rows = db.execute(text("""
            SELECT product_id AS id, name, sku_id, category_id FROM products
            WHERE is_visible = 1 ORDER BY preference DESC, name ASC LIMIT 200
        """)).fetchall()
    return [dict(row._mapping) for row in rows]


# ================================
# STATES LIST
# ================================
@router.get("/states/list")
def list_states(db: Session = Depends(get_db)):
    rows = db.execute(text("SELECT state_id, name FROM state ORDER BY name ASC")).fetchall()
    return [dict(row._mapping) for row in rows]


# ================================
# ADD ITEM TO EXISTING ORDER
# ================================
@router.post("/{order_id}/add-item")
def add_item_to_order(order_id: str, payload: AddOrderItem, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    product = db.execute(text("SELECT product_id, name FROM products WHERE product_id = :pid"), {"pid": payload.product_id}).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    total_price = round(payload.unit_price * payload.quantity, 2)
    result = db.execute(text("""
        INSERT INTO order_items (order_id, product_id, quantity, unit_price, total_price)
        VALUES (:oid, :pid, :qty, :unit, :total)
    """), {"oid": order_id, "pid": payload.product_id, "qty": payload.quantity, "unit": payload.unit_price, "total": total_price})
    item_id = result.lastrowid
    db.execute(text("""
        INSERT INTO order_details (item_id, order_id, product_id, sr_no)
        VALUES (:item_id, :order_id, :product_id, NULL)
    """), {"item_id": item_id, "order_id": order_id, "product_id": payload.product_id})

    totals = db.execute(text("SELECT SUM(total_price) AS total, SUM(quantity) AS items FROM order_items WHERE order_id = :oid"), {"oid": order_id}).first()
    order.total_amount = totals.total or 0
    order.total_items = totals.items or 0
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")

    return {"success": True, "item_id": item_id, "product_id": payload.product_id,
            "product_name": product.name, "quantity": payload.quantity,
            "unit_price": payload.unit_price, "total_price": total_price,
            "order_total": float(order.total_amount), "order_total_items": order.total_items}


# ================================
# REMOVE ITEM FROM ORDER
# ================================
@router.delete("/{order_id}/items/{item_id}")
def remove_item_from_order(order_id: str, item_id: int, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    count = db.execute(text("SELECT COUNT(*) FROM order_items WHERE order_id = :oid"), {"oid": order_id}).scalar()
    if count <= 1:
        raise HTTPException(status_code=400, detail="Cannot remove the last item from an order")

    db.execute(text("""
        DELETE dt FROM device_transaction dt
        INNER JOIN order_items oi ON oi.item_id = :iid
        INNER JOIN products p ON p.product_id = oi.product_id AND p.sku_id = dt.sku_id
        WHERE dt.order_id = :oid AND dt.in_out = 2
    """), {"iid": item_id, "oid": order_id})

    db.execute(text("DELETE FROM order_details WHERE item_id = :iid AND order_id = :oid"), {"iid": item_id, "oid": order_id})
    db.execute(text("DELETE FROM order_items WHERE item_id = :iid AND order_id = :oid"), {"iid": item_id, "oid": order_id})

    totals = db.execute(text("SELECT SUM(total_price) AS total, SUM(quantity) AS items FROM order_items WHERE order_id = :oid"), {"oid": order_id}).first()
    order.total_amount = totals.total or 0
    order.total_items = totals.items or 0
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")

    return {"success": True, "message": "Item removed", "order_total": float(order.total_amount), "order_total_items": order.total_items}


# ================================
# CREATE ADDRESS FOR CUSTOMER
# ================================
@router.post("/addresses/create")
def create_customer_address(payload: AddressCreate, db: Session = Depends(get_db)):
    if not payload.customer_id and not payload.offline_customer_id:
        raise HTTPException(status_code=400, detail="Either customer_id or offline_customer_id is required")
    state = db.execute(text("SELECT state_id FROM state WHERE state_id = :sid"), {"sid": payload.state_id}).first()
    if not state:
        raise HTTPException(status_code=404, detail="Invalid state_id")
    now = datetime.now()
    result = db.execute(text("""
        INSERT INTO address
            (customer_id, offline_customer_id, name, mobile, pincode, locality,
             address_line, city, state_id, landmark, alternate_phone, address_type,
             email, gst, created_at, updated_at, is_available)
        VALUES
            (:customer_id, :offline_customer_id, :name, :mobile, :pincode, :locality,
             :address_line, :city, :state_id, :landmark, :alternate_phone, :address_type,
             :email, :gst, :created_at, :updated_at, 1)
    """), {
        "customer_id": payload.customer_id, "offline_customer_id": payload.offline_customer_id,
        "name": payload.name, "mobile": payload.mobile, "pincode": payload.pincode,
        "locality": payload.locality, "address_line": payload.address_line, "city": payload.city,
        "state_id": payload.state_id, "landmark": payload.landmark,
        "alternate_phone": payload.alternate_phone, "address_type": payload.address_type,
        "email": payload.email, "gst": payload.gst, "created_at": now, "updated_at": now,
    })
    db.commit()
    new_address_id = result.lastrowid
    address = db.execute(text("""
        SELECT a.*, s.name AS state_name FROM address a
        LEFT JOIN state s ON s.state_id = a.state_id WHERE a.address_id = :aid
    """), {"aid": new_address_id}).first()
    return dict(address._mapping)


# ================================
# UPDATE AN EXISTING ADDRESS
# ================================
@router.put("/addresses/{address_id}")
def update_customer_address(
    address_id: int,
    payload: AddressCreate,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Correct an address in place — a typo in the pincode, a missing landmark.

    The alternative staff had was retyping the whole address as a new one, which
    left a near-duplicate in the customer's list for every small correction.

    The row is SHARED: any other order already pointing at this address_id reads
    the corrected version too. That is the point of a correction (a wrong pincode
    was wrong on those orders as well) but it is also why the owner is checked
    first — a stale dropdown must never be able to rewrite a different customer's
    address.
    """
    existing = db.execute(
        text(
            "SELECT customer_id, offline_customer_id FROM address "
            "WHERE address_id = :aid"
        ),
        {"aid": address_id},
    ).first()
    if not existing:
        raise HTTPException(status_code=404, detail="Address not found")

    owner_matches = (
        payload.customer_id is not None
        and existing.customer_id == payload.customer_id
    ) or (
        payload.offline_customer_id is not None
        and existing.offline_customer_id == payload.offline_customer_id
    )
    if not owner_matches:
        raise HTTPException(
            status_code=403, detail="That address belongs to a different customer"
        )

    state = db.execute(
        text("SELECT state_id FROM state WHERE state_id = :sid"),
        {"sid": payload.state_id},
    ).first()
    if not state:
        raise HTTPException(status_code=404, detail="Invalid state_id")

    try:
        db.execute(text("""
            UPDATE address SET
                name = :name, mobile = :mobile, pincode = :pincode,
                locality = :locality, address_line = :address_line, city = :city,
                state_id = :state_id, landmark = :landmark,
                alternate_phone = :alternate_phone, address_type = :address_type,
                email = :email, gst = :gst, updated_at = :updated_at
            WHERE address_id = :aid
        """), {
            "name": payload.name, "mobile": payload.mobile,
            "pincode": payload.pincode, "locality": payload.locality,
            "address_line": payload.address_line, "city": payload.city,
            "state_id": payload.state_id, "landmark": payload.landmark,
            "alternate_phone": payload.alternate_phone,
            "address_type": payload.address_type, "email": payload.email,
            "gst": payload.gst, "updated_at": datetime.now(), "aid": address_id,
        })
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update address")

    address = db.execute(text("""
        SELECT a.*, s.name AS state_name FROM address a
        LEFT JOIN state s ON s.state_id = a.state_id WHERE a.address_id = :aid
    """), {"aid": address_id}).first()
    return dict(address._mapping)


# ================================
# UPDATE UTR NUMBER
# ================================
@router.put("/{order_id}/update-utr")
async def update_utr_number(order_id: str, payload: UTRUpdate, db: Session = Depends(get_db)):
    """Store the UTR only. Marking the order paid is the accountant's call — the
    optional accounts notification is what starts that (see payment_receipt_service)."""
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    utr = payload.utr_number.strip()
    order.utr_number = utr if utr else None
    order.updated_at = datetime.now()
    db.commit()
    db.refresh(order)
    notify_order_change(order_id, "updated")
    result = {
        "success": True,
        "order_id": order_id,
        "utr_number": order.utr_number,
        "payment_status": order.payment_status,
        "payment_type": order.payment_type,
        "order_status": order.order_status,
        "accounts_notified": False,
    }
    awaiting = False
    if utr and payload.notify_accounts:
        # Offline orders start 'paid' with no money recorded; they still need
        # verifying, so ask amount_paid rather than payment_status.
        from services.mac_payment_service import awaiting_money
        from services.payment_receipt_service import ensure_receipt_columns
        ensure_receipt_columns(db)
        money = db.execute(
            text("SELECT payment_status, channel, amount_paid FROM orders WHERE order_id = :o"),
            {"o": order_id},
        ).first()
        awaiting = bool(money) and awaiting_money(*money)
    if awaiting:
        from services.payment_receipt_service import post_payment_check
        check = await post_payment_check(db, order_id, utr, float(order.total_amount or 0))
        result["accounts_notified"] = check["notified"]
        result["accounts_error"] = check.get("error")
        # Mac Payment Approvals: a structured request beside the WhatsApp line.
        # Switch OFF → no-op. Any failure here leaves the manual flow intact.
        try:
            from services.mac_payment_service import create_request
            result["mac_request_id"] = create_request(db, order_id, utr, order.total_amount)
        except Exception:
            db.rollback()
            logger.exception("Mac payment request not created for %s", order_id)
            result["mac_request_id"] = None
    return result


# ================================
# Order Status Endpoints
# ================================
# mark-paid / mark-paid-utr were removed on purpose: an order becomes paid only
# when the accounts number confirms the payment on WhatsApp
# (services/payment_receipt_service.py). Staff record the UTR via update-utr.

@router.put("/{order_id:path}/mark-fulfilled")
def mark_as_fulfilled(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    order.delivery_status = "READY"
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Marked as fulfilled"}


@router.put("/{order_id:path}/mark-delhivery")
def mark_as_delhivery(order_id: str, awb: Optional[str] = None, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    order.delivery_status = "SHIPPED"
    order.awb_number = awb or "To be assigned"
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Marked as shipped", "awb": order.awb_number}


@router.put("/{order_id:path}/mark-invoiced")
def mark_as_invoiced(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    order.order_status = "COMPLETED"
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Marked as invoiced"}


@router.get("/{order_id}/serial_numbers")
def get_serial_numbers(order_id: str, db: Session = Depends(get_db)):
    rows = db.execute(text("""
        SELECT oi.item_id, oi.product_id, p.name AS product_name, oi.quantity, dt.device_srno
        FROM order_items oi
        LEFT JOIN products p ON p.product_id = oi.product_id
        LEFT JOIN device_transaction dt
            ON dt.order_id = oi.order_id AND dt.sku_id = p.sku_id AND dt.in_out = 2
        WHERE oi.order_id = :oid ORDER BY oi.item_id, dt.auto_id
    """), {"oid": order_id}).fetchall()
    items = {}
    for r in rows:
        if r.item_id not in items:
            items[r.item_id] = {"item_id": r.item_id, "product_id": r.product_id,
                                 "product_name": r.product_name, "quantity": r.quantity, "serials": []}
        if r.device_srno:
            items[r.item_id]["serials"].append(r.device_srno)
    return list(items.values())


@router.post("/{order_id}/serial_numbers/save")
def save_serial_numbers(order_id: str, data: dict, db: Session = Depends(get_db)):
    entries = data.get("entries", [])
    if not entries:
        raise HTTPException(status_code=400, detail="No serial data provided")

    order_items = db.execute(text("""
        SELECT oi.item_id, oi.product_id, oi.unit_price, p.name AS model_name, p.sku_id
        FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
        WHERE oi.order_id = :oid
    """), {"oid": order_id}).fetchall()

    item_map = {row.item_id: {"unit_price": row.unit_price, "model_name": row.model_name, "sku_id": row.sku_id} for row in order_items}

    for entry in entries:
        item_id = entry.get("item_id")
        serials = entry.get("serials", [])
        if not item_id or item_id not in item_map:
            continue
        item = item_map[item_id]
        sku = item["sku_id"]
        db.execute(text("DELETE FROM device_transaction WHERE order_id = :oid AND sku_id = :sku AND in_out = 2"), {"oid": order_id, "sku": sku})
        for sr in serials:
            sr = sr.strip()
            if not sr:
                continue
            result = db.execute(text("SELECT model_name FROM device_transaction WHERE device_srno = :sr AND in_out = 1 ORDER BY auto_id DESC LIMIT 1"), {"sr": sr}).fetchone()
            correct_model_name = result.model_name if result else item["model_name"]
            db.execute(text("""
                INSERT INTO device_transaction (device_srno, model_name, sku_id, order_id, in_out, create_date, price, remarks)
                VALUES (:sr, :model, :sku, :oid, 2, CURDATE(), :price, NULL)
            """), {"sr": sr, "model": correct_model_name, "sku": sku, "oid": order_id, "price": item["unit_price"]})

    # Bump updated_at so delta-sync picks up the serial change
    db.execute(text("UPDATE orders SET updated_at = :now WHERE order_id = :oid"),
               {"now": datetime.now(), "oid": order_id})

    db.commit()
    notify_order_change(order_id, "updated")
    order_skus = [row.sku_id for row in order_items]
    serial_counts = db.execute(text("SELECT sku_id, COUNT(*) AS count FROM device_transaction WHERE order_id = :oid AND in_out = 2 GROUP BY sku_id"), {"oid": order_id}).fetchall()
    serial_map = {row.sku_id: row.count for row in serial_counts}
    if all(sku in serial_map and serial_map[sku] > 0 for sku in order_skus):
        serial_status = "complete"
    elif any(sku in serial_map and serial_map[sku] > 0 for sku in order_skus):
        serial_status = "partial"
    else:
        serial_status = "none"
    return {"message": "Serial numbers updated successfully", "serial_status": serial_status}


@router.put("/{order_id}/toggle-payment")
def toggle_payment(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_status == "paid":
        order.payment_status = "pending"
        order.order_status = "PEND"
    else:
        order.payment_status = "paid"
        order.payment_type = "prepaid"
        order.order_status = "APPR"
    order.updated_at = datetime.now()
    db.commit()
    db.refresh(order)
    notify_order_change(order_id, "updated")
    return {
        "message": f"Payment toggled for {order_id}",
        "payment_status": order.payment_status,
        "payment_type": order.payment_type,
        "order_status": order.order_status,
    }


@router.put("/{order_id}/delivery-status")
def update_delivery_status(order_id: str, status: str, db: Session = Depends(get_db)):
    allowed = ["NOT_SHIPPED", "SHIPPED", "COMPLETED"]
    if status not in allowed:
        raise HTTPException(400, detail="Invalid delivery status")
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    order.delivery_status = status
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Delivery status updated", "delivery_status": status}


@router.post("/{order_id}/create-invoice")
def create_local_invoice(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")
    invoice_number = "INV-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    order.invoice_number = invoice_number
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Invoice created", "invoice_number": invoice_number}


@router.get("/{order_id}/invoice/download")
def download_invoice_redirect(order_id: str):
    return RedirectResponse(url=f"/zoho/orders/{order_id}/invoice/download")


@router.put("/{order_id}/update-delivery")
def update_delivery(order_id: str, payload: DeliveryUpdate, db: Session = Depends(get_db)):
    allowed = ["NOT_SHIPPED", "SHIPPED", "COMPLETED", "READY"]
    if payload.status not in allowed:
        raise HTTPException(400, detail="Invalid delivery status")
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, detail="Order not found")
    order.delivery_status = payload.status
    order.updated_at = datetime.now()
    db.commit()
    notify_order_change(order_id, "updated")
    return {"message": "Delivery updated", "delivery_status": payload.status}


@router.put("/{order_id}/remarks")
def update_order_remarks(order_id: str, data: dict, db: Session = Depends(get_db)):
    remarks = data.get("remarks")
    if remarks is None:
        raise HTTPException(400, "Missing remarks value")
    db.execute(text("UPDATE orders SET remarks = :remarks, updated_at = :now WHERE order_id = :oid"),
               {"remarks": remarks, "oid": order_id, "now": datetime.now()})
    db.commit()
    notify_order_change(order_id, "updated")
    return {"success": True, "order_id": order_id, "remarks": remarks}


@router.get("/search/suggestions")
def search_suggestions(q: str, db: Session = Depends(get_db)):
    if not q or len(q.strip()) < 2:
        return []
    q = f"%{q.lower()}%"
    rows = db.execute(text("""
        SELECT DISTINCT result FROM (
            SELECT order_id AS result FROM orders WHERE LOWER(order_id) LIKE :q
            UNION SELECT CAST(awb_number AS CHAR) FROM orders WHERE LOWER(awb_number) LIKE :q
            UNION SELECT CAST(utr_number AS CHAR) FROM orders WHERE LOWER(utr_number) LIKE :q
            UNION SELECT name FROM customer WHERE LOWER(name) LIKE :q
            UNION SELECT mobile FROM customer WHERE LOWER(mobile) LIKE :q
            UNION SELECT name FROM offline_customer WHERE LOWER(name) LIKE :q
            UNION SELECT mobile FROM offline_customer WHERE LOWER(mobile) LIKE :q
            UNION SELECT address_line FROM address WHERE LOWER(address_line) LIKE :q
            UNION SELECT city FROM address WHERE LOWER(city) LIKE :q
            UNION SELECT pincode FROM address WHERE LOWER(pincode) LIKE :q
            UNION SELECT name FROM products WHERE LOWER(name) LIKE :q
        ) AS all_results LIMIT 10;
    """), {"q": q}).fetchall()
    return [r[0] for r in rows]


@router.delete("/{order_id}")
def delete_order(order_id: str, db: Session = Depends(get_db)):
    try:
        order = db.query(Order).filter(Order.order_id == order_id).first()
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        db.execute(text("DELETE FROM order_items WHERE order_id = :oid"), {"oid": order_id})
        db.execute(text("DELETE FROM device_transaction WHERE order_id = :oid"), {"oid": order_id})
        db.delete(order)
        db.commit()
        notify_order_change(order_id, "deleted")
        return {"success": True, "message": "Order deleted successfully"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to delete order")


@router.get("/{order_id:path}/details")
def get_order_details(order_id: str, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(404, "Order not found")

    customer = None
    row = None
    if order.customer_id:
        row = db.execute(text("SELECT name, mobile, email, gst_number FROM customer WHERE customer_id=:cid"), {"cid": order.customer_id}).first()
    elif order.offline_customer_id:
        row = db.execute(text("SELECT name, mobile, email, gst_number FROM offline_customer WHERE customer_id=:cid"), {"cid": order.offline_customer_id}).first()
    if row:
        customer = dict(row._mapping)

    # Affiliate attribution — same lead_source/affiliate_name tagging that
    # services/affiliate_lead_poller.py writes onto chat_sessions, matched by
    # the customer's normalized phone number.
    affiliate_name = None
    if customer and customer.get("mobile"):
        phone = normalize_phone(customer["mobile"])
        if phone:
            cs_row = db.execute(
                text("SELECT affiliate_name FROM chat_sessions WHERE phone_number = :ph LIMIT 1"),
                {"ph": phone},
            ).first()
            if cs_row:
                affiliate_name = cs_row.affiliate_name

    address = db.execute(text("""
        SELECT a.address_id, a.name, a.mobile, a.pincode, a.address_line,
               a.city, a.state_id, s.name AS state_name, a.landmark
        FROM address a LEFT JOIN state s ON s.state_id = a.state_id
        WHERE a.address_id = :aid
    """), {"aid": order.address_id}).first()

    items = db.execute(text("""
        SELECT oi.item_id, oi.product_id, p.name AS product_name,
               oi.quantity, oi.unit_price, oi.total_price
        FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
        WHERE oi.order_id = :oid
    """), {"oid": order_id}).fetchall()
    items = [dict(row._mapping) for row in items]

    serial_rows = db.execute(text("""
        SELECT oi.item_id, COUNT(dt.device_srno) AS assigned
        FROM order_items oi
        LEFT JOIN products p ON p.product_id = oi.product_id
        LEFT JOIN device_transaction dt
            ON dt.order_id = oi.order_id AND dt.sku_id = p.sku_id AND dt.in_out = 2
        WHERE oi.order_id = :oid GROUP BY oi.item_id
    """), {"oid": order_id}).fetchall()

    serial_map = {r.item_id: r.assigned for r in serial_rows}
    total_required = sum(it["quantity"] for it in items)
    total_assigned = sum(serial_map.get(it["item_id"], 0) for it in items)

    if total_assigned == 0:
        serial_status = "none"
    elif total_assigned < total_required:
        serial_status = "partial"
    else:
        serial_status = "complete"

    raw_serials = db.execute(text("""
        SELECT oi.item_id, p.name AS product_name, dt.device_srno
        FROM order_items oi
        LEFT JOIN products p ON p.product_id = oi.product_id
        LEFT JOIN device_transaction dt
            ON dt.order_id = oi.order_id AND dt.sku_id = p.sku_id AND dt.in_out = 2
        WHERE oi.order_id = :oid
        ORDER BY oi.item_id, dt.auto_id
    """), {"oid": order_id}).fetchall()

    serial_items_map: dict = {}
    for r in raw_serials:
        if r.item_id not in serial_items_map:
            serial_items_map[r.item_id] = {
                "item_id": r.item_id,
                "product_name": r.product_name,
                "serials": [],
            }
        if r.device_srno:
            serial_items_map[r.item_id]["serials"].append(r.device_srno)

    serial_items = [v for v in serial_items_map.values() if v["serials"]]

    return {
        "address": dict(address._mapping) if address else None,
        "items": items,
        "remarks": order.remarks,
        "total_amount": float(order.total_amount or 0),
        "total_items": order.total_items or 0,
        "serial_status": serial_status,
        "serial_items": serial_items,
        "utr_number": order.utr_number,
        "payment_status": order.payment_status,
        "payment_type": order.payment_type,
        "customer": customer,
        "invoice_number": order.invoice_number,
        "fulfillment_status": order.fulfillment_status,
        "order_status": order.order_status,
        "send_whatsapp": bool(order_allows_whatsapp(db, order.order_id)),
        "affiliate_name": affiliate_name,
        "awb_number": order.awb_number,
        "courier_partner": order.courier_partner,
        # Row fields, so a page without the orders list (Payment Recon) can open
        # the lightbox from this payload alone.
        "order_id": order.order_id,
        "channel": order.channel,
        "created_at": str(order.created_at) if order.created_at else None,
        "customer_id": order.customer_id,
        "offline_customer_id": order.offline_customer_id,
        "address_id": order.address_id,
    }


# ================================
# UPDATE ENDPOINTS
# ================================

@router.put("/{order_id}/update-email")
def update_customer_email(order_id: str, payload: EmailUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    email = payload.email.strip()
    if not email:
        raise HTTPException(status_code=400, detail="Email cannot be empty")
    try:
        if order.customer_id:
            db.execute(text("UPDATE customer SET email = :email WHERE customer_id = :cid"), {"email": email, "cid": order.customer_id})
        elif order.offline_customer_id:
            db.execute(text("UPDATE offline_customer SET email = :email WHERE customer_id = :cid"), {"email": email, "cid": order.offline_customer_id})
        else:
            raise HTTPException(status_code=400, detail="No customer associated with order")
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "email": email}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update email")


@router.put("/{order_id}/update-gst")
def update_customer_gst(order_id: str, payload: GstUpdate, db: Session = Depends(get_db)):
    """
    Set the buyer's GSTIN and legal name before the invoice is raised.

    Orders arrive from channels that never asked for GST (Wix, the AI chat on a
    retail flow), and the operator only learns the buyer wants a GST invoice
    afterwards. Zoho reads the customer row's name as the invoice's contact_name,
    so a GST buyer's row has to carry the legal entity name — set both here in
    one go rather than sending staff into Zoho to fix a raised invoice.
    """
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    gst = payload.gst_number.strip().upper()
    business_name = payload.business_name.strip()

    # A malformed GSTIN on a filed invoice is a real tax problem, and this value
    # is typed by hand — so reject it here rather than letting Zoho take it.
    # Empty is allowed: that is how a GSTIN entered by mistake gets cleared.
    if gst and not re.fullmatch(r"[0-9A-Z]{15}", gst):
        raise HTTPException(400, "GSTIN must be exactly 15 letters/digits")
    if gst and not business_name:
        raise HTTPException(400, "Business legal name is required with a GSTIN")

    table = "customer" if order.customer_id else "offline_customer"
    cid = order.customer_id or order.offline_customer_id
    if not cid:
        raise HTTPException(status_code=400, detail="No customer associated with order")

    try:
        db.execute(
            text(f"UPDATE {table} SET gst_number = :gst WHERE customer_id = :cid"),
            {"gst": gst or None, "cid": cid},
        )
        # Only ever set a name we were given — clearing the GSTIN must not wipe
        # the customer's name along with it.
        if business_name:
            db.execute(
                text(f"UPDATE {table} SET name = :name WHERE customer_id = :cid"),
                {"name": business_name, "cid": cid},
            )
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "gst_number": gst, "business_name": business_name}
    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update GST details")


@router.put("/{order_id}/update-mobile")
def update_customer_mobile(order_id: str, payload: MobileUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    mobile = payload.mobile.strip()
    if not mobile:
        raise HTTPException(status_code=400, detail="Mobile cannot be empty")
    try:
        if order.customer_id:
            db.execute(text("UPDATE customer SET mobile = :mobile WHERE customer_id = :cid"), {"mobile": mobile, "cid": order.customer_id})
        elif order.offline_customer_id:
            db.execute(text("UPDATE offline_customer SET mobile = :mobile WHERE customer_id = :cid"), {"mobile": mobile, "cid": order.offline_customer_id})
        else:
            raise HTTPException(status_code=400, detail="No customer associated with order")
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "mobile": mobile}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update mobile")


@router.put("/{order_id}/update-item-price")
def update_item_price(order_id: str, payload: ItemPriceUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if payload.unit_price < 0:
        raise HTTPException(status_code=400, detail="Unit price cannot be negative")
    try:
        item = db.execute(text("SELECT quantity FROM order_items WHERE item_id = :iid AND order_id = :oid"), {"iid": payload.item_id, "oid": order_id}).first()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found in order")
        new_total_price = round(payload.unit_price * item.quantity, 2)
        db.execute(text("UPDATE order_items SET unit_price = :up, total_price = :tp WHERE item_id = :iid AND order_id = :oid"),
                   {"up": payload.unit_price, "tp": new_total_price, "iid": payload.item_id, "oid": order_id})
        totals = db.execute(text("SELECT SUM(total_price) as s FROM order_items WHERE order_id = :oid"), {"oid": order_id}).first()
        new_order_total = totals.s if totals.s else 0
        db.execute(text("UPDATE orders SET total_amount = :t, updated_at = :now WHERE order_id = :oid"),
                   {"t": new_order_total, "oid": order_id, "now": datetime.now()})
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "item_id": payload.item_id, "unit_price": payload.unit_price, "total_price": new_total_price, "order_total": new_order_total}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update item price")


@router.put("/{order_id}/update-item-quantity")
def update_item_quantity(order_id: str, payload: ItemQuantityUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if payload.quantity < 1:
        raise HTTPException(status_code=400, detail="Quantity must be at least 1")

    try:
        item = db.execute(text("""
            SELECT oi.item_id, oi.quantity, oi.unit_price, p.sku_id
            FROM order_items oi
            LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.item_id = :iid AND oi.order_id = :oid
        """), {"iid": payload.item_id, "oid": order_id}).first()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found in order")

        assigned_serials = []
        if item.sku_id:
            rows = db.execute(text("""
                SELECT device_srno
                FROM device_transaction
                WHERE order_id = :oid AND sku_id = :sku AND in_out = 2
                ORDER BY auto_id
            """), {"oid": order_id, "sku": item.sku_id}).fetchall()
            assigned_serials = [r.device_srno for r in rows if r.device_srno]

        old_quantity = int(item.quantity or 0)
        decrease_by = max(0, old_quantity - payload.quantity)
        required_remove_count = max(
            min(decrease_by, len(assigned_serials)),
            max(0, len(assigned_serials) - payload.quantity),
        )
        remove_serials = [
            str(serial).strip()
            for serial in (payload.remove_serials or [])
            if str(serial).strip()
        ]
        removed_serials = []

        if required_remove_count > 0:
            assigned_set = set(assigned_serials)
            selected_unique = []
            for serial in remove_serials:
                if serial in assigned_set and serial not in selected_unique:
                    selected_unique.append(serial)

            if len(selected_unique) != required_remove_count:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "Select serial numbers to remove before reducing quantity",
                        "required_remove_count": required_remove_count,
                        "serials": assigned_serials,
                    },
                )

            removed_serials = selected_unique
            for serial in selected_unique:
                db.execute(text("""
                    DELETE FROM device_transaction
                    WHERE order_id = :oid
                      AND sku_id = :sku
                      AND in_out = 2
                      AND device_srno = :serial
                    LIMIT 1
                """), {"oid": order_id, "sku": item.sku_id, "serial": serial})

        new_total_price = round(float(item.unit_price or 0) * payload.quantity, 2)
        db.execute(text("""
            UPDATE order_items
            SET quantity = :qty, total_price = :total
            WHERE item_id = :iid AND order_id = :oid
        """), {
            "qty": payload.quantity,
            "total": new_total_price,
            "iid": payload.item_id,
            "oid": order_id,
        })

        totals = db.execute(text("""
            SELECT SUM(total_price) AS total, SUM(quantity) AS items
            FROM order_items
            WHERE order_id = :oid
        """), {"oid": order_id}).first()
        new_order_total = float(totals.total or 0)
        new_order_items = int(totals.items or 0)

        db.execute(text("""
            UPDATE orders
            SET total_amount = :total, total_items = :items, updated_at = :now
            WHERE order_id = :oid
        """), {
            "total": new_order_total,
            "items": new_order_items,
            "now": datetime.now(),
            "oid": order_id,
        })

        db.commit()
        notify_order_change(order_id, "updated")
        return {
            "success": True,
            "item_id": payload.item_id,
            "quantity": payload.quantity,
            "total_price": new_total_price,
            "order_total": new_order_total,
            "order_total_items": new_order_items,
            "removed_serials": removed_serials,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update item quantity")


@router.put("/{order_id}/update-address")
def update_order_address(order_id: str, payload: AddressUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    address = db.execute(text("SELECT address_id FROM address WHERE address_id = :aid"), {"aid": payload.address_id}).first()
    if not address:
        raise HTTPException(status_code=404, detail="Address not found")
    try:
        order.address_id = payload.address_id
        order.updated_at = datetime.now()
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "address_id": payload.address_id}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update address")


@router.put("/{order_id}/update-item-product")
def update_item_product(order_id: str, payload: ProductUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    try:
        product = db.execute(text("SELECT product_id, name FROM products WHERE product_id = :pid"), {"pid": payload.product_id}).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")

        old_item = db.execute(text("""
            SELECT oi.item_id, p.sku_id FROM order_items oi
            LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.item_id = :iid AND oi.order_id = :oid
        """), {"iid": payload.item_id, "oid": order_id}).first()

        if old_item and old_item.sku_id:
            db.execute(text("""
                DELETE FROM device_transaction
                WHERE order_id = :oid AND sku_id = :sku AND in_out = 2
            """), {"oid": order_id, "sku": old_item.sku_id})

        db.execute(text("UPDATE order_items SET product_id = :pid WHERE item_id = :iid AND order_id = :oid"),
                   {"pid": payload.product_id, "iid": payload.item_id, "oid": order_id})
        db.execute(text("UPDATE order_details SET product_id = :pid WHERE item_id = :iid AND order_id = :oid"),
                   {"pid": payload.product_id, "iid": payload.item_id, "oid": order_id})
        order.updated_at = datetime.now()
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "item_id": payload.item_id, "product_id": payload.product_id, "product_name": product.name}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to update product")


def _set_order_whatsapp(db: Session, order_id: str, enabled: bool) -> bool:
    """Flip this order's WhatsApp notifications. Returns False (without raising) on
    an older DB that has no send_whatsapp column — rejecting the order must still
    succeed there; send_order_dispatch_update's own REJECTED check is the backstop."""
    if not ensure_order_preference_columns(db):
        return False
    try:
        db.execute(
            text("UPDATE orders SET send_whatsapp = :v WHERE order_id = :oid"),
            {"v": 1 if enabled else 0, "oid": order_id},
        )
        return True
    except Exception as exc:
        logger.warning("Could not set send_whatsapp=%s for %s: %s", enabled, order_id, exc)
        return False


@router.put("/{order_id}/reject")
def reject_order(order_id: str, db: Session = Depends(get_db)):
    """Reject an order AND stop its WhatsApp notifications.

    Rejecting means the order is not happening, so nothing further should go out
    about it — no dispatch/tracking message, no payment reminder, no order-created
    notification (the pollers all filter on send_whatsapp = 1). The customer's chat
    itself is untouched: the AI keeps answering them normally, and it already
    ignores rejected orders when building their context.

    OFFLINE orders also have their value zeroed. Those are the ones rejected
    because a staffer keyed something wrong, so the amount is not real money and
    was still landing in the dashboard's revenue. Other channels keep their value
    — a customer-cancelled online order really was that size. The zeroing lives
    here rather than in the lightbox because the orders table and the chat panel
    reject through this same endpoint; a frontend-only fix would leave both of
    them writing the old value. `order_items` is untouched, so `unreject` can
    recompute the real total from the lines."""
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    is_offline = str(order.channel or "").strip().lower() == "offline"
    try:
        order.order_status = "REJECTED"
        order.payment_status = "cancelled"  # a rejected order's payment is cancelled too
        order.invoice_number = "NA"
        if is_offline:
            order.total_amount = 0
        order.updated_at = datetime.now()
        whatsapp_muted = _set_order_whatsapp(db, order_id, False)
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "message": "Order rejected successfully", "order_status": "REJECTED",
                "invoice_number": "NA", "send_whatsapp": False, "whatsapp_muted": whatsapp_muted,
                "total_amount": float(order.total_amount or 0), "value_zeroed": is_offline}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to reject order")


@router.put("/{order_id}/unreject")
def unreject_order(order_id: str, db: Session = Depends(get_db)):
    """Restore a rejected order and re-enable its WhatsApp notifications.

    An offline order was zeroed when it was rejected, so restoring it has to put
    a value back. The line items are never touched by reject, so their sum is the
    only record of what the order was worth.

    ponytail: the line-item sum is not always the exact pre-reject total —
    delivery charge, discount and hand-edited totals live on the order row, not
    the lines, and on live data 992 of 5097 offline orders differ from their line
    sum by more than ₹1. Restoring one of those gives the line total, not the
    original. Give `orders` a `total_amount_before_reject` column and stash the
    value in reject() if that matters; this deliberately does not add a column.
    """
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.order_status != "REJECTED":
        raise HTTPException(status_code=400, detail="Order is not rejected")
    try:
        if order.payment_status == "cancelled":
            order.payment_status = "pending"  # reject cancelled it; restore as owed
        order.order_status = "APPR" if order.payment_status == "paid" else "PEND"
        # Only rebuild a total that was actually zeroed — an order left at its
        # real value (any non-offline channel) must not be recomputed, or a
        # legitimate delivery charge silently disappears on every restore.
        if not (order.total_amount or 0):
            line_total = db.execute(
                text("SELECT SUM(total_price) FROM order_items WHERE order_id = :oid"),
                {"oid": order_id},
            ).scalar()
            if line_total:
                order.total_amount = line_total
        order.updated_at = datetime.now()
        _set_order_whatsapp(db, order_id, True)
        db.commit()
        notify_order_change(order_id, "updated")
        return {"success": True, "message": "Order restored", "order_status": order.order_status,
                "send_whatsapp": True, "total_amount": float(order.total_amount or 0)}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to unreject order")


# ================================
# CLONE ORDER — same customer, address, lines and prices, dated now
# ================================
@router.post("/{order_id}/clone")
def clone_order(order_id: str, user=Depends(require_user), db: Session = Depends(get_db)):
    """A repeat order for the same buyer. Only what defines the order is copied:
    customer, address, channel, payment type and every line at its price.
    Payment, shipment, serials, invoice and remarks start fresh. The WhatsApp
    setting follows the source order, so its notifications behave the same."""
    src = db.query(Order).filter(Order.order_id == order_id).first()
    if not src:
        raise HTTPException(status_code=404, detail="Order not found")
    items = db.execute(
        text("SELECT product_id, quantity, unit_price, total_price FROM order_items WHERE order_id = :oid"),
        {"oid": order_id},
    ).fetchall()
    if not items:
        raise HTTPException(status_code=400, detail="Order has no items to clone")
    cust_id = src.offline_customer_id or src.customer_id
    if not cust_id:
        raise HTTPException(status_code=400, detail="Order has no customer")

    # A rejected offline order had its total zeroed; the lines still hold it.
    total = float(src.total_amount or 0) or float(sum(float(i.total_price or 0) for i in items))
    now = datetime.now()
    order = None
    for attempt in range(ORDER_KEY_RETRIES):
        new_id, order_index = next_order_keys(db, f"{cust_id:05d}")
        candidate = Order(
            order_id=new_id, customer_id=src.customer_id,
            offline_customer_id=src.offline_customer_id, address_id=src.address_id,
            total_items=src.total_items, subtotal=src.subtotal, gst=src.gst,
            delivery_charge=src.delivery_charge, total_amount=total,
            channel=src.channel, payment_status=initial_payment_status(src.channel, src.payment_type),
            payment_type=src.payment_type,
            delivery_status="NOT_SHIPPED", created_at=now, updated_at=now,
            order_index=order_index, remarks=f"Cloned from {order_id}",
        )
        db.add(candidate)
        try:
            db.commit()
            order = candidate
            break
        except IntegrityError:
            db.rollback()
    if order is None:
        raise HTTPException(status_code=409, detail="Could not allocate a unique order id — please retry")

    for it in items:
        item_id = db.execute(text("""
            INSERT INTO order_items (order_id, product_id, quantity, unit_price, total_price)
            VALUES (:oid, :pid, :qty, :unit, :line_total)
        """), {"oid": new_id, "pid": it.product_id, "qty": it.quantity,
               "unit": it.unit_price, "line_total": it.total_price}).lastrowid
        db.execute(text("""
            INSERT INTO order_details (item_id, order_id, product_id, sr_no)
            VALUES (:item_id, :order_id, :product_id, NULL)
        """), {"item_id": item_id, "order_id": new_id, "product_id": it.product_id})
    if ensure_order_preference_columns(db):
        db.execute(text("UPDATE orders SET send_whatsapp = :w WHERE order_id = :oid"),
                   {"w": 1 if order_allows_whatsapp(db, order_id) else 0, "oid": new_id})
    db.commit()
    notify_order_change(new_id, "created")
    return {"success": True, "order_id": new_id}


# ================================
# UPDATE AWB NUMBER MANUALLY
# ================================
@router.put("/{order_id}/update-awb")
async def update_awb_number(order_id: str, payload: AWBUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    awb = payload.awb_number.strip()
    order.awb_number = awb if awb else None
    if awb and order.delivery_status == "NOT_SHIPPED":
        order.delivery_status = "SHIPPED"
    order.updated_at = datetime.now()
    db.commit()
    db.refresh(order)
    # A new AWB on an RTO'd order is its re-dispatch: clear the bulk RTO tag now,
    # not at the next poll. The AWB itself is already saved either way.
    try:
        from services.shipment_tracker import sync_redispatch
        sync_redispatch(db)
    except Exception as exc:
        db.rollback()
        logger.warning("update-awb: RTO sync failed for %s: %s", order_id, exc)
    notify_order_change(order_id, "updated")

    # ── WhatsApp notification (non-blocking) ──────────────────────────────
    if awb:
        try:
            phone = None
            if order.customer_id:
                cust = db.execute(text("SELECT mobile FROM customer WHERE customer_id = :cid"), {"cid": order.customer_id}).first()
            elif order.offline_customer_id:
                cust = db.execute(text("SELECT mobile FROM offline_customer WHERE customer_id = :cid"), {"cid": order.offline_customer_id}).first()
            else:
                cust = None
            if cust:
                phone = normalize_phone(cust.mobile)
            if phone:
                asyncio.create_task(notify_order_shipped(db, phone, order_id, awb))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("WA notify_order_shipped failed: %s", exc)
    # ── END WhatsApp hook ─────────────────────────────────────────────────

    return {
        "success": True,
        "order_id": order_id,
        "awb_number": order.awb_number,
        "delivery_status": order.delivery_status,
    }


# ================================
# UPDATE INVOICE NUMBER MANUALLY
# ================================
@router.put("/{order_id}/update-invoice-number")
def update_invoice_number(order_id: str, payload: InvoiceNumberUpdate, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    inv = payload.invoice_number.strip()
    order.invoice_number = inv if inv else None
    order.updated_at = datetime.now()
    db.commit()
    db.refresh(order)
    notify_order_change(order_id, "updated")
    return {
        "success": True,
        "order_id": order_id,
        "invoice_number": order.invoice_number,
    }


# ================================
# TOGGLE WHATSAPP NOTIFICATIONS FOR AN ORDER
# ================================
@router.put("/{order_id}/update-whatsapp")
def update_whatsapp_pref(order_id: str, payload: WhatsAppUpdate, db: Session = Depends(get_db)):
    """Turn the order's WhatsApp notifications ON/OFF after placement. The channel
    (Create-Order form / WIX-AI / mTm-Store) sets the initial value; this lets an
    admin override it at any time. Broadcasts via WS so the table updates live."""
    if not ensure_order_preference_columns(db):
        raise HTTPException(status_code=503, detail="send_whatsapp column unavailable")
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    db.execute(
        text("UPDATE orders SET send_whatsapp = :v WHERE order_id = :oid"),
        {"v": 1 if payload.send_whatsapp else 0, "oid": order_id},
    )
    db.commit()
    notify_order_change(order_id, "updated")
    return {"success": True, "order_id": order_id, "send_whatsapp": payload.send_whatsapp}
