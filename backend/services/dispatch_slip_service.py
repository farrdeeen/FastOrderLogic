import logging
import os
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import text

from services.chat_media_service import is_public_http_url, media_download_url, media_public_url, save_media_bytes
from services.courier_tracking import tracking_for
from services.chat_service import (
    _wa_message_id,
    get_or_create_session,
    normalize_phone,
    save_message,
    support_wa_line,
)
from services.order_preferences import ensure_order_preference_columns
from services.whatsapp_service import send_document_message, send_image_message, send_text_message

logger = logging.getLogger(__name__)

DISPATCH_WEBSITE = "www.mtm-store.com"
DISPATCH_SELLER_PHONE = "9355754722"
DISPATCH_SELLER_EMAIL = "orders@mtm-store.com"
DISPATCH_SELLER_NAME = os.getenv("DELHIVERY_SELLER_NAME") or "Maseehum Task Manager Pvt. Ltd."
DISPATCH_SELLER_ADDRESS = os.getenv("DELHIVERY_SELLER_ADDRESS") or (
    "722B, 7th Floor, Hemkunt Chambers Nehru Place South Delhi Delhi 110019 India"
)
DISPATCH_LOGO_PATH = Path(__file__).resolve().parents[2] / "frontend/src/assets/logo.png"

def _font(size: int, bold: bool = False):
    candidates = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial Bold.ttf" if bold else "/Library/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _money(value) -> str:
    try:
        return f"Rs. {float(value):,.0f}"
    except Exception:
        return "Rs. -"


def _paste_logo(image: Image.Image, x: int, y: int, max_w: int = 170, max_h: int = 100) -> int:
    try:
        logo = Image.open(DISPATCH_LOGO_PATH).convert("RGBA")
        logo.thumbnail((max_w, max_h))
        image.paste(logo, (x, y), logo)
        return y + logo.height
    except Exception:
        return y


def _draw_centered(draw: ImageDraw.ImageDraw, center_x: int, y: int, text_value: str, font, fill="#111111") -> None:
    bbox = draw.textbbox((0, 0), str(text_value or ""), font=font)
    width = bbox[2] - bbox[0]
    draw.text((center_x - width / 2, y), str(text_value or ""), fill=fill, font=font)


def _format_dispatch_date(value) -> str:
    if hasattr(value, "strftime"):
        return value.strftime("%d %b %Y")
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "")).strftime("%d %b %Y")
        except Exception:
            pass
    return datetime.now().strftime("%d %b %Y")


def _wrap(draw: ImageDraw.ImageDraw, text_value: str, font, width: int) -> list[str]:
    words = str(text_value or "").split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def get_dispatch_pod_data(db, order_id: str) -> Optional[dict]:
    send_whatsapp_expr = (
        "COALESCE(o.send_whatsapp, 1)"
        if ensure_order_preference_columns(db)
        else "1"
    )
    order = db.execute(
        text(f"""
            SELECT
                o.order_id,
                o.created_at,
                o.invoice_number,
                o.payment_type,
                o.payment_status,
                o.total_amount,
                o.awb_number,
                o.courier_partner,
                o.order_status,
                o.channel,
                o.address_id,
                {send_whatsapp_expr} AS send_whatsapp,
                COALESCE(c.name, oc.name) AS customer_name,
                COALESCE(c.mobile, oc.mobile) AS customer_mobile,
                COALESCE(c.email, oc.email) AS customer_email
            FROM orders o
            LEFT JOIN customer c ON c.customer_id = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            WHERE o.order_id = :oid
            LIMIT 1
        """),
        {"oid": order_id},
    ).mappings().first()
    if not order:
        return None

    address = db.execute(
        text("""
            SELECT a.*, s.name AS state_name
            FROM address a
            LEFT JOIN state s ON s.state_id = a.state_id
            WHERE a.address_id = :aid
        """),
        {"aid": order["address_id"]},
    ).mappings().first()

    items = db.execute(
        text("""
            SELECT p.name AS product_name, p.sku_id, oi.quantity, oi.unit_price, oi.total_price
            FROM order_items oi
            LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE oi.order_id = :oid
        """),
        {"oid": order_id},
    ).mappings().all()

    return {
        "order": dict(order),
        "address": dict(address) if address else {},
        "items": [dict(row) for row in items],
    }


