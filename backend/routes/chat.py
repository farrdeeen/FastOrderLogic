"""
routers/chat.py
───────────────
REST endpoints consumed by the React frontend dashboard.

POST /chat/send                          — agent sends a manual message
POST /chat/send-order-confirmation       — trigger order_confirmation template
GET  /chat/marketing/shop-now/preview    — resolve a shop_now send before committing
POST /chat/marketing/shop-now/send       — staff-initiated shop_now marketing template
GET  /chat/conversations                 — list all sessions (sidebar)
GET  /chat/messages/{session_id}         — messages in a session (chat window)
POST /chat/sessions/{session_id}/resolve — mark session resolved
GET  /chat/conversations/count           — total session count
"""

import logging
import os
import re
import asyncio
from datetime import datetime, timedelta
from typing import Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks, UploadFile, File, Form, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text

from database import SessionLocal
from auth.clerk_auth import get_current_user as require_user
from services.chat_media_service import media_download_url, media_public_url, save_media_bytes
from services.chat_service import (
    ensure_chat_session_columns,
    get_or_create_session,
    normalize_local_phone,
    save_message,
)
from services.whatsapp_service import (
    send_document_message,
    send_image_message,
    send_order_confirmation,
    send_text_message,
    send_video_message,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["Chat"])


class ChatChangeHub:
    def __init__(self):
        self.clients: Set[WebSocket] = set()
        self.loop = None

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        self.clients.add(websocket)
        await websocket.send_json({"type": "chat_connected"})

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


chat_change_hub = ChatChangeHub()


def notify_chat_change(
    session_id: Optional[int] = None,
    action: str = "message",
    message_id: Optional[int] = None,
    sender: Optional[str] = None,
    message: Optional[str] = None,
    private: bool = False,
):
    """Fan out chat changes so the dashboard refreshes without manual reload.
    private=True marks the MD's customer-app thread: staff screens skip it."""
    if not chat_change_hub.clients:
        return

    payload = {
        "type": "chat_changed",
        "action": action,
        "session_id": session_id,
        "message_id": message_id,
        "sender": sender,
        "message": (message or "")[:240] if message else None,
        "private": private,
        "updated_at": datetime.utcnow().isoformat(),
    }
    loop = chat_change_hub.loop
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(chat_change_hub.broadcast(payload), loop)


@router.websocket("/ws")
async def chat_ws(websocket: WebSocket):
    await chat_change_hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        chat_change_hub.disconnect(websocket)
    except Exception:
        chat_change_hub.disconnect(websocket)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _can_see_md(user: dict) -> bool:
    """Customer-app MD threads are the super admin's private line (demo excluded)."""
    return bool(user and user.get("fol_is_super_admin")) and not (user or {}).get("fol_is_demo")


def _guard_session(db: Session, session_id: int, user: dict) -> Optional[str]:
    """403 on an MD app thread for anyone but the super admin. Returns the
    session's phone_number (None if the session does not exist)."""
    phone = db.execute(
        text("SELECT phone_number FROM chat_sessions WHERE id = :sid"), {"sid": session_id}
    ).scalar()
    if phone and str(phone).startswith("md:") and not _can_see_md(user):
        raise HTTPException(status_code=403, detail="MD chats are private to the super admin")
    return phone


def _agent_meta(user: dict) -> dict:
    return {"agent_id": (user or {}).get("sub"), "agent_name": (user or {}).get("fol_name") or ""}


# ─── Pydantic models ─────────────────────────────────────────────────────────

class SendMessagePayload(BaseModel):
    session_id: int
    message: str
    reply_to_wa_id: Optional[str] = None


class DispatchSlipPayload(BaseModel):
    session_id: int
    order_id: str


class OrderConfirmationPayload(BaseModel):
    """
    Trigger the 'order_confirmation' WhatsApp template for a customer.
    phone must be E.164 without '+', e.g. '919311886444'.
    """
    phone: str
    customer_name: str
    order_id: str
    amount: str                  # e.g. "₹999"
    session_id: Optional[int] = None   # if provided, message is saved to that session


class SavedReplySendPayload(BaseModel):
    session_id: int


class ProductSendPayload(BaseModel):
    session_id: int
    sku: Optional[str] = None
    name: Optional[str] = None
    query: Optional[str] = None


class PostSendPayload(BaseModel):
    session_id: int
    work_id: str
    platform: str


class PaymentRequestPayload(BaseModel):
    session_id: int
    amount: float


class RefineMessagePayload(BaseModel):
    message: str


class SaveContactPayload(BaseModel):
    name: str
    phone: Optional[str] = None
    # Customer category: 1 = Wholesaler, 2 = Retailer, 3 = Consumer.
    category: Optional[int] = None


def _wa_message_id(response: Optional[dict]) -> Optional[str]:
    try:
        return (response or {}).get("messages", [{}])[0].get("id")
    except (IndexError, AttributeError, TypeError):
        return None


def _public_base_from_request(request: Request) -> str:
    configured = (
        os.getenv("CHAT_MEDIA_PUBLIC_BASE_URL")
        or os.getenv("PUBLIC_BACKEND_URL")
        or os.getenv("BACKEND_PUBLIC_URL")
        or os.getenv("BASE_URL")
        or ""
    ).rstrip("/")
    if configured:
        return configured

    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    host = forwarded_host or request.headers.get("host", "")
    scheme = forwarded_proto or request.url.scheme
    if host:
        return f"{scheme}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _attach_request_urls(saved: dict, request: Request) -> dict:
    base_url = _public_base_from_request(request)
    saved["public_url"] = media_public_url(saved["relative_path"], base_url)
    saved["download_url"] = media_download_url(
        saved["relative_path"],
        saved["filename"],
        base_url,
    )
    return saved


def _saved_reply_to_dict(row, request: Request) -> dict:
    item = dict(row._mapping if hasattr(row, "_mapping") else row)
    base_url = _public_base_from_request(request)
    relative_path = item.get("relative_path")
    if relative_path:
        item["media_url"] = media_public_url(relative_path, base_url)
        item["download_url"] = media_download_url(
            relative_path,
            item.get("file_name") or "",
            base_url,
        )
    return item


def _absolute_media_url(url: str, request: Request) -> str:
    if not url:
        return ""
    if str(url).startswith(("https://", "http://")):
        return url
    base_url = _public_base_from_request(request)
    slash = "" if str(url).startswith("/") else "/"
    return f"{base_url}{slash}{url}"


# ─── GET /chat/conversations ─────────────────────────────────────────────────

