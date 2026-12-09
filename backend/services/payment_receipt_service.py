"""Payment receipt — one image per order, sent to the customer's WhatsApp chat.

Three ways in. Money a human records only ever enters through the accounts
number; money a payment gateway already took records itself.

  • Staff type `Order: X, UTR: Y, Amount: Z, Date: D` into the dashboard chat
    with ACCOUNTS_PHONE. The accountant quote-replies "received" from their
    phone → the amount is added to the order and the receipt goes out.
  • The "Send payment receipt" button in the chat info panel re-sends the
    order's current receipt. It never adds money and refuses an order with no
    payment on record, so nobody can mark an order paid from the chat page.
  • autosend_gateway_receipts() picks up orders the mtm-store / Wix Razorpay
    checkouts stamped with a captured `pay_…` id, which no webhook of ours ever
    sees. Polled from order_notification_poller.

The receipt number is generated once and reused on every re-send; the UNIQUE
index makes a second order with the same number impossible. Every receipt
prints "received so far / balance due", so a part-payment receipt can never
pass as proof of full payment. Layout lives in build_payment_receipt_image().
"""

import logging
import os
import re
import secrets
from datetime import datetime, timedelta
from io import BytesIO
from typing import Optional

from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from services.chat_media_service import is_public_http_url, save_media_bytes
from services.chat_service import _wa_message_id, get_or_create_session, normalize_phone, save_message
from services.dispatch_slip_service import (
    DISPATCH_SELLER_NAME,
    DISPATCH_WEBSITE,
    _draw_centered,
    _font,
    _money,
    _paste_logo,
    _wrap,
    get_dispatch_pod_data,
)
from services.whatsapp_service import send_image_message, send_text_message

logger = logging.getLogger(__name__)

ACCOUNTS_PHONE = normalize_phone(os.getenv("ACCOUNTS_WHATSAPP", "9311886444"))
_RECEIVED = re.compile(r"\b(received|recieved|recd|ok|okay|done|confirm(?:ed)?)\b|✅", re.I)
_FIELD_SPLIT = re.compile(r"\b(order|utr|amount|amt|date)\s*(?:id|no\.?|number)?\s*[:=]\s*", re.I)
_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%d.%m.%Y")
_COLUMNS_READY = False
RECEIPT_THANKS = "Thank you for choosing us. We value your trust and are committed to quality products and excellent service."


def ensure_receipt_columns(db) -> None:
    """Add receipt_number / paid_at / amount_paid to orders once. Both gunicorn
    workers race here; the loser's ALTER fails on the duplicate column and is
    ignored, same as order_preferences.ensure_order_preference_columns."""
    global _COLUMNS_READY
    if _COLUMNS_READY:
        return
    try:
        existing = {row[0] for row in db.execute(text("SHOW COLUMNS FROM orders")).fetchall()}
        adds = []
        if "receipt_number" not in existing:
            adds.append("ADD COLUMN receipt_number VARCHAR(12) NULL UNIQUE")
        if "paid_at" not in existing:
            adds.append("ADD COLUMN paid_at DATETIME NULL")
        if "amount_paid" not in existing:
            adds.append("ADD COLUMN amount_paid DECIMAL(10,2) NOT NULL DEFAULT 0")
        if adds:
            db.execute(text("ALTER TABLE orders " + ", ".join(adds)))
            db.commit()
        _COLUMNS_READY = True
    except Exception as exc:
        db.rollback()
        logger.warning("Receipt columns migration skipped: %s", exc)


def whatsapp_window_open(db, session_id: int, cutoff: Optional[datetime] = None) -> bool:
    """Has the customer messaged us in the last 24 hours?

    Meta accepts a free-form message — which the receipt image is — only inside
    that window. Outside it the send API still answers 200 and the message dies
    minutes later as error 131047, reported on the status webhook and nowhere
    else, so no exception ever tells the caller. Asking first is the only way to
    know: on 2026-09-25 five of six backfilled store/Wix receipts were accepted
    and then silently dropped. Shut window → raise, and let the caller fall back
    to an approved template, which is deliverable at any time.
    """
    row = db.execute(
        text("SELECT 1 FROM chat_messages WHERE session_id = :sid AND sender = 'user' "
             "AND timestamp > :cutoff LIMIT 1"),
        {"sid": session_id, "cutoff": cutoff or (datetime.now() - timedelta(hours=24))},
    ).first()
    return bool(row)