def build_dispatch_slip_pdf(db, order_id: str) -> Optional[dict]:
    data = get_dispatch_pod_data(db, order_id)
    if not data:
        return None

    order = data["order"]
    address = data["address"]
    items = data["items"]
    awb = order.get("awb_number") or "To be assigned"
    tracking = tracking_for(order)
    tracking_link = tracking["link"]

    image = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(image)
    title_font = _font(42, bold=True)
    head_font = _font(25, bold=True)
    body_font = _font(23)
    small_font = _font(19)

    x, y = 90, 70
    logo_bottom = _paste_logo(image, x, y)
    _draw_centered(draw, 600, y + 54, DISPATCH_WEBSITE, _font(32, bold=True))
    _draw_centered(draw, 980, y, str(order.get("order_id") or ""), title_font)
    _draw_centered(draw, 980, y + 52, f"Status: {(order.get('payment_status') or '-').upper()}", head_font)
    _draw_centered(draw, 980, y + 84, _format_dispatch_date(order.get("created_at")), small_font, "#333333")
    y = max(logo_bottom + 38, 190)
    draw.line((x, y, 1150, y), fill="#111111", width=3)
    y += 32

    def line(label, value, font=body_font):
        nonlocal y
        draw.text((x, y), f"{label}: ", fill="#111111", font=head_font)
        draw.text((x + 230, y), str(value or "-"), fill="#111111", font=font)
        y += 42

    line("AWB", awb)
    line("Courier", tracking["label"])
    line("Amount", _money(order.get("total_amount")))
    line("Payment", order.get("payment_status"))
    if tracking_link:
        line("Tracking", tracking_link, font=small_font)

    y += 22
    draw.text((x, y), "Ship To", fill="#111111", font=head_font)
    y += 40
    address_parts = [
        order.get("customer_name"),
        order.get("customer_mobile"),
        address.get("address_line"),
        address.get("locality"),
        ", ".join(part for part in [address.get("city"), address.get("state_name"), str(address.get("pincode") or "")] if part),
    ]
    for part in address_parts:
        if not part:
            continue
        for wrapped in _wrap(draw, part, body_font, 980):
            draw.text((x, y), wrapped, fill="#111111", font=body_font)
            y += 34

    y += 28
    draw.text((x, y), "Seller / Return Address", fill="#111111", font=head_font)
    y += 40
    seller_parts = [
        DISPATCH_SELLER_NAME,
        DISPATCH_SELLER_ADDRESS,
        f"Phone: {DISPATCH_SELLER_PHONE}",
        f"Email: {DISPATCH_SELLER_EMAIL}",
    ]
    for part in seller_parts:
        for wrapped in _wrap(draw, part, body_font, 980):
            draw.text((x, y), wrapped, fill="#111111", font=body_font)
            y += 34

    y += 28
    draw.text((x, y), "Items", fill="#111111", font=head_font)
    y += 44
    draw.line((x, y, 1150, y), fill="#888888", width=2)
    y += 18
    for item in items[:12]:
        name = item.get("product_name") or "Product"
        sku = item.get("sku_id") or "-"
        qty = item.get("quantity") or 1
        total = _money(item.get("total_price"))
        for idx, wrapped in enumerate(_wrap(draw, f"{name} | SKU: {sku}", body_font, 760)):
            draw.text((x, y), wrapped, fill="#111111", font=body_font)
            if idx == 0:
                draw.text((920, y), f"x{qty}", fill="#111111", font=body_font)
                draw.text((1010, y), total, fill="#111111", font=body_font)
            y += 34
        y += 12
        if y > 1500:
            draw.text((x, y), "...", fill="#111111", font=body_font)
            break

    draw.line((x, 1600, 1150, 1600), fill="#cccccc", width=2)
    draw.text((x, 1625), f"Generated {datetime.now().strftime('%d %b %Y, %I:%M %p')}", fill="#555555", font=small_font)

    buf = BytesIO()
    image.save(buf, format="PDF", resolution=150)
    filename = f"dispatch-slip-{order_id.replace('/', '-')}.pdf"
    return save_media_bytes(
        buf.getvalue(),
        filename=filename,
        folder=f"dispatch/{order_id.replace('/', '-')}",
        content_type="application/pdf",
    )