@router.get("/conversations")
def list_conversations(
    user=Depends(require_user),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """Return paginated list of chat sessions with last-message preview.

    Each row also carries the SAVED customer identity (customer_name,
    customer_category) resolved from the customer/offline_customer tables by the
    last-10-digit mobile tail — so a number saved with or without the 91 prefix
    shows the DB name, and the list can filter by Wholesaler/Retailer/Consumer."""
    ensure_chat_session_columns(db)
    from services.customer_category import ensure_category_columns
    ensure_category_columns(db)
    conditions = ["1=1"]
    params: dict = {"lim": limit, "off": offset}
    if not _can_see_md(user):
        conditions.append("cs.phone_number NOT LIKE 'md:%'")

    if status:
        conditions.append("cs.status = :status")
        params["status"] = status

    # WhatsApp-style search: the term is matched against everything the sidebar
    # shows or holds — the SAVED customer name (which is what the row displays,
    # so searching it must work), the WhatsApp profile name, the phone number
    # digits-only (so "+91 98765 43210" finds "919876543210"), and the FULL
    # message history, not just the last-message preview.
    match_select = ""
    extra_join = ""
    term = (search or "").strip()
    if term:
        # Escape LIKE wildcards so a literal % or _ typed by the user matches
        # itself rather than acting as a wildcard.
        esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["search"] = f"%{esc}%"
        digits = re.sub(r"\D", "", term)
        phone_clause = ""
        if digits:
            params["digits"] = f"%{digits}%"
            phone_clause = (
                "REGEXP_REPLACE(cs.phone_number, '[^0-9]', '') LIKE :digits OR"
            )
        # customer/offline_customer name matches used to be a correlated EXISTS
        # per chat_sessions row (a full re-scan of both tables for every open
        # chat). Resolving them ONCE here and joining back by phone tail turns
        # that O(sessions x customers) scan into O(customers) + O(sessions).
        extra_join = """
            LEFT JOIN (
                SELECT RIGHT(c3.mobile, 10) COLLATE utf8mb4_general_ci AS last10
                FROM customer c3 WHERE c3.name LIKE :search
                UNION
                SELECT RIGHT(o3.mobile, 10) COLLATE utf8mb4_general_ci
                FROM offline_customer o3 WHERE o3.name LIKE :search
            ) name_match ON name_match.last10 = RIGHT(cs.phone_number, 10)
        """
        conditions.append(f"""(
            {phone_clause}
            cs.wa_contact_name LIKE :search OR
            cs.last_message    LIKE :search OR
            name_match.last10 IS NOT NULL OR
            cs.id IN (SELECT DISTINCT cm3.session_id FROM chat_messages cm3
                      WHERE cm3.message LIKE :search)
        )""")
        # Show WHICH message matched, like WhatsApp does, instead of an unrelated
        # last-message preview. Only evaluated for the <=200 returned rows, so
        # this per-row subquery (unlike the ones above) was never the bottleneck.
        match_select = """,
            (SELECT cm4.message FROM chat_messages cm4
              WHERE cm4.session_id = cs.id AND cm4.message LIKE :search
              ORDER BY cm4.timestamp DESC, cm4.id DESC LIMIT 1) AS match_message"""

    where = " AND ".join(conditions)

    rows = db.execute(text(f"""
        SELECT
            cs.id,
            cs.phone_number,
            cs.wa_contact_name,
            cs.last_message,
            cs.last_message_at,
            cs.status,
            cs.flag,
            cs.is_human,
            cs.preferred_language,
            cs.lead_source,
            cs.affiliate_name,
            cs.channel,
            cs.created_at,
            cs.updated_at,
            COALESCE(
                (SELECT NULLIF(c1.name,'') FROM customer c1
                 WHERE c1.mobile LIKE CONCAT('%', RIGHT(cs.phone_number, 10)) COLLATE utf8mb4_general_ci
                 ORDER BY c1.customer_id DESC LIMIT 1),
                (SELECT NULLIF(o1.name,'') FROM offline_customer o1
                 WHERE o1.mobile LIKE CONCAT('%', RIGHT(cs.phone_number, 10)) COLLATE utf8mb4_general_ci
                 ORDER BY o1.customer_id DESC LIMIT 1)
            ) AS customer_name,
            COALESCE(
                (SELECT c2.category FROM customer c2
                 WHERE c2.mobile LIKE CONCAT('%', RIGHT(cs.phone_number, 10)) COLLATE utf8mb4_general_ci
                   AND c2.category IS NOT NULL
                 ORDER BY c2.category ASC LIMIT 1),
                (SELECT o2.category FROM offline_customer o2
                 WHERE o2.mobile LIKE CONCAT('%', RIGHT(cs.phone_number, 10)) COLLATE utf8mb4_general_ci
                   AND o2.category IS NOT NULL
                 ORDER BY o2.category ASC LIMIT 1)
            ) AS customer_category,
            (
                SELECT COUNT(*) FROM chat_messages cm
                WHERE cm.session_id = cs.id AND cm.sender = 'user'
                  AND cm.timestamp > COALESCE((
                      SELECT MAX(cm2.timestamp) FROM chat_messages cm2
                      WHERE cm2.session_id = cs.id AND cm2.sender IN ('ai','system')
                  ), '2000-01-01')
            ) AS unread_count,
            (cs.lead_source = 'admin' AND NOT EXISTS (
                SELECT 1 FROM chat_messages cm5
                WHERE cm5.session_id = cs.id AND cm5.sender = 'user'
            )) AS awaiting_reply,
            EXISTS (
                SELECT 1 FROM app_devices ad
                WHERE ad.mobile = RIGHT(cs.phone_number, 10) COLLATE utf8mb4_unicode_ci
                  AND ad.revoked_at IS NULL
            ) AS on_app
            {match_select}
        FROM chat_sessions cs
        {extra_join}
        WHERE {where}
        ORDER BY COALESCE(cs.last_message_at, cs.created_at) DESC, cs.id DESC
        LIMIT :lim OFFSET :off
    """), params).fetchall()

    return [dict(r._mapping) for r in rows]


@router.get("/conversations/by-id/{session_id}")
def get_conversation(
    session_id: int,
    user=Depends(require_user),
    db: Session = Depends(get_db),
):
    ensure_chat_session_columns(db)
    _guard_session(db, session_id, user)
    row = db.execute(text("""
        SELECT
            cs.id,
            cs.phone_number,
            cs.wa_contact_name,
            cs.last_message,
            cs.last_message_at,
            cs.status,
            cs.flag,
            cs.is_human,
            cs.preferred_language,
            cs.lead_source,
            cs.affiliate_name,
            cs.channel,
            cs.created_at,
            cs.updated_at,
            (
                SELECT COUNT(*) FROM chat_messages cm
                WHERE cm.session_id = cs.id AND cm.sender = 'user'
                  AND cm.timestamp > COALESCE((
                      SELECT MAX(cm2.timestamp) FROM chat_messages cm2
                      WHERE cm2.session_id = cs.id AND cm2.sender IN ('ai','system')
                  ), '2000-01-01')
            ) AS unread_count
        FROM chat_sessions cs
        WHERE cs.id = :sid
        LIMIT 1
    """), {"sid": session_id}).first()
    if not row:
        raise HTTPException(status_code=404, detail="Conversation not found")
    out = dict(row._mapping)
    # Attach the saved customer identity (DB name + category) — same enrichment
    # as the list endpoint, resolved by mobile tail with/without the 91 prefix.
    try:
        from services.customer_category import get_customer_record
        rec = get_customer_record(db, out.get("phone_number") or "")
        out["customer_name"] = (rec or {}).get("name") or None
        out["customer_category"] = (rec or {}).get("category")
    except Exception:
        out["customer_name"] = None
        out["customer_category"] = None
    return out


@router.post("/sessions/{session_id}/save-contact")
def save_session_contact(
    session_id: int,
    payload: SaveContactPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    session = db.execute(
        text("SELECT id, phone_number, wa_contact_name FROM chat_sessions WHERE id = :sid"),
        {"sid": session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    name = (payload.name or session.get("wa_contact_name") or "").strip()
    phone = normalize_local_phone(payload.phone or session.get("phone_number") or "")
    category = payload.category if payload.category in (1, 2, 3) else None
    if not name:
        raise HTTPException(status_code=400, detail="Contact name is required")
    if len(phone) != 10:
        raise HTTPException(status_code=400, detail="A valid 10-digit mobile number is required")

    from services.customer_category import ensure_category_columns, update_customer_category
    ensure_category_columns(db)
    try:
        result = db.execute(
            text("""
                INSERT INTO customer (name, mobile)
                VALUES (:name, :mobile)
                ON DUPLICATE KEY UPDATE
                    customer_id = LAST_INSERT_ID(customer_id),
                    name = CASE
                        WHEN VALUES(name) IS NOT NULL AND VALUES(name) <> '' THEN VALUES(name)
                        ELSE name
                    END
            """),
            {"name": name, "mobile": phone},
        )
        customer_id = result.lastrowid
        db.execute(
            text("""
                UPDATE chat_sessions
                SET wa_contact_name = :name, updated_at = :now
                WHERE id = :sid
            """),
            {"name": name, "now": datetime.now(), "sid": session_id},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Failed to save chat contact for session %s", session_id)
        raise HTTPException(status_code=500, detail="Failed to save contact") from exc

    # Admin-chosen category is an explicit override (no upgrade-only guard) —
    # written to BOTH customer tables for this mobile.
    if category:
        update_customer_category(db, phone, category, upgrade_only=False)

    notify_chat_change(session_id, "session")
    return {
        "success": True,
        "customer_id": customer_id,
        "name": name,
        "mobile": phone,
        "category": category,
        "session_id": session_id,
    }


@router.get("/sessions/{session_id}/last-order")
def get_session_last_order(
    session_id: int,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    session = db.execute(
        text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
        {"sid": session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    local_phone = normalize_local_phone(session["phone_number"] or "")
    if not local_phone:
        return {"order": None}

    order = db.execute(
        text("""
            SELECT
                o.order_id,
                o.created_at,
                o.total_amount,
                o.total_items,
                o.payment_status,
                o.delivery_status,
                o.order_status,
                o.awb_number,
                o.invoice_number,
                o.channel,
                COALESCE(a.name, c.name, oc.name) AS customer_name,
                COALESCE(a.mobile, c.mobile, oc.mobile) AS customer_mobile
            FROM orders o
            LEFT JOIN customer c ON c.customer_id = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN address a ON a.address_id = o.address_id
            WHERE
                RIGHT(REGEXP_REPLACE(COALESCE(c.mobile, ''), '[^0-9]', ''), 10) = :phone
                OR RIGHT(REGEXP_REPLACE(COALESCE(oc.mobile, ''), '[^0-9]', ''), 10) = :phone
                OR RIGHT(REGEXP_REPLACE(COALESCE(a.mobile, ''), '[^0-9]', ''), 10) = :phone
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT 1
        """),
        {"phone": local_phone},
    ).mappings().first()
    if not order:
        return {"order": None}

    items = db.execute(
        text("""
            SELECT
                p.name AS product_name,
                p.sku_id,
                oi.quantity,
                oi.unit_price,
                oi.total_price
            FROM order_items oi
            LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.order_id = :oid
            ORDER BY oi.item_id ASC
        """),
        {"oid": order["order_id"]},
    ).mappings().all()

    return {
        "order": {
            **dict(order),
            "items": [dict(item) for item in items],
        },
    }


@router.get("/recent-user-messages")
def recent_user_messages(
    user=Depends(require_user),
    since: Optional[str] = Query(None, description="ISO timestamp; user messages after this time"),
    after_id: Optional[int] = Query(None, ge=0, description="Return user messages with id greater than this"),
    latest: bool = Query(False, description="Return only the latest user message for bootstrapping"),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """
    Lightweight notification fallback for production Gunicorn deployments.
    Websocket broadcasts are instant when the webhook and socket share a worker;
    this DB-backed check catches messages when they land on a different worker.
    """
    where = ["cm.sender = 'user'"]
    if not _can_see_md(user):
        where.append("cs.phone_number NOT LIKE 'md:%'")
    params: dict = {"lim": 1 if latest else limit}
    order_direction = "DESC" if latest else "ASC"

    if after_id is not None:
        where.append("cm.id > :after_id")
        params["after_id"] = after_id
    elif not latest:
        if since:
            try:
                since_dt = datetime.fromisoformat(
                    since.replace("Z", "+00:00").replace("+00:00", "")
                )
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid 'since' datetime format")
        else:
            since_dt = datetime.utcnow() - timedelta(seconds=30)
        where.append("cm.timestamp > :since")
        params["since"] = since_dt

    where_clause = " AND ".join(where)

    rows = db.execute(
        text(f"""
            SELECT
                cm.id,
                cm.session_id,
                cm.message,
                cm.timestamp,
                cs.phone_number,
                cs.wa_contact_name,
                cs.status,
                cs.flag,
                cs.is_human,
                cs.last_message,
                cs.last_message_at
            FROM chat_messages cm
            JOIN chat_sessions cs ON cs.id = cm.session_id
            WHERE {where_clause}
            ORDER BY cm.id {order_direction}
            LIMIT :lim
        """),
        params,
    ).fetchall()

    result = []
    for row in rows:
        item = dict(row._mapping)
        if item.get("timestamp"):
            item["timestamp"] = item["timestamp"].isoformat()
        if item.get("last_message_at"):
            item["last_message_at"] = item["last_message_at"].isoformat()
        return_item = {
            "id": item["id"],
            "session_id": item["session_id"],
            "message": item["message"],
            "timestamp": item["timestamp"],
            "conversation": {
                "id": item["session_id"],
                "phone_number": item["phone_number"],
                "wa_contact_name": item["wa_contact_name"],
                "status": item["status"],
                "flag": item["flag"],
                "is_human": item["is_human"],
                "last_message": item["last_message"],
                "last_message_at": item["last_message_at"],
                "unread_count": 1,
            },
        }
        result.append(return_item)

    return result


# ─── Saved replies ───────────────────────────────────────────────────────────

@router.get("/saved-replies")
def list_saved_replies(
    request: Request,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    rows = db.execute(text("""
        SELECT
            id,
            title,
            message,
            media_url,
            download_url,
            relative_path,
            file_name,
            mime_type,
            file_size,
            created_by,
            is_active,
            created_at,
            updated_at
        FROM chat_saved_replies
        WHERE is_active = 1
        ORDER BY title ASC, id DESC
    """)).fetchall()
    return [_saved_reply_to_dict(row, request) for row in rows]


def _image_mime(data: bytes) -> str:
    """Image type from magic bytes, "" when it isn't a format the model reads."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


@router.post("/read-image-text")
async def read_image_text(file: UploadFile = File(...), _=Depends(require_user)):
    """Transcribe an image's text for the preview's Select text mode. Staff copy
    from it and verify against the image, so nothing here is trusted or stored."""
    from services.vision_service import read_text

    data = await file.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image is too large to read")
    # Sniff the bytes: /media labels extension-less WhatsApp files (and .webp on
    # the VM's Python 3.9) as application/octet-stream, so the browser's
    # content-type can't be trusted here.
    mime = _image_mime(data)
    if not mime:
        raise HTTPException(status_code=400, detail="Only images can be read")
    try:
        return {"text": await read_text(data, mime)}
    except Exception as exc:
        logger.warning("read-image-text failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not read the text in this image")


@router.post("/saved-replies")
async def create_saved_reply(
    request: Request,
    title: str = Form(...),
    message: str = Form(""),
    file: Optional[UploadFile] = File(None),
    user=Depends(require_user),
    db: Session = Depends(get_db),
):
    clean_title = (title or "").strip()
    clean_message = (message or "").strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Title is required")
    if len(clean_title) > 120:
        raise HTTPException(status_code=400, detail="Title must be 120 characters or less")

    media = {}
    if file and file.filename:
        content_type = file.content_type or "application/octet-stream"
        if not content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="Saved reply media must be an image")
        data = await file.read()
        if not data:
            raise HTTPException(status_code=400, detail="Image cannot be empty")
        media = _attach_request_urls(save_media_bytes(
            data,
            filename=file.filename or "saved-reply-photo",
            folder="saved-replies",
            content_type=content_type,
        ), request)

    if not clean_message and not media:
        raise HTTPException(status_code=400, detail="Add a message or photo")

    now = datetime.now()
    result = db.execute(text("""
        INSERT INTO chat_saved_replies (
            title,
            message,
            media_url,
            download_url,
            relative_path,
            file_name,
            mime_type,
            file_size,
            created_by,
            is_active,
            created_at,
            updated_at
        )
        VALUES (
            :title,
            :message,
            :media_url,
            :download_url,
            :relative_path,
            :file_name,
            :mime_type,
            :file_size,
            :created_by,
            1,
            :now,
            :now
        )
    """), {
        "title": clean_title,
        "message": clean_message or None,
        "media_url": media.get("public_url"),
        "download_url": media.get("download_url"),
        "relative_path": media.get("relative_path"),
        "file_name": media.get("filename"),
        "mime_type": media.get("content_type"),
        "file_size": media.get("size"),
        "created_by": user.get("sub") if isinstance(user, dict) else None,
        "now": now,
    })
    db.commit()

    row = db.execute(text("""
        SELECT
            id,
            title,
            message,
            media_url,
            download_url,
            relative_path,
            file_name,
            mime_type,
            file_size,
            created_by,
            is_active,
            created_at,
            updated_at
        FROM chat_saved_replies
        WHERE id = :id
    """), {"id": result.lastrowid}).first()
    return _saved_reply_to_dict(row, request)


@router.delete("/saved-replies/{reply_id}")
def delete_saved_reply(
    reply_id: int,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    result = db.execute(text("""
        UPDATE chat_saved_replies
        SET is_active = 0, updated_at = :now
        WHERE id = :id AND is_active = 1
    """), {"id": reply_id, "now": datetime.now()})
    db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Saved reply not found")
    return {"success": True, "id": reply_id}


@router.post("/saved-replies/{reply_id}/send")
async def send_saved_reply(
    request: Request,
    reply_id: int,
    payload: SavedReplySendPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    session = db.execute(
        text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
        {"sid": payload.session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    row = db.execute(text("""
        SELECT
            id,
            title,
            message,
            media_url,
            download_url,
            relative_path,
            file_name,
            mime_type,
            file_size
        FROM chat_saved_replies
        WHERE id = :id AND is_active = 1
    """), {"id": reply_id}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Saved reply not found")

    reply = _saved_reply_to_dict(row, request)
    message = (reply.get("message") or "").strip()
    media_url = reply.get("media_url") or ""
    file_name = reply.get("file_name") or "saved-reply-photo"
    mime_type = reply.get("mime_type") or ""
    phone = session["phone_number"]

    if not message and not media_url:
        raise HTTPException(status_code=400, detail="Saved reply is empty")

    meta = {
        "flow": "saved_reply",
        "saved_reply_id": reply_id,
        "saved_reply_title": reply.get("title"),
    }
    wa_id = None
    success = False
    display_message = message or f"[image] {file_name}"

    try:
        if media_url:
            wa_resp = await send_image_message(phone, media_url, caption=message[:1024])
            meta.update({
                "media_type": "image",
                "mime_type": mime_type,
                "media_url": media_url,
                "download_url": reply.get("download_url"),
                "file_name": file_name,
                "file_size": reply.get("file_size"),
            })
        else:
            wa_resp = await send_text_message(phone, message)
        wa_id = _wa_message_id(wa_resp)
        meta["wa_send_status"] = "sent"
        success = True
    except Exception as exc:
        logger.exception("Failed to send saved reply %s to %s", reply_id, phone)
        meta["wa_send_status"] = "failed"
        meta["error"] = str(exc)

    message_id = save_message(
        db,
        payload.session_id,
        "ai",
        display_message,
        wa_message_id=wa_id,
        meta=meta,
    )

    return {
        "success": success,
        "message_id": message_id,
        "saved_reply_id": reply_id,
    }


# ─── Operator product sharing ────────────────────────────────────────────────

def _product_result(product: dict, image_url: str = "") -> dict:
    return {
        "id": product.get("id"),
        "name": product.get("name"),
        "sku": product.get("sku"),
        "price_display": product.get("effective_price") or product.get("price_display"),
        "regular_price": product.get("price_display"),
        "sale_price": product.get("sale_price_display"),
        "on_sale": product.get("on_sale"),
        "in_stock": product.get("in_stock"),
        "link": product.get("link"),
        "image_url": image_url,
    }


@router.get("/products/search")
async def search_chat_products(
    request: Request,
    query: str = Query(""),
    limit: int = Query(12, ge=1, le=30),
    _=Depends(require_user),
):
    from services.product_catalogue import get_product_images_by_sku, search_products

    products = await search_products(query or "", limit=limit)
    result = []
    for product in products:
        images = await get_product_images_by_sku(
            (product.get("sku") or "").strip(),
            product_name=(product.get("name") or "").strip(),
        )
        image_url = _absolute_media_url(images[0], request) if images else ""
        result.append(_product_result(product, image_url=image_url))
    return result


@router.post("/products/send")
async def send_chat_product(
    request: Request,
    payload: ProductSendPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    from services.product_catalogue import (
        download_product_image_to_media,
        format_product_card,
        get_product_images_by_sku,
        search_products,
    )

    session = db.execute(
        text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
        {"sid": payload.session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    query = (payload.query or payload.sku or payload.name or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Product search is required")

    products = await search_products(query, limit=8)
    product = None
    sku = (payload.sku or "").strip().lower()
    name = (payload.name or "").strip().lower()
    if sku:
        product = next(
            (p for p in products if (p.get("sku") or "").strip().lower() == sku),
            None,
        )
    if not product and name:
        product = next(
            (p for p in products if (p.get("name") or "").strip().lower() == name),
            None,
        )
    if not product and products:
        product = products[0]
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    text_message = format_product_card(product)
    product_sku = (product.get("sku") or "").strip()
    product_name = (product.get("name") or "").strip()
    images = await get_product_images_by_sku(product_sku, product_name=product_name)
    image_url = _absolute_media_url(images[0], request) if images else ""
    phone = session["phone_number"]

    meta = {
        "flow": "operator_product_share",
        "product_name": product_name,
        "sku": product_sku,
        "product_link": product.get("link"),
        "product_price": product.get("effective_price") or product.get("price_display"),
        "product_in_stock": product.get("in_stock"),
    }
    display_message = text_message
    wa_id = None
    success = False

    try:
        sent_with_image = False

        # mtm-store catalogue images are public and WhatsApp-fetchable, so send the
        # URL directly (same path the AI auto-reply uses). Only if WhatsApp rejects
        # the remote URL do we re-host a copy on this server as a fallback.
        if image_url:
            try:
                wa_resp = await send_image_message(phone, image_url, caption=text_message[:1024])
                meta.update({
                    "media_type": "image",
                    "mime_type": "image/*",
                    "media_url": image_url,
                    "download_url": image_url,
                    "file_name": f"{product_sku or product_name or 'product'}.jpg",
                    "source_image_url": image_url,
                })
                sent_with_image = True
            except Exception as direct_exc:
                logger.warning(
                    "Direct product image send failed for %s (%s); trying re-host: %s",
                    product_sku or product_name, image_url, direct_exc,
                )
                downloaded_image = await download_product_image_to_media(
                    image_url,
                    product_sku=product_sku,
                    product_name=product_name,
                    public_base_url=_public_base_from_request(request),
                )
                wa_image_url = (downloaded_image or {}).get("public_url") or ""
                if wa_image_url:
                    wa_resp = await send_image_message(phone, wa_image_url, caption=text_message[:1024])
                    meta.update({
                        "media_type": "image",
                        "mime_type": downloaded_image.get("content_type") or "image/*",
                        "media_url": wa_image_url,
                        "download_url": downloaded_image.get("download_url") or wa_image_url,
                        "file_name": downloaded_image.get("filename") or f"{product_sku or product_name or 'product'}.jpg",
                        "file_size": downloaded_image.get("size"),
                        "source_image_url": image_url,
                    })
                    sent_with_image = True

        if not sent_with_image:
            wa_resp = await send_text_message(phone, text_message, preview_url=True)
            meta.update({
                "link_preview": True,
                "product_has_photo": False,
                "source_image_url": image_url,
                "image_downloaded": False,
            })
        wa_id = _wa_message_id(wa_resp)
        meta["wa_send_status"] = "sent"
        success = True
    except Exception as exc:
        logger.exception("Failed to share product %s to %s", product_sku or product_name, phone)
        meta["wa_send_status"] = "failed"
        meta["error"] = str(exc)

    message_id = save_message(
        db,
        payload.session_id,
        "ai",
        display_message,
        wa_message_id=wa_id,
        meta=meta,
    )
    return {
        "success": success,
        "message_id": message_id,
        "product": _product_result(product, image_url=image_url),
    }


# ─── Published social posts (Facebook / Instagram) ───────────────────────────
#
# Sharing a post we ALREADY published, not making a new one. Everything comes
# off our own board (services/marketing/posts.py) — no Graph API call — so the
# picker only ever offers posts whose media is already sitting in our media
# tree. That media has demonstrably been fetched from the public internet
# before, because Instagram pulls the asset from its URL at publish time, so
# handing the same URL to WhatsApp needs no re-hosting fallback.


@router.get("/posts/search")
def search_chat_posts(
    request: Request,
    platform: str = Query("facebook"),
    query: str = Query(""),
    limit: int = Query(24, ge=1, le=500),
    _=Depends(require_user),
):
    """Published posts for one platform.

    The chat picker asks for the whole index with no query and then ranks it in
    the browser as the staffer types, so this is normally one request per picker
    session rather than one per keystroke.
    """
    from services.marketing import posts as mkt_posts

    results = mkt_posts.list_published(platform, query=query, limit=limit)
    for post in results:
        post["media_url"] = _absolute_media_url(post["media_url"], request)
    return results


@router.post("/posts/send")
async def send_chat_post(
    request: Request,
    payload: PostSendPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    from services.marketing import posts as mkt_posts

    session = db.execute(
        text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
        {"sid": payload.session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    post = mkt_posts.get_published(payload.work_id, payload.platform)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    media_url = _absolute_media_url(post["media_url"], request)
    if not media_url:
        raise HTTPException(status_code=400, detail="This post has no photo or video.")

    # The customer gets the media and the post link, nothing else. The post's
    # own caption is written for Instagram and is only shown in the picker, to
    # help the staffer recognise which post they are sending.
    permalink = post.get("permalink") or ""

    phone = session["phone_number"]
    is_video = post["media_kind"] == "video"
    meta = {
        "flow": "operator_post_share",
        "post_platform": post["platform"],
        "post_work_id": post["work_id"],
        "post_link": permalink,
        "media_type": "video" if is_video else "image",
        "mime_type": "video/mp4" if is_video else "image/*",
        "media_url": media_url,
        "download_url": media_url,
        "file_name": media_url.rsplit("/", 1)[-1] or ("post.mp4" if is_video else "post.jpg"),
    }

    wa_id = None
    success = False
    try:
        sender = send_video_message if is_video else send_image_message
        wa_resp = await sender(phone, media_url, caption=permalink)
        wa_id = _wa_message_id(wa_resp)
        meta["wa_send_status"] = "sent"
        success = True
    except Exception as exc:
        logger.exception("Failed to share %s post %s to %s",
                         post["platform"], post["work_id"], phone)
        meta["wa_send_status"] = "failed"
        meta["error"] = str(exc)

    message_id = save_message(
        db, payload.session_id, "ai", permalink, wa_message_id=wa_id, meta=meta,
    )
    return {"success": success, "message_id": message_id, "post": post}


# ─── Operator marketing template (shop_now) ──────────────────────────────────
#
# The same approved template services/affiliate_lead_poller.py fires when an
# affiliate logs a lead, but sent deliberately by a staffer from the chat sidebar:
# type a number, pick a product, send. Two differences from the affiliate path,
# both deliberate:
#
#   • No lead token. The affiliate flow appends `?lt=<token>` to both button URLs
#     so mtm-store can resolve that lead's full cart and attribute the commission.
#     A staff send has no lead and no affiliate, so the buttons carry the plain
#     product slug — a normal product page and a normal direct-buy link.
#   • No affiliate_leads row. The only record is the chat itself, which is where
#     staff will look for it.
#
# `shop_now` is a MARKETING template, so it may be sent outside the 24-hour
# service window — that is the whole point of using it — but it is subject to
# Meta's per-recipient pacing cap (error 131049). That error is surfaced verbatim
# rather than flattened into "send failed", because the only useful response to it
# is knowing it was Meta throttling and not a bad number.

# Meta rejects a template parameter containing newlines, tabs, or 4+ consecutive
# spaces. Product names come from the store catalogue and are usually clean; this
# is the guard for the one that isn't.
_TEMPLATE_PARAM_NOISE = re.compile(r"[\r\n\t]+|\s{4,}")

# A double-clicked Send must not become two marketing messages. Scoped to the
# same product, so sending a second, different product straight after still works.
SHOP_NOW_RESEND_COOLDOWN_SECONDS = 90


class ShopNowSendPayload(BaseModel):
    phone: str
    name: Optional[str] = None
    sku: Optional[str] = None
    product_id: Optional[str] = None


def _template_safe(value: str) -> str:
    return _TEMPLATE_PARAM_NOISE.sub(" ", str(value or "")).strip()


async def _resolve_catalogue_product(sku: str = "", product_id: str = "") -> Optional[dict]:
    """Find one product in the live mtm-store catalogue, by id then SKU.

    Same source as the affiliate trigger (services/product_catalogue), so the
    price and image in a staff send match the ones an affiliate send would carry.
    """
    from services.product_catalogue import get_catalogue

    catalogue = await get_catalogue()
    if product_id:
        match = next((p for p in catalogue if str(p.get("id")) == str(product_id)), None)
        if match:
            return match
    if sku:
        wanted = sku.strip().lower()
        match = next(
            (p for p in catalogue if (p.get("sku") or "").strip().lower() == wanted), None
        )
        if match:
            return match
    return None


async def _shop_now_image_url(product: dict) -> str:
    """The photo the template header will carry.

    The catalogue entry is the first choice, but a product can be missing one
    there and still have photos in `product_images` — and the product PICKER on
    the previous step already falls back to those, via get_product_images_by_sku.
    Without the same fallback here, such a product showed a thumbnail when staff
    picked it and then dead-ended at the preview: "no image in the store
    catalogue", Send greyed out, no way forward and nothing to do about it.

    Both URLs come out of product_catalogue's own normaliser, so what Meta is
    asked to fetch is the same address the WhatsApp agent sends photos from.
    """
    from services.product_catalogue import (
        get_product_images_by_sku,
        public_product_image_url,
    )

    direct = (product.get("image_url") or product.get("og_image_url") or "").strip()
    if direct:
        return public_product_image_url(direct)

    images = await get_product_images_by_sku(
        (product.get("sku") or "").strip(),
        product_name=(product.get("name") or "").strip(),
    )
    return images[0] if images else ""


def _shop_now_fields(product: dict, image_url: str = "") -> dict:
    """Exactly what the template will carry — shared by preview and send.

    The preview a staffer approves and the message that actually goes out are
    built here and nowhere else, so they cannot drift apart. `image_url` is
    resolved by _shop_now_image_url (async, so it cannot happen inline here) and
    passed in by both callers; omitting it falls back to the catalogue photo.

    `offer_price` is the product price plus its delivery cost, matching what
    affiliate_lead_poller quotes: the number is what lands on the customer's bill,
    and the same product must not be advertised at two different prices depending
    on which flow sent it.
    """
    from services.product_catalogue import format_price

    slug = (product.get("slug") or "").strip()
    image_url = (
        image_url or product.get("image_url") or product.get("og_image_url") or ""
    ).strip()
    amount = (
        product.get("sale_price_amount")
        if product.get("on_sale")
        else product.get("price_amount")
    )
    delivery = product.get("delivery_cost") or 0
    total = float(amount or 0) + float(delivery or 0)

    fields = {
        "product_name": _template_safe(product.get("name") or ""),
        "offer_price": format_price(total, "INR") if total > 0 else "",
        "image_url": image_url,
        "slug": slug,
        # Suffixes, not URLs: the template's buttons carry the store's base and
        # append these. Mirrors the affiliate flow minus its `lt` token.
        "order_now_suffix": f"{slug}?buy=1" if slug else "",
        "view_details_suffix": slug,
        "price_amount": amount,
        "delivery_cost": delivery,
    }
    fields["missing"] = [
        label
        for label, ok in (
            ("image", bool(image_url)),
            ("price", bool(fields["offer_price"])),
            ("product page", bool(slug)),
        )
        if not ok
    ]
    return fields


def _existing_conversation(db: Session, phone: str) -> Optional[dict]:
    """The conversation this number already has, if any.

    `customer_name` is NOT a column on chat_sessions. It is DERIVED, from the
    customer / offline_customer tables — list_conversations COALESCEs a subquery
    over both, and /conversations/by-id calls get_customer_record. Selecting it
    here as though it were a column made the preview endpoint fail with "Unknown
    column 'customer_name' in 'field list'" on every single call: the card never
    rendered, so Send stayed disabled and the dialog could not be got past.

    Kept as its own function so a test can run this query against a table built
    from the real column set, which is the only thing that would have caught it —
    the guard tests all pass a db that refuses to be touched.
    """
    row = db.execute(
        text(
            "SELECT id, phone_number, wa_contact_name "
            "FROM chat_sessions WHERE phone_number = :ph"
        ),
        {"ph": phone},
    ).mappings().first()
    if not row:
        return None

    # Saved name beats the WhatsApp profile name, matching the sidebar and
    # /conversations/by-id. A lookup failure here must not sink the preview —
    # the WhatsApp name is a perfectly good answer.
    saved_name = ""
    try:
        from services.customer_category import get_customer_record

        saved_name = (get_customer_record(db, phone) or {}).get("name") or ""
    except Exception as exc:
        logger.debug("shop_now preview: saved-name lookup failed for %s: %s", phone, exc)

    return {
        "session_id": row["id"],
        "name": saved_name or row["wa_contact_name"] or "",
    }


def _recent_shop_now_sku(db: Session, session_id: int, sku: str) -> bool:
    """Was this exact product already sent to this chat moments ago?"""
    import json as _json

    if not sku:
        return False
    rows = db.execute(
        text(
            """
            SELECT meta FROM chat_messages
            WHERE session_id = :sid
              AND message LIKE '[template:shop_now]%'
              AND timestamp >= :since
            ORDER BY id DESC LIMIT 5
            """
        ),
        {
            "sid": session_id,
            "since": datetime.now() - timedelta(seconds=SHOP_NOW_RESEND_COOLDOWN_SECONDS),
        },
    ).scalars().all()
    for raw in rows:
        try:
            if (_json.loads(raw or "{}") or {}).get("sku") == sku:
                return True
        except Exception:
            continue
    return False


@router.get("/marketing/shop-now/preview")
async def preview_shop_now(
    request: Request,
    sku: str = Query(""),
    product_id: str = Query(""),
    phone: str = Query(""),
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """What this send would look like, resolved server-side.

    The dashboard shows this verbatim before the staffer commits: a marketing
    template cannot be unsent, so the price and product on screen have to be the
    ones that will actually go out, not a client-side guess at them.
    """
    from services.chat_service import normalize_phone

    product = await _resolve_catalogue_product(sku=sku, product_id=product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found in the store catalogue")

    fields = _shop_now_fields(product, await _shop_now_image_url(product))

    # Tell the staffer up front whether this number already has a conversation —
    # the template lands in that thread rather than starting a new one.
    normalized = normalize_phone(phone or "")
    existing = _existing_conversation(db, normalized) if normalized else None

    return {
        "product": _product_result(product, image_url=fields["image_url"]),
        "product_name": fields["product_name"],
        "offer_price": fields["offer_price"],
        "image_url": fields["image_url"],
        "order_now_suffix": fields["order_now_suffix"],
        "view_details_suffix": fields["view_details_suffix"],
        "missing": fields["missing"],
        "phone": normalized,
        "existing_conversation": existing,
    }


@router.post("/marketing/shop-now/send")
async def send_shop_now_marketing(
    payload: ShopNowSendPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Send the shop_now marketing template to a number, from the chat sidebar."""
    from services.chat_service import normalize_phone
    from services.whatsapp_service import (
        extract_error_detail,
        looks_like_not_on_whatsapp,
        send_shop_now_template,
    )

    phone = normalize_phone(payload.phone or "")
    # normalize_phone returns the digits it managed to salvage, so a too-short
    # result means the input was never a usable Indian mobile number.
    if len(phone) != 12:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number")

    product = await _resolve_catalogue_product(
        sku=payload.sku or "", product_id=payload.product_id or ""
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found in the store catalogue")

    fields = _shop_now_fields(product, await _shop_now_image_url(product))
    if fields["missing"]:
        raise HTTPException(
            status_code=400,
            detail=(
                f"This product is missing its {', '.join(fields['missing'])} "
                "in the store catalogue, so the template cannot be built."
            ),
        )

    product_sku = (product.get("sku") or "").strip()
    ensure_chat_session_columns(db)
    session = get_or_create_session(db, phone, (payload.name or "").strip())

    if _recent_shop_now_sku(db, session["id"], product_sku):
        raise HTTPException(
            status_code=409,
            detail="This product was already sent to this number moments ago.",
        )

    try:
        wa_resp = await send_shop_now_template(
            to=phone,
            image_url=fields["image_url"],
            product_name=fields["product_name"],
            offer_price=fields["offer_price"],
            order_now_suffix=fields["order_now_suffix"],
            view_details_suffix=fields["view_details_suffix"],
        )
    except Exception as exc:
        detail = extract_error_detail(exc)
        logger.warning("shop_now marketing send failed for %s: %s", phone, detail)
        if looks_like_not_on_whatsapp(exc):
            raise HTTPException(
                status_code=400, detail=f"{phone} is not on WhatsApp. ({detail})"
            )
        raise HTTPException(status_code=502, detail=f"WhatsApp rejected the send: {detail}")

    # send_template_message() returns {"status": "skipped"} instead of raising when
    # the WA credentials are missing — without this branch a config gap would look
    # like a successful send and get logged into the chat as one.
    if (wa_resp or {}).get("status") == "skipped":
        reason = (wa_resp or {}).get("reason", "WhatsApp is not configured")
        raise HTTPException(status_code=503, detail=f"WhatsApp send skipped: {reason}")

    # Tag the conversation with where it came from, the way the affiliate and
    # IndiaMART flows do, so the sidebar shows "Admin Lead" against it.
    #
    # Only when the session has no source yet. An affiliate's lead that staff
    # later send a template to is still the affiliate's: orders.py attributes
    # commission off exactly this column (lead_source = 'affiliate'), so
    # overwriting it here would quietly cost someone their credit for a sale.
    db.execute(
        text(
            "UPDATE chat_sessions SET lead_source = 'admin', updated_at = :now "
            "WHERE id = :sid AND (lead_source IS NULL OR lead_source = '')"
        ),
        {"now": datetime.now(), "sid": session["id"]},
    )
    db.commit()

    wa_id = _wa_message_id(wa_resp)
    message_id = save_message(
        db,
        session["id"],
        "system",
        f"[template:shop_now] {fields['product_name']} / {fields['offer_price']} (sent by staff)",
        wa_message_id=wa_id,
        meta={
            "flow": "operator_shop_now",
            "product_name": fields["product_name"],
            "sku": product_sku,
            "product_price": fields["offer_price"],
            "product_link": product.get("link"),
            "media_type": "image",
            "media_url": fields["image_url"],
            "download_url": fields["image_url"],
            "source_image_url": fields["image_url"],
            "wa_send_status": "sent",
        },
    )

    logger.info("shop_now marketing template sent to %s (sku=%s)", phone, product_sku)
    return {
        "success": True,
        "session_id": session["id"],
        "message_id": message_id,
        "wa_message_id": wa_id,
        "phone": phone,
        "product_name": fields["product_name"],
        "offer_price": fields["offer_price"],
    }


# ─── Any approved template, to one number (the sidebar "+" dialog) ──────────

class TemplateSendPayload(BaseModel):
    phone: str
    name: Optional[str] = None
    template_name: str
    values: Optional[dict] = None


@router.get("/templates")
async def chat_templates(_=Depends(require_user)):
    """Approved templates only — the dialog can only send those."""
    from services import whatsapp_templates as wt

    try:
        return {"templates": await wt.list_templates(approved_only=True)}
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/templates/send")
async def send_template_to_one(
    payload: TemplateSendPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    from services import whatsapp_templates as wt
    from services.chat_service import normalize_phone
    from services.whatsapp_service import extract_error_detail, looks_like_not_on_whatsapp

    phone = normalize_phone(payload.phone or "")
    if len(phone) != 12:
        raise HTTPException(status_code=400, detail="Enter a valid 10-digit mobile number")

    try:
        template = await wt.get_template(payload.template_name.strip())
        if not template or str(template.get("status") or "").upper() != "APPROVED":
            raise wt.TemplateError(f"'{payload.template_name}' is not an approved template.")
        result = await wt.send_to_number(
            db, phone, template, payload.values or {}, contact_name=payload.name or ""
        )
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        detail = extract_error_detail(exc)
        logger.warning("template %s send failed for %s: %s", payload.template_name, phone, detail)
        if looks_like_not_on_whatsapp(exc):
            raise HTTPException(status_code=400, detail=f"{phone} is not on WhatsApp. ({detail})")
        raise HTTPException(status_code=502, detail=f"WhatsApp rejected the send: {detail}")

    return {"success": True, "phone": phone, **result}


class InvoiceSendPayload(BaseModel):
    invoice_number: str
    session_id: Optional[int] = None
    phone: Optional[str] = None  # from an order: the chat is found/created by number
    name: Optional[str] = None


@router.post("/send-invoice")
async def send_invoice(
    payload: InvoiceSendPayload,
    request: Request,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Zoho invoice PDF → the open chat, as the invoice_document template."""
    from services import invoice_whatsapp as iw
    from services import whatsapp_templates as wt
    from services.payment_receipt_service import whatsapp_window_open
    from services.whatsapp_service import extract_error_detail

    match = iw.INVOICE_NO_RE.search(payload.invoice_number or "")
    if not match:
        raise HTTPException(status_code=400, detail="Not an invoice number like mTm/2026-27/2227")
    sid = payload.session_id
    if not sid and payload.phone:
        from services.chat_service import normalize_phone

        phone = normalize_phone(payload.phone)
        if len(phone) != 12:
            raise HTTPException(status_code=400, detail="Customer mobile is not a valid 10-digit number")
        sid = get_or_create_session(db, phone, (payload.name or "").strip())["id"]
    session = db.execute(
        text("SELECT id, phone_number, wa_contact_name FROM chat_sessions WHERE id = :sid"),
        {"sid": sid},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        inv = await asyncio.to_thread(iw.find_invoice, match.group())
        saved = _attach_request_urls(save_media_bytes(
            inv["pdf"],
            filename=inv["invoice_number"].replace("/", "") + ".pdf",
            folder=f"chat/{sid}",
            content_type="application/pdf",
        ), request)
        if whatsapp_window_open(db, sid):
            # Customer wrote in the last 24h: a plain PDF + caption is deliverable.
            filename = inv["invoice_number"].replace("/", "") + ".pdf"
            cap = iw.caption(inv)
            wa_resp = await send_document_message(
                session["phone_number"], saved["public_url"], filename, caption=cap
            )
            message_id = save_message(
                db, sid, "ai", cap,
                wa_message_id=_wa_message_id(wa_resp),
                meta={
                    "flow": "operator_media",
                    "media_type": "document",
                    "mime_type": "application/pdf",
                    "media_url": saved["public_url"],
                    "download_url": saved["download_url"],
                    "file_name": filename,
                    "file_size": saved["size"],
                    "wa_send_status": "sent",
                },
            )
            return {"success": True, "invoice_number": inv["invoice_number"],
                    "via": "message", "message_id": message_id}
        template = await wt.get_template(iw.TEMPLATE_NAME)
        if not template:
            spec = {**iw.TEMPLATE_SPEC, "header": {"format": "document", "sample_url": saved["public_url"]}}
            created = await wt.create_template(spec)
            return {"success": False, "template_status": created.get("status"),
                    "detail": "Invoice template submitted to Meta for approval. Try again once it is approved."}
        status = str(template.get("status") or "").upper()
        if status != "APPROVED":
            raise wt.TemplateError(f"Invoice template is {status.lower()} at Meta, not approved yet.")
        result = await wt.send_to_number(
            db, session["phone_number"], template,
            iw.send_values(inv, saved["public_url"], saved["download_url"]),
            contact_name=session["wa_contact_name"] or "",
        )
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        detail = extract_error_detail(exc)
        logger.warning("invoice %s send failed for session %s: %s", match.group(), sid, detail)
        raise HTTPException(status_code=502, detail=f"Invoice send failed: {detail}")

    return {"success": True, "invoice_number": inv["invoice_number"], "via": "template", **result}


# ─── Operator payment request ────────────────────────────────────────────────

@router.post("/payment-request")
async def send_payment_request(
    payload: PaymentRequestPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    from services.payment_service import build_payment_qr_url

    if payload.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    session = db.execute(
        text("SELECT id, phone_number, wa_contact_name FROM chat_sessions WHERE id = :sid"),
        {"sid": payload.session_id},
    ).mappings().first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    phone = session["phone_number"]
    reference_id = f"CHAT-{payload.session_id}-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"
    amount_label = f"₹{payload.amount:,.2f}".rstrip("0").rstrip(".")

    upi_id = os.getenv("STORE_UPI_ID", "mtm-store@axl")
    upi_url = (
        f"upi://pay?pa={upi_id}"
        f"&am={payload.amount:.2f}"
        f"&pn=mTm+DaSh+Store"
        f"&tn=Order+{reference_id}"
        f"&cu=INR"
    )
    qr_url = build_payment_qr_url(upi_url)

    text_msg = (
        f"Payment request for {amount_label}\n"
        f"Please pay via UPI:\n"
        f"UPI ID: {upi_id}"
    )
    result = {
        "success": True,
        "upi_id": upi_id,
        "qr_url": qr_url,
        "reference_id": reference_id,
        "errors": [],
    }

    try:
        wa_resp = await send_text_message(phone, text_msg, preview_url=False)
        save_message(
            db,
            payload.session_id,
            "ai",
            text_msg,
            wa_message_id=_wa_message_id(wa_resp),
            meta={
                "flow": "operator_payment_link",
                "reference_id": reference_id,
                "amount": payload.amount,
                "upi_id": upi_id,
            },
        )
    except Exception as exc:
        logger.exception("Payment request text send failed for session %s", payload.session_id)
        result["success"] = False
        result["errors"].append(f"payment_link_send:{exc}")
        save_message(
            db,
            payload.session_id,
            "ai",
            f"[payment_link_send_failed] {reference_id}: {exc}",
            meta={
                "flow": "operator_payment_link_failed",
                "reference_id": reference_id,
                "amount": payload.amount,
                "upi_id": upi_id,
                "error": str(exc),
            },
        )

    if qr_url:
        try:
            caption = f"Scan this QR to pay {amount_label} via UPI"
            wa_resp = await send_image_message(phone, qr_url, caption=caption)
            save_message(
                db,
                payload.session_id,
                "ai",
                caption,
                wa_message_id=_wa_message_id(wa_resp),
                meta={
                    "flow": "payment_qr",
                    "reference_id": reference_id,
                    "amount": payload.amount,
                    "qr_url": qr_url,
                    "upi_id": upi_id,
                    "media_type": "image",
                    "mime_type": "image/png",
                    "media_url": qr_url,
                    "download_url": qr_url,
                    "file_name": f"payment-qr-{reference_id}.png",
                },
            )
        except Exception as exc:
            logger.exception("Payment QR send failed for session %s", payload.session_id)
            result["success"] = False
            result["errors"].append(f"payment_qr_send:{exc}")

    return result


# ─── Operator AI refine ──────────────────────────────────────────────────────

@router.post("/refine-message")
async def refine_message(
    payload: RefineMessagePayload,
    _=Depends(require_user),
):
    draft = (payload.message or "").strip()
    if not draft:
        raise HTTPException(status_code=400, detail="Message is required")
    try:
        from services.ai_service import refine_operator_message

        refined = await refine_operator_message(draft)
    except Exception as exc:
        logger.exception("Message refine failed")
        raise HTTPException(status_code=502, detail=f"AI refine failed: {exc}") from exc
    return {"message": refined or draft}


# ─── GET /chat/messages/{session_id} ─────────────────────────────────────────

@router.get("/messages/{session_id}")
def get_messages(
    session_id: int,
    user=Depends(require_user),
    limit: int = Query(100, ge=1, le=500),
    before_id: Optional[int] = Query(None, description="Cursor for pagination"),
    db: Session = Depends(get_db),
):
    """Return messages for a session, oldest-first."""
    phone = _guard_session(db, session_id, user)
    if phone and str(phone).startswith(("md:", "st:")) and not before_id:
        # Staff opened a customer-app thread: blue ticks on the customer's side.
        from services.customer_app import mark_read
        mark_read(db, session_id, "agent")
    params: dict = {"sid": session_id, "lim": limit}
    cursor_clause = ""
    if before_id:
        cursor_clause = "AND cm.id < :before_id"
        params["before_id"] = before_id

    rows = db.execute(text(f"""
        SELECT latest.id, latest.session_id, latest.wa_message_id, latest.sender,
               latest.message, latest.meta, latest.status, latest.timestamp
        FROM (
            SELECT cm.id, cm.session_id, cm.wa_message_id, cm.sender,
                   cm.message, cm.meta, cm.status, cm.timestamp
            FROM chat_messages cm
            WHERE cm.session_id = :sid {cursor_clause}
            ORDER BY cm.timestamp DESC, cm.id DESC
            LIMIT :lim
        ) latest
        ORDER BY latest.timestamp ASC, latest.id ASC
    """), params).fetchall()

    return [dict(r._mapping) for r in rows]


# ─── POST /chat/send ─────────────────────────────────────────────────────────

@router.post("/send")
async def send_message(
    payload: SendMessagePayload,
    background: BackgroundTasks,
    user=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Dashboard agent manually sends a WhatsApp message to a customer."""
    _guard_session(db, payload.session_id, user)
    session = db.execute(
        text("SELECT * FROM chat_sessions WHERE id = :sid"),
        {"sid": payload.session_id},
    ).fetchone()

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    phone = session.phone_number
    msg   = payload.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    # If replying to a specific (tagged) message, resolve it so the dashboard shows
    # the quote and WhatsApp threads the reply to that message.
    reply_to_meta = None
    reply_to_wa_id = (payload.reply_to_wa_id or "").strip()
    if reply_to_wa_id:
        qrow = db.execute(
            text("SELECT sender, message FROM chat_messages WHERE wa_message_id = :wid LIMIT 1"),
            {"wid": reply_to_wa_id},
        ).first()
        if qrow:
            qtext = (qrow[1] or "").strip()
            if qtext.startswith("[media") or qtext.startswith("[image"):
                qtext = "(media message)"
            reply_to_meta = {"wa_id": reply_to_wa_id, "text": qtext[:400], "sender": qrow[0]}

    # Tag as an OPERATOR (human) message so it's distinguishable from the bot.
    # (The old auto-learn-from-operator into sales_learning was retired — knowledge
    # is now curated explicitly via the Knowledge page's gap-resolution flow.)
    op_meta = {"flow": "operator", "operator": True, **_agent_meta(user)}
    if reply_to_meta:
        op_meta["reply_to"] = reply_to_meta
    message_id = save_message(db, payload.session_id, "ai", msg, meta=op_meta)

    # Dispatch WhatsApp in background so the dashboard doesn't block
    background.add_task(_dispatch_wa, phone, msg, reply_to_wa_id, message_id)

    return {"success": True, "phone": phone}


async def _dispatch_wa(
    phone: str,
    msg: str,
    context_message_id: str = "",
    saved_message_id: Optional[int] = None,
) -> None:
    db = SessionLocal()
    try:
        wa_resp = await send_text_message(phone, msg, context_message_id=context_message_id)
        wa_id = _wa_message_id(wa_resp)
        if saved_message_id and wa_id:
            db.execute(
                text("""
                    UPDATE chat_messages
                    SET wa_message_id = :wid, status = 'sent'
                    WHERE id = :mid
                """),
                {"wid": wa_id, "mid": saved_message_id},
            )
            db.commit()
    except Exception as exc:
        if saved_message_id:
            try:
                db.execute(
                    text("""
                        UPDATE chat_messages
                        SET status = 'failed'
                        WHERE id = :mid
                    """),
                    {"mid": saved_message_id},
                )
                db.commit()
            except Exception:
                db.rollback()
        logger.exception("Failed to dispatch manual WA message to %s", phone)
    finally:
        db.close()


# ─── POST /chat/send-media ───────────────────────────────────────────────────

@router.post("/send-media")
async def send_media_message(
    request: Request,
    session_id: int = Form(...),
    caption: str = Form(""),
    file: UploadFile = File(...),
    user=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Dashboard agent sends an image or file to a WhatsApp chat."""
    _guard_session(db, session_id, user)
    session = db.execute(
        text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
        {"sid": session_id},
    ).mappings().first()

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="File cannot be empty")

    content_type = file.content_type or "application/octet-stream"
    saved = _attach_request_urls(save_media_bytes(
        data,
        filename=file.filename or "attachment",
        folder=f"chat/{session_id}",
        content_type=content_type,
    ), request)

    phone = session["phone_number"]
    media_type = "image" if content_type.startswith("image/") else "document"
    if str(phone).startswith(("md:", "st:")):
        # App threads play video/voice inline, so keep the real kind there.
        if content_type.startswith("video/"):
            media_type = "video"
        elif content_type.startswith("audio/"):
            media_type = "audio"
    message = caption.strip() or (
        f"[image] {saved['filename']}" if media_type == "image" else f"[file] {saved['filename']}"
    )
    meta = {
        "flow": "operator_media",
        "media_type": media_type,
        "mime_type": content_type,
        "media_url": saved["public_url"],
        "download_url": saved["download_url"],
        "file_name": saved["filename"],
        "file_size": saved["size"],
        **_agent_meta(user),
    }

    try:
        if media_type == "image":
            wa_resp = await send_image_message(phone, saved["public_url"], caption=caption.strip())
        else:
            wa_resp = await send_document_message(
                phone,
                saved["public_url"],
                saved["filename"],
                caption=caption.strip(),
            )
        meta["wa_send_status"] = "sent"
        wa_id = _wa_message_id(wa_resp)
    except Exception as exc:
        logger.exception("Failed to send chat media to %s", phone)
        meta["wa_send_status"] = "failed"
        meta["error"] = str(exc)
        wa_id = None

    message_id = save_message(db, session_id, "ai", message, wa_message_id=wa_id, meta=meta)
    return {
        "success": meta["wa_send_status"] == "sent",
        "message_id": message_id,
        "media": meta,
    }


# ─── POST /chat/send-dispatch-slip ───────────────────────────────────────────

@router.post("/send-dispatch-slip")
async def send_dispatch_slip_message(
    payload: DispatchSlipPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Send the Delhivery tracking link and dispatch slip PDF to the open chat."""
    from services.dispatch_slip_service import send_order_dispatch_update

    if not payload.order_id.strip():
        raise HTTPException(status_code=400, detail="Order ID is required")

    result = await send_order_dispatch_update(
        db,
        payload.order_id.strip(),
        session_id=payload.session_id,
    )
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Dispatch update failed")

    return result


# ─── POST /chat/send-payment-receipt ─────────────────────────────────────────

@router.post("/send-payment-receipt")
async def send_payment_receipt_message(
    payload: DispatchSlipPayload,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """Re-send the order's payment receipt image to the open chat. Never records
    money — that only happens when the accounts number confirms on WhatsApp."""
    from services.payment_receipt_service import send_payment_receipt

    if not payload.order_id.strip():
        raise HTTPException(status_code=400, detail="Order ID is required")

    result = await send_payment_receipt(db, payload.order_id.strip(), session_id=payload.session_id)
    if result.get("skipped"):
        result = {"success": False, "error": result["reason"]}
    if not result.get("success"):
        detail = {
            "no_payment_recorded": "No payment on record for this order — accounts must confirm it first.",
            "order_not_found": "Order not found.",
            "order_rejected": "Order is rejected.",
            "whatsapp_disabled_for_order": "WhatsApp is switched off for this order.",
        }.get(result.get("error"), result.get("error") or "Receipt send failed")
        raise HTTPException(status_code=400, detail=detail)
    return result


# ─── POST /chat/send-order-confirmation ──────────────────────────────────────

@router.post("/send-order-confirmation")
async def send_order_confirmation_endpoint(
    payload: OrderConfirmationPayload,
    background: BackgroundTasks,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Send the 'order_confirmation' WhatsApp template to a customer.
    Can be called from the order management UI after an order is placed.

    Example request body:
    {
        "phone": "919311886444",
        "customer_name": "Ashfaq",
        "order_id": "ORD-1001",
        "amount": "₹999",
        "session_id": 12          ← optional
    }
    """
    # Operator supplies ONLY the order ID — derive the amount and the delivery
    # address for THAT order from the DB, so the address-confirmation message is
    # built from real order data (no manual amount input that leaked into it).
    order_id = (payload.order_id or "").strip()
    row = db.execute(
        text("""
            SELECT o.total_amount,
                   COALESCE(c.name, oc.name) AS cust_name,
                   a.address_line, a.locality, a.landmark, a.city, a.pincode,
                   s.name AS state_name
            FROM orders o
            LEFT JOIN address          a  ON a.address_id  = o.address_id
            LEFT JOIN state            s  ON s.state_id    = a.state_id
            LEFT JOIN customer         c  ON c.customer_id  = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            WHERE o.order_id = :oid LIMIT 1
        """),
        {"oid": order_id},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Order {order_id} not found")

    customer_name = payload.customer_name or row.get("cust_name") or "Customer"
    amount = f"₹{float(row['total_amount']):,.0f}" if row.get("total_amount") else "—"
    address_line = ", ".join(
        str(p).strip() for p in (
            row.get("address_line"), row.get("locality"), row.get("landmark"),
            row.get("city"), row.get("state_name"), row.get("pincode"),
        ) if p and str(p).strip()
    )
    address_body = (
        f"📦 Delivery address on file for order {order_id}:\n{address_line}\n\n"
        "Reply *YES* to confirm, or send your corrected address."
        if address_line
        else f"📦 Order {order_id} confirmed. Please reply with your full delivery address (with pincode)."
    )

    if payload.session_id:
        session = db.execute(
            text("SELECT id FROM chat_sessions WHERE id = :sid"),
            {"sid": payload.session_id},
        ).fetchone()
        if session:
            save_message(
                db, payload.session_id, "system",
                f"[template:order_confirmation] {customer_name} / {order_id} / {amount}",
                meta={"flow": "order_confirmation_template", "order_id": order_id},
            )
            save_message(
                db, payload.session_id, "system", address_body,
                meta={"flow": "address_confirm", "order_id": order_id},
            )

    background.add_task(
        _dispatch_order_confirmation,
        payload.phone, customer_name, order_id, amount, address_body,
    )

    return {"success": True, "phone": payload.phone, "order_id": order_id, "amount": amount}


async def _dispatch_order_confirmation(
    phone: str, customer_name: str, order_id: str, amount: str, address_body: str = ""
) -> None:
    try:
        await send_order_confirmation(
            to=phone, customer_name=customer_name, order_id=order_id, amount=amount,
        )
        logger.info("order_confirmation template sent to %s for %s", phone, order_id)
    except Exception:
        logger.exception("Failed to send order_confirmation template to %s", phone)
    if address_body:
        try:
            from services.whatsapp_service import send_text_message
            await send_text_message(phone, address_body)
        except Exception:
            logger.exception("Failed to send address confirmation to %s", phone)


# ─── AI cost (token spend) ───────────────────────────────────────────────────

_AI_COST_SQL = (
    "SELECT COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.ai_cost') AS DECIMAL(14,6))),0) AS cost, "
    "COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.prompt_tokens') AS UNSIGNED)),0) AS ptok, "
    "COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.completion_tokens') AS UNSIGNED)),0) AS ctok "
    "FROM chat_messages WHERE meta LIKE '%ai_cost%'"
)


@router.get("/{session_id}/ai-cost")
def session_ai_cost(session_id: int, _=Depends(require_user), db: Session = Depends(get_db)):
    r = db.execute(text(_AI_COST_SQL + " AND session_id = :sid"), {"sid": session_id}).mappings().first()
    return {"session_id": session_id, "cost_usd": float(r["cost"] or 0),
            "prompt_tokens": int(r["ptok"] or 0), "completion_tokens": int(r["ctok"] or 0)}


@router.get("/ai-cost/total")
def total_ai_cost(_=Depends(require_user), db: Session = Depends(get_db)):
    r = db.execute(text(_AI_COST_SQL)).mappings().first()
    return {"cost_usd": float(r["cost"] or 0),
            "prompt_tokens": int(r["ptok"] or 0), "completion_tokens": int(r["ctok"] or 0)}


# ─── POST /chat/sessions/{session_id}/resolve ────────────────────────────────

@router.post("/sessions/{session_id}/resolve")
def resolve_session(
    session_id: int,
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    db.execute(
        text("UPDATE chat_sessions SET status = 'resolved', updated_at = :now WHERE id = :sid"),
        {"now": datetime.now(), "sid": session_id},
    )
    db.commit()
    notify_chat_change(session_id, "session")
    return {"success": True, "session_id": session_id, "status": "resolved"}


# ─── GET /chat/conversations/count ───────────────────────────────────────────

@router.get("/session-by-phone")
def session_by_phone(
    _=Depends(require_user),
    phone: str = Query(..., description="Any format; matched on the last 10 digits"),
    db: Session = Depends(get_db),
):
    """Resolve a customer phone number to its chat session.

    Deliberately a single indexed-ish lookup rather than reusing
    /chat/conversations — the peek drawer calls this on click, so it must stay
    cheap and must not drag in that endpoint's correlated customer subqueries.
    """
    local = normalize_local_phone(phone or "")
    if len(local) != 10:
        return {"session": None}

    row = db.execute(
        text("""
            SELECT id, phone_number, wa_contact_name
            FROM chat_sessions
            WHERE RIGHT(REGEXP_REPLACE(COALESCE(phone_number, ''), '[^0-9]', ''), 10) = :phone
            ORDER BY COALESCE(last_message_at, created_at) DESC, id DESC
            LIMIT 1
        """),
        {"phone": local},
    ).mappings().first()

    if not row:
        return {"session": None}
    return {
        "session": {
            "session_id": row["id"],
            "phone_number": row["phone_number"],
            "name": row["wa_contact_name"] or "",
        }
    }


@router.get("/conversations/count")
def count_conversations(
    _=Depends(require_user),
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    q      = "SELECT COUNT(*) FROM chat_sessions"
    params = {}
    if status:
        q += " WHERE status = :status"
        params["status"] = status
    count = db.execute(text(q), params).scalar()
    return {"count": count}