def parse_payment_note(note: str) -> dict:
    """`Order: X, UTR: Y, Amount: Z, Date: D` — labels in any order, separated by
    commas, newlines or plain spaces. Returns order_id / utr / amount / paid_on
    (None where missing or unreadable)."""
    parts = _FIELD_SPLIT.split(note or "")
    fields = {parts[i].lower(): parts[i + 1].strip(" ,;\t\r\n") for i in range(1, len(parts) - 1, 2)}
    amount_text = re.sub(r"[^\d.]", "", fields.get("amount") or fields.get("amt") or "")
    try:
        amount = float(amount_text) if amount_text else None
    except ValueError:
        amount = None
    paid_on = None
    for fmt in _DATE_FORMATS:
        try:
            paid_on = datetime.strptime((fields.get("date") or "").strip(), fmt)
            break
        except ValueError:
            continue
    return {
        "order_id": fields.get("order") or None,
        "utr": fields.get("utr") or None,
        "amount": amount,
        "paid_on": paid_on,
    }


def build_payment_receipt_image(
    order: dict,
    items: list,
    *,
    receipt_number: str,
    this_payment: Optional[float],
    utr: Optional[str],
    total: float,
    received: float,
    paid_at: datetime,
) -> dict:
    """Draw the receipt PNG and save it to chat media. Edit the layout here."""
    balance = max(total - received, 0.0)
    full = balance < 0.5

    image = Image.new("RGB", (1000, 1300), "white")
    draw = ImageDraw.Draw(image)
    title_font = _font(40, bold=True)
    head_font = _font(24, bold=True)
    body_font = _font(24)
    small_font = _font(19)
    x, right = 70, 930

    logo_bottom = _paste_logo(image, x, 60, max_w=190, max_h=90)
    draw.text((x, max(logo_bottom, 150) + 6), DISPATCH_WEBSITE, fill="#333333", font=small_font)
    _draw_centered(draw, 760, 62, "PAYMENT RECEIPT", title_font)
    _draw_centered(draw, 760, 116, receipt_number, head_font, "#087A3E")
    _draw_centered(draw, 760, 152, paid_at.strftime("%d %b %Y"), small_font, "#333333")
    y = 210
    draw.line((x, y, right, y), fill="#111111", width=3)
    y += 30

    def line(label, value, font=body_font, fill="#111111"):
        nonlocal y
        draw.text((x, y), label, fill="#111111", font=head_font)
        draw.text((x + 260, y), str(value or "-"), fill=fill, font=font)
        y += 42

    line("Order", order.get("order_id"))
    line("Customer", order.get("customer_name") or order.get("customer_mobile"))
    line("Mobile", order.get("customer_mobile"))

    y += 10
    draw.text((x, y), "Items", fill="#111111", font=head_font)
    y += 40
    for item in items[:8]:
        name = item.get("product_name") or "Product"
        qty = item.get("quantity") or 1
        for wrapped in _wrap(draw, f"{name}  x{qty}", body_font, 820):
            draw.text((x + 20, y), wrapped, fill="#111111", font=body_font)
            y += 34
    if len(items) > 8:
        draw.text((x + 20, y), f"+{len(items) - 8} more", fill="#555555", font=small_font)
        y += 34

    y += 16
    draw.line((x, y, right, y), fill="#888888", width=2)
    y += 26
    if this_payment is not None:
        line("This payment", _money(this_payment), fill="#087A3E")
    line("UTR", utr or order.get("utr_number"))
    line("Order total", _money(total))
    line("Received", _money(received))
    line("Balance due", _money(balance), fill="#087A3E" if full else "#B42318")

    # Stamp: what the customer can and cannot claim with this piece of paper.
    y += 20
    stamp = "PAID IN FULL" if full else "PART PAYMENT"
    stamp_fill, stamp_bg = ("#087A3E", "#EAF7EF") if full else ("#A84A00", "#FFF7E6")
    draw.rounded_rectangle((x, y, x + 420, y + 78), radius=12, fill=stamp_bg, outline=stamp_fill, width=4)
    _draw_centered(draw, x + 210, y + 16, stamp, _font(36, bold=True), stamp_fill)

    y += 120
    for wrapped in _wrap(draw, RECEIPT_THANKS, body_font, right - x):
        _draw_centered(draw, 500, y, wrapped, body_font, "#333333")
        y += 34
    y += 16
    draw.line((x, y, right, y), fill="#cccccc", width=2)
    draw.text((x, y + 20), DISPATCH_SELLER_NAME, fill="#555555", font=small_font)
    draw.text((x, y + 50), f"Generated {datetime.now().strftime('%d %b %Y, %I:%M %p')}", fill="#555555", font=small_font)
    image = image.crop((0, 0, 1000, min(y + 100, image.height)))

    buf = BytesIO()
    image.save(buf, format="PNG", optimize=True)
    safe_order = str(order.get("order_id") or "").replace("/", "-")
    return save_media_bytes(
        buf.getvalue(),
        filename=f"receipt-{receipt_number}.png",
        folder=f"receipts/{safe_order}",
        content_type="image/png",
    )