async def send_order_dispatch_update(db, order_id: str, session_id: Optional[int] = None) -> dict:
    data = get_dispatch_pod_data(db, order_id)
    if not data:
        return {"success": False, "error": "order_not_found"}

    order = data["order"]
    if str(order.get("send_whatsapp", 1)).strip().lower() in {"0", "false", "no", "off"}:
        return {
            "success": True,
            "order_id": order_id,
            "skipped": True,
            "reason": "whatsapp_disabled_for_order",
            "errors": [],
        }
    # A rejected order must never message the customer, even if send_whatsapp was
    # never cleared (an order rejected before that flag existed, or set directly in
    # the DB). Rejecting is the operator saying "this order is not happening".
    if str(order.get("order_status") or "").strip().upper() == "REJECTED":
        return {
            "success": True,
            "order_id": order_id,
            "skipped": True,
            "reason": "order_rejected",
            "errors": [],
        }

    awb = order.get("awb_number") or ""
    if not awb or awb == "To be assigned":
        return {"success": False, "error": "awb_missing"}

    if session_id:
        session = db.execute(
            text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).mappings().first()
        phone = normalize_phone(session["phone_number"]) if session else ""
    else:
        phone = normalize_phone(order.get("customer_mobile") or "")
        session = None

    if not phone:
        return {"success": False, "error": "phone_missing"}

    chat_session = get_or_create_session(db, phone, order.get("customer_name") or "")
    session_id = session_id or chat_session["id"]
    tracking = tracking_for(order)
    tracking_link = tracking["link"]
    msg = (
        f"Your order {order_id} has been dispatched via {tracking['label']}.\n"
        f"AWB: {awb}\n"
        f"Track here: {tracking_link}"
    )

    result = {"success": True, "order_id": order_id, "tracking_link": tracking_link,
              "courier": tracking["courier"], "courier_label": tracking["label"], "errors": []}

    # Free-form text only reaches a customer who wrote to us in the last 24h. On
    # live, 58 of 60 failed dispatch messages in 90 days were outside it (131047),
    # so a shut window goes out as the order_dispatched template instead. Until
    # Meta approves it, fall through to the old path (which then fails as before).
    from services.payment_receipt_service import whatsapp_window_open
    if not whatsapp_window_open(db, session_id):
        slip = build_dispatch_slip_pdf(db, order_id)
        sent = await _send_dispatch_template(db, phone, {**order, "order_id": order_id}, tracking, awb, slip)
        if sent:
            result.update({"template": DISPATCH_TEMPLATE, "slip_url": (slip or {}).get("public_url")})
            return result

    try:
        wa_resp = await send_text_message(phone, msg, preview_url=True)
        save_message(
            db,
            session_id,
            "system",
            msg,
            wa_message_id=_wa_message_id(wa_resp),
            meta={"flow": "dispatch_tracking", "order_id": order_id, "awb": awb, "tracking_link": tracking_link},
        )
    except Exception as exc:
        logger.error("Dispatch tracking send failed for %s: %s", phone, exc)
        result["errors"].append(f"tracking:{exc}")
        save_message(
            db,
            session_id,
            "system",
            f"[dispatch_tracking_failed] {order_id}: {exc}",
            meta={"flow": "dispatch_tracking_failed", "order_id": order_id, "awb": awb, "error": str(exc)},
        )

    slip = build_dispatch_slip_pdf(db, order_id)
    if not slip:
        result["errors"].append("dispatch_slip_generate_failed")
        return result

    caption = f"Dispatch slip for order {order_id}"
    try:
        if not is_public_http_url(slip["public_url"]):
            raise RuntimeError(
                "Public media URL missing. Set CHAT_MEDIA_PUBLIC_BASE_URL or PUBLIC_BACKEND_URL on the server."
            )
        wa_resp = await send_document_message(phone, slip["public_url"], slip["filename"], caption=caption)
        save_message(
            db,
            session_id,
            "system",
            caption,
            wa_message_id=_wa_message_id(wa_resp),
            meta={
                "flow": "dispatch_slip",
                "order_id": order_id,
                "awb": awb,
                "media_type": "document",
                "mime_type": "application/pdf",
                "media_url": slip["public_url"],
                "download_url": slip["download_url"],
                "file_name": slip["filename"],
                "file_size": slip["size"],
            },
        )
    except Exception as exc:
        logger.error("Dispatch slip send failed for %s: %s", phone, exc)
        result["errors"].append(f"slip:{exc}")
        save_message(
            db,
            session_id,
            "system",
            f"[dispatch_slip_send_failed] {order_id}: {exc}",
            meta={
                "flow": "dispatch_slip_send_failed",
                "order_id": order_id,
                "media_url": slip["public_url"],
                "download_url": slip["download_url"],
                "file_name": slip["filename"],
                "error": str(exc),
            },
        )

    result["slip_url"] = slip["public_url"]
    # The parcel is on its way, so this is the moment the customer will next need
    # help installing it. No review ask here any more: the product review is asked
    # after delivery (services/review_requests.py). Wording is edited in
    # Dashboard → Reviews → Message flow.
    result["support_reply"] = await _send_dispatch_support(db, session_id, phone)
    return result