async def send_payment_receipt(
    db,
    order_id: str,
    session_id: Optional[int] = None,
    utr: Optional[str] = None,
    amount: Optional[float] = None,
    paid_on: Optional[datetime] = None,
    *,
    strict: bool = True,
    extra_meta: Optional[dict] = None,
) -> dict:
    """Record `amount` (if given) against the order, then send the receipt to
    the customer's chat. With no amount it re-sends the current receipt.

    `strict` refuses an amount over the balance — right for a hand-typed line,
    wrong for a gateway that already took the money (Razorpay passes False).
    A rejected / WhatsApp-off order still gets the money recorded; only the
    send is skipped."""
    data = get_dispatch_pod_data(db, order_id)
    if not data:
        return {"success": False, "error": "order_not_found"}
    order, items = data["order"], data["items"]
    whatsapp_off = str(order.get("send_whatsapp", 1)).strip().lower() in {"0", "false", "no", "off"}
    rejected = str(order.get("order_status") or "").strip().upper() == "REJECTED"

    ensure_receipt_columns(db)
    # Adding money locks the order row until the commit below, so this and a
    # Mac approval (mac_payment_service.approve) serialize: whichever lands
    # second reads the other's amount_paid and refuses, instead of both
    # crediting. A locking read also sees the latest committed row, not the
    # session's older snapshot. SQLite (tests) has no FOR UPDATE.
    lock = " FOR UPDATE" if amount is not None and db.get_bind().dialect.name == "mysql" else ""
    money = db.execute(
        text("SELECT total_amount, amount_paid, payment_status, utr_number, receipt_number, paid_at "
             "FROM orders WHERE order_id = :oid" + lock),
        {"oid": order_id},
    ).mappings().first()
    total = float(money["total_amount"] or 0)
    received = float(money["amount_paid"] or 0)

    if amount is not None:
        if amount <= 0:
            db.rollback()  # release the row lock
            return {"success": False, "error": "amount_invalid"}
        if strict and amount > total - received + 0.5:
            db.rollback()
            return {"success": False, "error": "amount_exceeds_balance", "balance": total - received}
        received += amount
    elif received <= 0:
        if str(money["payment_status"] or "").lower() != "paid":
            return {"success": False, "error": "no_payment_recorded"}
        received = total  # marked paid on the Orders page before this existed

    full = received >= total - 0.5
    paid_at = paid_on or (money["paid_at"] if amount is None else None) or datetime.now()
    receipt_number = money["receipt_number"]
    for _ in range(3):
        receipt_number = receipt_number or f"RC{secrets.token_hex(5).upper()}"
        try:
            db.execute(
                text("""
                    UPDATE orders
                    SET amount_paid = :received,
                        receipt_number = :rc,
                        paid_at = :paid_at,
                        utr_number = COALESCE(:utr, utr_number),
                        payment_status = IF(:full, 'paid', payment_status),
                        payment_type = IF(:full, 'prepaid', payment_type),
                        order_status = IF(:full AND (order_status IS NULL OR UPPER(order_status) IN ('PEND', 'PENDING')),
                                          'APPR', order_status),
                        updated_at = NOW()
                    WHERE order_id = :oid
                """),
                {"received": received, "rc": receipt_number, "paid_at": paid_at, "utr": utr,
                 "full": full, "oid": order_id},
            )
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            receipt_number = None
    else:
        return {"success": False, "error": "receipt_number_collision"}

    try:
        from routes.orders import notify_order_change
        notify_order_change(order_id, "updated")
    except Exception:
        logger.debug("order change notify failed for %s", order_id, exc_info=True)

    if session_id:
        session = db.execute(
            text("SELECT id, phone_number FROM chat_sessions WHERE id = :sid"), {"sid": session_id}
        ).mappings().first()
        phone = normalize_phone(session["phone_number"]) if session else ""
    else:
        phone = normalize_phone(order.get("customer_mobile") or "")
    if not phone:
        return {"success": False, "error": "phone_missing", "receipt_number": receipt_number}
    session_id = session_id or get_or_create_session(db, phone, order.get("customer_name") or "")["id"]

    result = {
        "success": True, "order_id": order_id, "receipt_number": receipt_number,
        "customer_name": order.get("customer_name") or phone, "amount_paid": received,
        "balance": max(total - received, 0.0), "full": full, "errors": [],
    }
    if rejected or whatsapp_off:
        result.update({"skipped": True, "reason": "order_rejected" if rejected else "whatsapp_disabled_for_order"})
        return result
    slip = build_payment_receipt_image(
        order, items, receipt_number=receipt_number, this_payment=amount,
        utr=utr, total=total, received=received, paid_at=paid_at,
    )
    caption = (
        f"Payment of {_money(amount if amount is not None else received)} received for order {order_id}"
        f" — thank you! Receipt no. {receipt_number}."
        + ("" if full else f" Balance due: {_money(total - received)}.")
        + " We will share the tracking details shortly."
    )
    try:
        if not is_public_http_url(slip["public_url"]):
            raise RuntimeError("Public media URL missing. Set CHAT_MEDIA_PUBLIC_BASE_URL or PUBLIC_BACKEND_URL.")
        # ponytail: a shut window costs the customer the receipt image — the
        # caller can only fall back to a text template. Get a payment_received
        # template with an image header approved and the PNG itself can go.
        if not whatsapp_window_open(db, session_id):
            raise RuntimeError(
                "customer's 24-hour WhatsApp window is closed, a receipt image cannot be delivered"
            )
        wa_resp = await send_image_message(phone, slip["public_url"], caption=caption)
        save_message(
            db, session_id, "system", caption, wa_message_id=_wa_message_id(wa_resp),
            meta={
                "flow": "payment_receipt", "order_id": order_id, "receipt_number": receipt_number,
                "media_type": "image", "mime_type": "image/png", "media_url": slip["public_url"],
                "download_url": slip["download_url"], "file_name": slip["filename"], "file_size": slip["size"],
                **(extra_meta or {}),
            },
        )
    except Exception as exc:
        logger.error("Payment receipt send failed for %s: %s", phone, exc)
        result["errors"].append(f"receipt:{exc}")
        save_message(
            db, session_id, "system", f"[payment_receipt_send_failed] {order_id}: {exc}",
            meta={"flow": "payment_receipt_send_failed", "order_id": order_id,
                  "media_url": slip["public_url"], "file_name": slip["filename"], "error": str(exc),
                  **(extra_meta or {})},
        )
    result["slip_url"] = slip["public_url"]
    return result


RECEIPT_AUTOSEND_DAYS = int(os.getenv("RECEIPT_AUTOSEND_DAYS", "2"))


async def autosend_gateway_receipts(db, limit: int = 10) -> int:
    """Receipt the gateway payments no webhook ever tells us about.

    mtm-store and Wix take the money through Razorpay Checkout, not through our
    payment links, so `payment_link.paid` never fires and the webhook in
    routes/razorpay_webhook.py never sees them — verified live: of one week's 29
    captured payments, only the 9 link payments produced a receipt. Their
    Razorpay notes carry no order id either (the store puts `c0`, Wix puts
    `wixOrderId`), and the payment exists before our order row does, so the
    webhook could not resolve them even if it handled the event.

    What both paths DO write is the captured `pay_…` id into orders.utr_number.
    That is proof enough that the gateway took the money, which is the same
    licence the webhook works under — so send the receipt the webhook would have
    sent. Nothing else is trusted: a hand-typed bank UTR still belongs to the
    accountant's quote-reply flow.

    Bounded to RECEIPT_AUTOSEND_DAYS (default 2) so switching this on cannot
    blast receipts at months of historical orders — 130 of them qualify today.
    """
    ensure_receipt_columns(db)
    rows = db.execute(
        text("""
            SELECT order_id, utr_number, total_amount
            FROM orders
            WHERE payment_status = 'paid'
              AND receipt_number IS NULL
              AND COALESCE(amount_paid, 0) = 0
              AND (utr_number LIKE 'pay!_%' ESCAPE '!'
                   -- mtm-store's ICICI PG checkout writes ICICI's numeric txnID
                   -- here and tags payment_type, so the pay_ shape never matches.
                   OR (payment_type = 'icici' AND COALESCE(utr_number, '') <> ''))
              AND send_whatsapp = 1
              AND created_at > :cutoff
            ORDER BY created_at DESC
            LIMIT :lim
        """),
        {"cutoff": datetime.now() - timedelta(days=RECEIPT_AUTOSEND_DAYS), "lim": limit},
    ).mappings().all()

    # The same function the webhook uses, so these orders get the identical
    # treatment: money recorded, receipt image sent, and the order_confirmation
    # template as the fallback when the customer's 24-hour window is shut — which
    # for a store or Wix buyer who never messaged us is the normal case.
    from services.razorpay_confirmation_service import record_confirmed_razorpay_payment

    sent = 0
    for row in rows:
        order_id = row["order_id"]
        try:
            # Both gunicorn workers poll. Writing a receipt number first, onto a
            # row that has none, IS the claim — the loser gets rowcount 0 and
            # skips. send_payment_receipt then reuses the number we just wrote.
            claimed = db.execute(
                text("UPDATE orders SET receipt_number = :rc "
                     "WHERE order_id = :oid AND receipt_number IS NULL"),
                {"rc": f"RC{secrets.token_hex(5).upper()}", "oid": order_id},
            ).rowcount
            db.commit()
            if claimed != 1:
                continue
            # utr_number stays None: it already holds this pay_ id, and passing it
            # back would trip the webhook's "seen this one" guard on every order.
            result = await record_confirmed_razorpay_payment(
                db, order_id, float(row["total_amount"] or 0),
                razorpay_payment_id=row["utr_number"],
            )
            sent += 1
            logger.info("Gateway receipt for %s: %s", order_id, result.get("status"))
        except Exception:
            db.rollback()
            logger.exception("Gateway receipt failed for %s", order_id)
    return sent