DISPATCH_TEMPLATE = "order_dispatched"

# UTILITY, en. The slip PDF is the header, so one template carries everything the
# three free-form messages did. Created by scripts/create_review_templates.py.
DISPATCH_TEMPLATE_SPEC = {
    "name": DISPATCH_TEMPLATE,
    "language": "en",
    "category": "UTILITY",
    "header": {"format": "document"},
    "body": (
        "Hello {{1}}, your order {{2}} has been dispatched via {{3}}.\n"
        "AWB number: {{4}}\n"
        "Track your parcel: {{5}}\n\n"
        "Your dispatch slip is attached above."
    ),
    "body_samples": ["Ramesh Kumar", "MTM12345", "Delhivery", "1234567890123",
                     "https://www.delhivery.com/track/package/1234567890123"],
    # Meta refuses wa.me links on buttons (code 100), so support is a call button.
    "buttons": [{"type": "phone_number", "text": "Call Support", "phone_number": "+919355754722"}],
}


async def _send_dispatch_template(db, phone: str, order: dict, tracking: dict, awb: str,
                                  slip: Optional[dict]) -> bool:
    """The approved order_dispatched template, or False when it can't be used yet."""
    from services import whatsapp_templates as wt
    from services.abandoned_cart_poller import build_greeting_name

    if not slip or not is_public_http_url(slip.get("public_url") or ""):
        return False
    try:
        template = next(
            (t for t in await wt.list_templates(approved_only=True) if t.get("name") == DISPATCH_TEMPLATE),
            None,
        )
        if not template:
            return False
        order_id = order.get("order_id") or ""
        await wt.send_to_number(
            db, phone, template,
            {
                "header_media_url": slip["public_url"],
                "header_download_url": slip.get("download_url") or slip["public_url"],
                "header_filename": slip["filename"],
                "body": [build_greeting_name(order.get("customer_name") or ""), order_id,
                         tracking["label"], awb, tracking["link"]],
            },
            contact_name=order.get("customer_name") or "",
            meta_extra={"flow": "dispatch_tracking_template", "order_id": order_id, "awb": awb,
                        "tracking_link": tracking["link"]},
            lead_source="dispatch",
        )
        return True
    except Exception as exc:
        logger.warning("order_dispatched template failed for %s: %s", order.get("order_id"), exc)
        return False