def accounts_thread(db) -> tuple:
    """(phone, session_id) to write to the accountant on. Their MD thread in the
    customer app when they are logged in there (no 24h window, nothing dies as
    131047); WhatsApp otherwise. Replies count from either one."""
    mobile = ACCOUNTS_PHONE[-10:]
    try:
        on_app = db.execute(text(
            "SELECT 1 FROM app_devices WHERE mobile = :m AND revoked_at IS NULL LIMIT 1"
        ), {"m": mobile}).first()
    except Exception:  # app tables not created (tests, fresh DB): WhatsApp it is
        db.rollback()
        on_app = None
    if on_app:
        from services.customer_app import session_id_for, thread_phone
        return thread_phone("md", mobile), session_id_for(db, mobile, "md")
    return ACCOUNTS_PHONE, get_or_create_session(db, ACCOUNTS_PHONE, "mTm Accounts")["id"]


def is_accounts_app_thread(phone: str) -> bool:
    return phone == f"md:{ACCOUNTS_PHONE[-10:]}"


async def handle_accounts_message(db, session_id: int, phone: str, text_body: str,
                                  quoted: Optional[dict], reply_to_wa_id: str) -> None:
    """Everything the accounts number can type, from WhatsApp or its MD app
    thread: an admin order, a bill card, a serial entry, or "received"."""
    from services.admin_order_service import is_admin_order, place_admin_order
    if is_admin_order(text_body):
        await _reply_to_accounts(db, session_id, phone, await place_admin_order(db, text_body))
        return
    from services import admin_bill_service
    if await admin_bill_service.handle_text(db, session_id, phone, text_body, reply_to_wa_id):
        return
    from services.admin_serial_service import is_serial_entry, place_serial_entry
    if is_serial_entry(text_body):
        await _reply_to_accounts(db, session_id, phone, place_serial_entry(db, text_body))
        return
    await handle_accounts_reply(db, session_id, phone, text_body, quoted)