async def _send_dispatch_support(db, session_id: int, phone: str) -> dict:
    """Installation help + RD recharge, in the customer's language. No review ask."""
    from services.review_requests import pick_language, settings

    message = settings(db)["support_hi" if pick_language(db, session_id) == "hi" else "support_en"]
    try:
        wa_resp = await send_text_message(phone, message)
        save_message(db, session_id, "system", message, wa_message_id=_wa_message_id(wa_resp),
                     meta={"flow": "dispatch_support"})
        return {"sent": True}
    except Exception as exc:
        logger.warning("Dispatch support message failed for session %s: %s", session_id, exc)
        return {"sent": False, "reason": str(exc)}


async def _send_saved_reply_by_title(
    db, session_id: int, phone: str, title: str, suffix: str = "",
) -> dict:
    row = db.execute(
        text("""
            SELECT id, title, message, media_url, download_url, relative_path,
                   file_name, mime_type, file_size
            FROM chat_saved_replies
            WHERE is_active = 1 AND LOWER(title) = LOWER(:title)
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
        """),
        {"title": title},
    ).mappings().first()
    if not row:
        logger.info("Saved reply titled %r not found; dispatch review message skipped", title)
        return {"sent": False, "reason": "saved_reply_not_found", "title": title}

    message = (row.get("message") or "").strip()
    if suffix:
        # Skip it when the admin has already pasted the same link into the saved
        # reply — match on the trailing URL, not the whole sentence, since they
        # will have written their own wording around it.
        marker = suffix.rsplit(" ", 1)[-1].strip() or suffix
        if marker not in message:
            message = f"{message}\n\n{suffix}".strip()
    media_url = row.get("media_url") or ""
    relative_path = row.get("relative_path") or ""
    file_name = row.get("file_name") or "saved-reply-photo"
    if relative_path:
        media_url = media_public_url(relative_path)
        download_url = media_download_url(relative_path, file_name)
    else:
        download_url = row.get("download_url") or media_url

    if not message and not media_url:
        return {"sent": False, "reason": "saved_reply_empty", "title": title, "id": row.get("id")}

    meta = {
        "flow": "dispatch_saved_reply",
        "saved_reply_id": row.get("id"),
        "saved_reply_title": row.get("title"),
    }
    display_message = message or f"[image] {file_name}"
    try:
        if media_url:
            if not is_public_http_url(media_url):
                raise RuntimeError(
                    "Public media URL missing for saved reply. Set CHAT_MEDIA_PUBLIC_BASE_URL or PUBLIC_BACKEND_URL."
                )
            wa_resp = await send_image_message(phone, media_url, caption=message[:1024])
            meta.update({
                "media_type": "image",
                "mime_type": row.get("mime_type") or "image/*",
                "media_url": media_url,
                "download_url": download_url,
                "file_name": file_name,
                "file_size": row.get("file_size"),
            })
        else:
            wa_resp = await send_text_message(phone, message)
        save_message(
            db,
            session_id,
            "system",
            display_message,
            wa_message_id=_wa_message_id(wa_resp),
            meta=meta,
        )
        return {"sent": True, "title": title, "id": row.get("id")}
    except Exception as exc:
        logger.exception("Dispatch saved reply %r failed for session %s", title, session_id)
        save_message(
            db,
            session_id,
            "system",
            f"[dispatch_saved_reply_failed] {title}: {exc}",
            meta={
                "flow": "dispatch_saved_reply_failed",
                "saved_reply_id": row.get("id"),
                "saved_reply_title": row.get("title"),
                "error": str(exc),
            },
        )
        return {"sent": False, "reason": str(exc), "title": title, "id": row.get("id")}