async def post_payment_check(db, order_id: str, utr: str, amount: float) -> dict:
    """Put the staff payment line into the accounts chat — the same message a
    staffer would type there — so the accountant can quote-reply "received".
    Called from the order lightbox when staff tick "full amount received"."""
    amount_text = f"{amount:.2f}".rstrip("0").rstrip(".")
    line = f"Order: {order_id}, UTR: {utr}, Amount: {amount_text}, Date: {datetime.now():%d/%m/%Y}"
    phone, session_id = accounts_thread(db)
    message_id = save_message(
        db, session_id, "ai", line,
        meta={"flow": "operator", "operator": True, "payment_check": order_id},
    )
    try:
        wa_resp = await send_text_message(phone, line)
        wa_id = _wa_message_id(wa_resp)
        if not wa_id:
            raise RuntimeError(str((wa_resp or {}).get("error") or wa_resp or "no message id"))
        db.execute(text("UPDATE chat_messages SET wa_message_id = :w, status = 'sent' WHERE id = :m"),
                   {"w": wa_id, "m": message_id})
        db.commit()
        return {"notified": True, "line": line}
    except Exception as exc:
        db.execute(text("UPDATE chat_messages SET status = 'failed' WHERE id = :m"), {"m": message_id})
        db.commit()
        logger.error("Payment check line for %s could not reach accounts: %s", order_id, exc)
        return {"notified": False, "line": line, "error": str(exc)}


async def _reply_to_accounts(db, session_id: int, phone: str, message: str) -> None:
    try:
        wa_resp = await send_text_message(phone, message)
        save_message(db, session_id, "system", message, wa_message_id=_wa_message_id(wa_resp),
                     meta={"flow": "payment_receipt_ack"})
    except Exception:
        logger.exception("Could not answer the accounts number")


async def handle_accounts_reply(db, session_id: int, phone: str, text_body: str, quoted: Optional[dict]) -> None:
    """The accounts number said something. Only a quote-reply that reads
    "received" on one of OUR messages counts; everything else is ignored."""
    if not _RECEIVED.search(text_body or ""):
        return
    if (not quoted or quoted.get("sender") == "user"
            or quoted.get("missing") or quoted.get("matched_approximately")):
        await _reply_to_accounts(db, session_id, phone,
                                 "❌ Reply to the payment message itself (Order / UTR / Amount / Date) to confirm it.")
        return
    fields = parse_payment_note(quoted.get("text") or "")
    if not fields["order_id"] or fields["amount"] is None:
        await _reply_to_accounts(db, session_id, phone,
                                 "❌ Couldn't read the order id / amount. Format: Order: X, UTR: Y, Amount: Z, Date: DD/MM/YYYY")
        return
    result = await send_payment_receipt(
        db, fields["order_id"], utr=fields["utr"], amount=fields["amount"], paid_on=fields["paid_on"],
    )
    if result.get("success") and result.get("skipped"):
        msg = (
            f"⚠️ {_money(fields['amount'])} recorded on {fields['order_id']} "
            f"({'PAID IN FULL' if result['full'] else 'balance ' + _money(result['balance'])}), "
            f"but no receipt sent: {result['reason'].replace('_', ' ')}."
        )
    elif result.get("success"):
        msg = (
            f"✅ {result['receipt_number']} sent to {result['customer_name']} for {fields['order_id']}: "
            f"{_money(fields['amount'])} received, "
            + ("PAID IN FULL." if result["full"] else f"balance {_money(result['balance'])}.")
        )
        if result.get("errors"):
            msg += f"\n⚠️ Recorded, but the WhatsApp send failed: {result['errors'][0]}"
    else:
        detail = result.get("error")
        if detail == "amount_exceeds_balance":
            detail = f"{_money(fields['amount'])} is more than the {_money(result['balance'])} balance"
        msg = f"❌ {fields['order_id']}: {detail}"
    await _reply_to_accounts(db, session_id, phone, msg)
