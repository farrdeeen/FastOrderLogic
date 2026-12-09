"""
services/chat_service.py
────────────────────────
Orchestrates: DB session/message management, AI calls, WhatsApp dispatch.
Order placement delegates entirely to ai_order_service.place_ai_order.

Routing uses LLM-based classify_intent — no hardcoded keyword checks.
"""

import re
import logging
from datetime import datetime
from typing import Optional
import asyncio
import os

from sqlalchemy.orm import Session
from sqlalchemy import text

# Every per-situation instruction this module used to hold as a string literal is
# now an editable block in the Brain Map — see services/core_rules.py. They are
# appended AFTER the whole brain, so hardcoding them meant they quietly outranked
# any rule an admin edited.
from services import core_rules, order_cart
from services.ai_service import (
    classify_intent,
    is_order_management_intent,
    is_product_intent,
    is_service_intent,
    generate_reply,
    get_last_ai_failure_context,
    generate_product_reply,
    extract_order_json,
    strip_order_json,
    analyze_media,
)
from services.whatsapp_service import (
    download_media_bytes,
    get_media_url,
    send_text_message,
    send_order_confirmation,
    send_template_message,
    send_image_message,
)
from services.order_preferences import order_allows_whatsapp
from services.chat_media_service import save_media_bytes
from services.pincode_lookup import backfill_location
from services.payment_service import (
    PaymentLinkError,
    build_payment_qr_url,
    build_payment_template_button_value,
    create_payment_link_details,
)
from services.ai_order_service import (
    place_ai_order,
    build_order_confirmation_message,
)
from services.order_status_service import (
    build_order_facts_for_id,
    build_order_facts_for_phone,
)
from services.vision_service import (
    KIND_DAMAGE,
    KIND_DOCUMENT,
    KIND_PAYMENT,
    as_customer_turn,
)

logger = logging.getLogger(__name__)

_TEMPLATE_ORDER_CONFIRMED = "order_confirmation"
_TEMPLATE_PAYMENT_PENDING = "payment_pending"
# Sentinel the AI appends (per its system prompt) to the order-summary confirmation
# message only — lets us tag that message with flow=order_summary_confirm so a
# customer's "yes/sahi hai" reply goes straight back to the AI to emit the order
# JSON, instead of being misrouted by intent classification (e.g. into order-status).
_ORDER_SUMMARY_MARKER = "<<ORDER_SUMMARY_PENDING>>"
_RAZORPAY_BASE = os.getenv("RAZORPAY_BASE_URL", "https://rzp.io/l")
# Delay (seconds) before sending the pay-link text + QR image, AFTER the order
# confirmation + payment_pending template — avoids bombarding the customer.
_PAYMENT_ASSETS_DELAY = int(os.getenv("PAYMENT_LINK_DELAY_SECONDS", "600"))

# Debounce window (seconds) to batch a customer's rapid consecutive messages so the
# AI reads them together. Tracks the latest wa_message_id per session.
_INBOUND_DEBOUNCE = float(os.getenv("INBOUND_DEBOUNCE_SECONDS", "2"))
_INBOUND_LATEST: dict[int, str] = {}
_QUOTE_APPROX_FALLBACK = os.getenv("WA_QUOTE_APPROX_FALLBACK", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_QUOTE_SHOW_UNRESOLVED = os.getenv("WA_QUOTE_SHOW_UNRESOLVED", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _email_order_bg(order_id: str) -> None:
    """Send the new-order email on a fresh DB session (runs in a worker thread)."""
    from database import SessionLocal
    from services.email_service import send_order_email
    db = SessionLocal()
    try:
        send_order_email(db, order_id)
    finally:
        db.close()


def _emit_typing(session_id: int) -> None:
    """Broadcast an 'AI is typing' hint to the dashboard while the AI composes."""
    try:
        from routes.chat import notify_chat_change
        notify_chat_change(session_id, "ai_typing")
    except Exception:
        pass


def _collect_unanswered_user_text(db: Session, session_id: int) -> str:
    """Concatenate all customer messages received since our last AI/system reply —
    i.e. the current burst — so the AI answers them as one."""
    rows = db.execute(
        text("""
            SELECT message FROM chat_messages
            WHERE session_id = :s AND sender = 'user'
              AND timestamp > COALESCE(
                  (SELECT MAX(timestamp) FROM chat_messages
                   WHERE session_id = :s AND sender IN ('ai','system')), '2000-01-01')
            ORDER BY timestamp ASC
        """),
        {"s": session_id},
    ).fetchall()
    parts = [
        r[0] for r in rows
        if r[0] and not r[0].startswith("[media") and not r[0].startswith("[image")
    ]
    return "\n".join(parts).strip()
# Official support contacts — ALWAYS appended (deterministically, not left to
# the LLM) on every human-handover message: Support menu pick, service
# escalation, and cancel escalation.
# Solvo is our WhatsApp support agent — it holds the device troubleshooting,
# installation and RD-service knowledge, so every support/installation/technical
# turn hands the customer this link. Defaulted in code rather than left to the
# environment: the env var was never set on the server, which meant the link was
# never actually sent. SUPPORT_WA_LINK still overrides it.
_SUPPORT_WA_LINK = os.getenv(
    "SUPPORT_WA_LINK", "https://wa.me/message/YWM7XQZDBAECD1",
).strip()
_SUPPORT_PHONE = os.getenv("SUPPORT_PHONE", "9355754722")
_SUPPORT_LANDLINE = os.getenv("SUPPORT_LANDLINE", "911147186444")


def support_wa_line(language: str = "en") -> str:
    """The one line that hands the customer Solvo, our WhatsApp support agent.

    Single source for every place that offers device support: the service/support
    escalation footer, an installation or driver/RD-service answer, and the review
    message that follows a dispatch slip (see dispatch_slip_service)."""
    if not _SUPPORT_WA_LINK:
        return ""
    hi = (language or "en").lower() != "en"
    return (
        (
            "Device installation ya technical help ke liye hamare support agent Solvo se "
            "WhatsApp par baat karein: "
            if hi
            else "For installation or device troubleshooting, message our support agent Solvo "
            "on WhatsApp: "
        )
        + _SUPPORT_WA_LINK
    )


def _support_footer(language: str, include_wa_link: bool = False) -> str:
    """The fixed contact block every handover message must carry: call number
    and office hours (Mon–Sat, 11:00 AM – 8:00 PM), plus — on a support handover —
    the Solvo WhatsApp line.

    The wording of the opening line is a Brain-Map block (Fixed messages), so the
    hours and phrasing can be changed without a deploy; the numbers stay in the
    server environment."""
    hi = (language or "en").lower() != "en"
    lines = [
        core_rules.text_for("msg_support_footer_hi" if hi else "msg_support_footer_en"),
        f"Phone: {_SUPPORT_LANDLINE} | Mobile: {_SUPPORT_PHONE}",
    ]
    if include_wa_link:
        lines.append(support_wa_line(language))
    # Drop empties so a switched-off message block can't leave a blank first line —
    # the phone numbers must survive whatever the admin does to the wording.
    return "\n".join(line for line in lines if line)
_CHAT_SESSION_COLUMNS_READY = False


def _wa_message_id(response: Optional[dict]) -> Optional[str]:
    try:
        return (response or {}).get("messages", [{}])[0].get("id")
    except (IndexError, AttributeError, TypeError):
        return None


async def _send_text_and_save_ai(
    db: Session,
    session_id: int,
    phone: str,
    message: str,
    *,
    meta: Optional[dict] = None,
    preview_url: bool = False,
    log_label: str = "AI reply",
) -> Optional[str]:
    """Send an AI/operator-system text reply and save the returned WA id.

    Quote resolution depends on outbound `wa_message_id` being present. Older
    paths saved first and sent later, leaving text replies unmatchable when a
    customer quote-replied to them.
    """
    wa_id = None
    meta_payload = dict(meta or {})
    _clean = strip_order_json(message)
    if _clean != message:
        logger.warning("%s: stripped raw order JSON before sending to %s", log_label, phone)
        message = _clean
    if not message:
        return None
    try:
        wa_resp = await send_text_message(phone, message, preview_url=preview_url)
        wa_id = _wa_message_id(wa_resp)
    except Exception as exc:
        logger.error("%s send failed %s: %s", log_label, phone, exc)
        meta_payload["wa_send_status"] = "failed"
        meta_payload["error"] = str(exc)
    save_message(
        db,
        session_id,
        "ai",
        message,
        wa_message_id=wa_id,
        meta=meta_payload or None,
    )
    return wa_id


def parse_amount(amount):
    if not amount:
        return 0.0
    clean = re.sub(r"[^\d.]", "", str(amount))
    try:
        return float(clean)
    except Exception:
        return 0.0


def normalize_local_phone(phone: str) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", str(phone)).lstrip("0")
    if digits.startswith("91") and len(digits) > 10:
        digits = digits[-10:]
    elif len(digits) > 10:
        digits = digits[-10:]
    if len(digits) == 10:
        return digits
    logger.warning("Local phone normalization fallback used: %s", phone)
    return digits


def normalize_phone(phone: str) -> str:
    local_phone = normalize_local_phone(phone)
    if not local_phone:
        return ""
    if len(local_phone) == 10:
        return "91" + local_phone
    return local_phone


def ensure_chat_session_columns(db: Session) -> None:
    global _CHAT_SESSION_COLUMNS_READY
    if _CHAT_SESSION_COLUMNS_READY:
        return
    try:
        rows = db.execute(text("SHOW COLUMNS FROM chat_sessions")).fetchall()
        existing = {row[0] for row in rows}
    except Exception as exc:
        logger.debug("Could not inspect chat_sessions columns: %s", exc)
        existing = set()

    columns = {
        "is_human": "BOOLEAN NOT NULL DEFAULT FALSE",
        "flag": "VARCHAR(20) NULL",
        "preferred_language": "VARCHAR(10) NULL",
        "last_followup_at": "DATETIME NULL",
        # Conversation state — the product the customer is currently discussing, so
        # contextless follow-ups ("photo bhejo", "iska price") stay on-topic.
        "current_product_sku": "VARCHAR(120) NULL",
        "current_product_name": "VARCHAR(255) NULL",
        # Affiliate lead attribution — set when this session was opened by the
        # 'shop_now' affiliate WhatsApp trigger, so the dashboard can tag/filter it.
        "lead_source": "VARCHAR(20) NULL",
        "affiliate_name": "VARCHAR(150) NULL",
        "affiliate_lead_id": "INT NULL",
        # The same attribution for the other inbound lead source: set when a
        # session was opened by sending the shop_now template to an IndiaMART
        # enquiry (services/indiamart_leads.py). lead_source = 'indiamart'.
        "indiamart_lead_id": "BIGINT NULL",
        # Adaptive literacy layer — does this customer prefer numbered options or
        # free typing? Learned from behavior (menu picks / short garbled replies vs
        # fluent multi-word queries). NULL = unknown → treated as 'options' (rural
        # market default). style_score: negative → options, positive → text.
        "interaction_style": "VARCHAR(12) NULL",
        "style_score": "INT NOT NULL DEFAULT 0",
        # The order being built in this chat — see services/order_cart.py.
        "order_cart": "TEXT NULL",
        # Customer chat app (services/customer_app.py): 'wa' for WhatsApp, or
        # 'app_md' / 'app_staff' for the two in-app threads, whose phone_number is
        # 'md:<10 digits>' / 'st:<10 digits>' so no WhatsApp lookup ever hits them.
        "channel": "VARCHAR(10) NOT NULL DEFAULT 'wa'",
        "typing_by": "VARCHAR(10) NULL",
        "typing_until": "DATETIME NULL",
    }
    for name, definition in columns.items():
        if name in existing:
            continue
        try:
            db.execute(text(f"ALTER TABLE chat_sessions ADD COLUMN {name} {definition}"))
            db.commit()
        except Exception as exc:
            logger.debug("Optional chat_sessions migration skipped for %s: %s", name, exc)
            db.rollback()
    _CHAT_SESSION_COLUMNS_READY = True


def _looks_like_greeting(message: str) -> bool:
    compact = re.sub(r"[\s!.?,]+", " ", (message or "").strip().lower()).strip()
    greetings = {
        "hi", "hello", "hey", "hii", "hiii", "namaste", "नमस्ते",
        "good morning", "good afternoon", "good evening", "kaise ho",
    }
    return compact in greetings


def _history_asked_for_order_id(history: list[dict]) -> bool:
    for turn in history[-3:]:
        content = (turn.get("content") or "").lower()
        if "order id" in content or "order id" in content.replace("-", " "):
            return True
    return False


# Phrases the AI uses when it is asking for a specific PERSONAL detail. If the
# last AI message was one of these, the customer's next message is the answer to
# that field (a name/number/address/"haan") — NOT a product request — so we must
# not re-route it to product browse or order status. Note: product-choice
# questions ("kaunsa device?") are deliberately NOT here, so naming a product
# still shows its photo + link.
_PERSONAL_FIELD_MARKERS = (
    "naam kya", "your name", "full name", "naam bata", "naam bataye",
    "mobile number", "mobile kya", "phone number", "contact number",
    "address", "pincode", "pin code", "aapka city", "aapka state",
    "ye sahi hai", "yeh sahi hai", "sahi hai", "confirm", "order summary",
    "house/flat", "email",
    # Quantity question — the answer ("Ek", "1", "do") is an order field, NOT a new
    # product search, so it must route to order collection (not product discovery).
    "kitne pieces", "kitne piece", "kitne pcs", "kitni quantity", "kitne chahiye",
    "kitne units", "how many", "quantity chahiye", "pieces chahiye",
)


def _looks_like_address_block(message: str) -> bool:
    """True when the message is a name/address/mobile block (often pasted at once)
    — must go to order collection, NOT product browse."""
    t = (message or "").lower()
    if not re.search(r"\b\d{6}\b", t):   # needs a 6-digit pincode
        return False
    keys = ("address", "village", "gaon", "post", "district", "tehsil", "pin", "pincode",
            "mohalla", "near", "mobile", "father", "name", "ganj", "pur", "nagar", "colony", "street")
    hits = sum(1 for k in keys if k in t)
    return hits >= 2 or t.count("\n") >= 3


_AFFIRMATIVE = {
    "haan", "han", "ha", "ji", "ji haan", "haan ji", "yes", "y", "ya", "yep", "yeah",
    "ok", "okay", "sahi", "sahi hai", "theek", "thik", "bilkul", "confirm", "correct",
    "right", "हाँ", "हां", "हा", "जी",
    # Common Hinglish/Urdu spellings of "ji/yes" — "Jee", "Jii", "g", "gee", "haan ji".
    "jee", "jii", "jee haan", "jee han", "g", "gee", "g haan", "jee g", "okk", "okey",
}


def _is_affirmative(message: str) -> bool:
    t = re.sub(r"[^a-zऀ-ॿ ]", "", (message or "").lower()).strip()
    if not t:
        return False
    if t in _AFFIRMATIVE:
        return True
    toks = t.split()
    return any(w in toks for w in ("haan", "yes", "confirm", "bilkul", "sahi", "ok", "okay",
                                   "theek", "bhejo", "bhej", "jee", "jii", "ji"))


def _session_has_placed_order(db: Session, session_id: int) -> bool:
    """True if an AI-placed or operator-created order exists for this session."""
    import json as _json
    rows = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id=:s AND sender='system' "
             "ORDER BY timestamp DESC LIMIT 10"),
        {"s": session_id},
    ).fetchall()
    for row in rows:
        if not row[0]:
            continue
        try:
            meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except Exception:
            continue
        flow = (meta.get("flow") or "") if isinstance(meta, dict) else ""
        if flow in ("ai_order_placed", "ai_order_json"):
            return True
    return False


_PAID_STATUSES = ("paid", "success", "accepted")


def _order_is_paid(db: Session, order_id: str) -> bool:
    """True if the order's current payment_status is paid/success/accepted. Used to
    stop payment reminders, the UPI-QR 'bait', and pay-link resends once the customer
    has actually paid (e.g. via the Razorpay button) — sending free-UPI details after
    a paid Razorpay order offends customers who already paid the convenience fee."""
    if not order_id:
        return False
    try:
        st = db.execute(
            text("SELECT LOWER(COALESCE(payment_status, '')) FROM orders WHERE order_id = :oid"),
            {"oid": order_id},
        ).scalar()
        return (st or "") in _PAID_STATUSES
    except Exception as exc:
        logger.debug("_order_is_paid lookup failed for %s: %s", order_id, exc)
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Adaptive interaction style (literacy layer)
# ─────────────────────────────────────────────────────────────────────────────

def _get_interaction_style(db: Session, session_id: int) -> str:
    """'options' | 'text'. Unknown/new customers default to 'options' — the rural
    market norm is selecting, not typing. Flips to 'text' only after consistent
    fluent-typing signals (style_score >= +2)."""
    try:
        row = db.execute(
            text("SELECT interaction_style, style_score FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).first()
    except Exception:
        return "options"
    if row and row[0] in ("options", "text"):
        return row[0]
    return "options"


def _bump_style(db: Session, session_id: int, delta: int) -> None:
    """Move the style score: negative deltas → prefers options, positive → prefers
    typing. Style locks in at |score| >= 2 but keeps adapting (a 'text' user who
    starts sending bare numbers drifts back to menus, and vice versa)."""
    try:
        db.execute(
            text("UPDATE chat_sessions SET style_score = GREATEST(-5, LEAST(5, COALESCE(style_score,0) + :d)), "
                 "interaction_style = CASE "
                 "  WHEN COALESCE(style_score,0) + :d >= 2 THEN 'text' "
                 "  WHEN COALESCE(style_score,0) + :d <= -2 THEN 'options' "
                 "  ELSE interaction_style END "
                 "WHERE id = :sid"),
            {"d": int(delta), "sid": session_id},
        )
        db.commit()
    except Exception as exc:
        logger.debug("style bump failed for %s: %s", session_id, exc)
        db.rollback()


def _fluent_typing(message: str) -> bool:
    """Deterministic fallback signal: ≥4 words with at least two real alphabetic
    words of ≥4 chars reads as comfortable typing ('mujhe mantra mfs110 chahiye');
    a bare number / one-two words does not."""
    words = re.sub(r"[^0-9a-zA-Zऀ-ॿ]+", " ", (message or "")).split()
    alpha = [w for w in words if len(w) >= 4 and not w.isdigit()]
    return len(words) >= 4 and len(alpha) >= 2


def _pending_menu(db: Session, session_id: int) -> Optional[dict]:
    """The menu meta of the LAST ai/system message, if it was a menu. Menu replies
    are only decoded against the immediately-preceding menu — a '2' typed after a
    quantity question is a quantity, never a menu pick."""
    import json as _json
    row = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id = :sid AND sender IN ('ai','system') "
             "ORDER BY timestamp DESC LIMIT 1"),
        {"sid": session_id},
    ).first()
    if not row or not row[0]:
        return None
    try:
        meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except Exception:
        return None
    from services.menu_service import MENU_FLOW
    if isinstance(meta, dict) and meta.get("flow") == MENU_FLOW and meta.get("menu_options"):
        return meta
    return None


def _quoted_menu(db: Session, quoted: Optional[dict]) -> Optional[dict]:
    """The menu meta of the message the customer TAG-REPLIED to, if that message
    was itself a menu. Takes priority over _pending_menu: a customer who scrolls
    back and answers "1" on an older list means option 1 of THAT list, but decoded
    against the newest menu it picks something else entirely (live bug: "1" quoting
    the GPS model list was read as "Place order" on the product menu shown since).
    Only an exact wa_id match counts — the approximate fallback resolves to the
    latest bot message, which is what _pending_menu already covers."""
    import json as _json
    if not quoted or quoted.get("missing") or quoted.get("matched_approximately"):
        return None
    wa_id = (quoted.get("wa_id") or "").strip()
    if not wa_id:
        return None
    row = db.execute(
        text("SELECT meta FROM chat_messages WHERE wa_message_id = :wid AND sender IN ('ai','system') LIMIT 1"),
        {"wid": wa_id},
    ).first()
    if not row or not row[0]:
        return None
    try:
        meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except Exception:
        return None
    from services.menu_service import MENU_FLOW
    if isinstance(meta, dict) and meta.get("flow") == MENU_FLOW and meta.get("menu_options"):
        return meta
    return None


def _template_reply_context(db: Session, session_id: int) -> Optional[str]:
    """If the customer is replying inside a recently-sent template/confirmation
    context, return 'confirmed_dispatch' (order/address confirmation already done →
    reassure that dispatch is coming) or 'payment_pending' (nudge to pay). Returns
    None if the recent context is a normal chat. Scans the last few outbound turns
    because a system note (e.g. payment_received) may sit between the template and
    the customer's reply."""
    import json as _json
    rows = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id=:s AND sender IN ('ai','system') "
             "ORDER BY timestamp DESC LIMIT 5"),
        {"s": session_id},
    ).fetchall()
    for row in rows:
        if not row[0]:
            continue
        try:
            meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except Exception:
            continue
        flow = (meta.get("flow") or "") if isinstance(meta, dict) else ""
        # Only fire "confirmed_dispatch" if an actual order exists in this session
        # (guards against false-triggering during order-detail collection).
        if flow in ("order_confirmation_template", "address_confirm", "payment_received", "payment_receipt", "order_confirmation"):
            if _session_has_placed_order(db, session_id):
                return "confirmed_dispatch"
            return None
        if flow in ("payment_pending_template", "payment_link", "payment_qr"):
            # If that order has SINCE been paid (e.g. via the Razorpay button), do
            # NOT nudge payment — treat it as confirmed and reassure dispatch.
            oid = meta.get("order_id") if isinstance(meta, dict) else None
            if oid and _order_is_paid(db, oid):
                return "confirmed_dispatch"
            return "payment_pending"
        # A fresh product card, model-confirm, or follow-up nudge means the
        # context has moved on — don't lock into a payment/dispatch shortcut.
        if flow in ("product_confirm", "product_confirm_share", "product_image",
                    "order_cta", "ai_followup", "cod_policy", "media_type_request"):
            return None
    return None


_SUPPORT_HINTS = (
    "rd service", "rd serive", "rd registration", "driver", "install", "setup", "set up",
    "activation", "activate", "configure", "configuration", "management client", "how to use",
    "kaise use", "kaise chalau", "kaise install", "not registering", "rd app",
)


def _is_support_query(message: str) -> bool:
    """Driver/RD-service/installation help — the AI should ANSWER from the training
    doc (not show a product card, not escalate)."""
    return any(h in (message or "").lower() for h in _SUPPORT_HINTS)


def _asks_for_media(message: str) -> bool:
    t = (message or "").lower()
    return any(w in t for w in ("photo", "foto", "pic", "image", "picture", "dikha", "dekh", "bhej", "send", "share"))


def _product_already_shared(db: Session, session_id: int, sku: str) -> bool:
    """True if a product card for this SKU was ALREADY shared in this session
    (product_confirm_share). Used to stop the AI re-confirming the same product on
    an affirmative ('Yes') and instead move to order collection."""
    import json as _json
    if not sku:
        return False
    rows = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id=:s AND sender IN ('ai','system') "
             "ORDER BY timestamp DESC LIMIT 15"),
        {"s": session_id},
    ).fetchall()
    for row in rows:
        if not row[0]:
            continue
        try:
            meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except Exception:
            continue
        if isinstance(meta, dict) and meta.get("flow") == "product_confirm_share" and meta.get("sku") == sku:
            return True
    return False


def _addon_suggestion_already_sent(db: Session, session_id: int, sku: str) -> bool:
    """True if the AI has already been told (this session) to mention this SKU's
    variant/combo add-ons — mirrors _product_already_shared so the prompt rule
    ("mention ONCE") isn't left to the LLM's memory alone, which live chats have
    shown to be unreliable (a real session re-asked the same confirm question
    four times in one conversation)."""
    import json as _json
    if not sku:
        return False
    rows = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id=:s AND sender IN ('ai','system') "
             "ORDER BY timestamp DESC LIMIT 30"),
        {"s": session_id},
    ).fetchall()
    for row in rows:
        if not row[0]:
            continue
        try:
            meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except Exception:
            continue
        if isinstance(meta, dict) and meta.get("flow") == "addon_suggested" and meta.get("sku") == sku:
            return True
    return False


# Order-cancellation requests — the AI must NOT try to handle these itself (it has
# no cancel flow and just loops order-status). Escalate to a human immediately.
_CANCEL_HINTS = (
    "cancel my order", "cancel order", "cancel the order", "order cancel",
    "order cancel kar", "order cancel kr", "cancel kar do", "cancel kardo",
    "cancel krdo", "cancel kr do", "mera order cancel", "order cancel krna",
    "cancel my purchase", "want to cancel", "i want to cancel", "please cancel",
    "rad kar", "raddha kar", "order radd", "order wapas", "return my order",
)


def _is_cancel_request(message: str) -> bool:
    """True when the customer is asking to cancel an order. Routed to a human —
    the AI has no cancellation flow and otherwise just loops order status."""
    return any(h in (message or "").lower() for h in _CANCEL_HINTS)


def _not_cancellable_reason(db: Session, order_id: str) -> str:
    """"" when the bot may cancel this order itself, else why not. Only unpaid,
    unshipped, uninvoiced, live orders — a paid one needs a refund and a shipped
    one needs the courier stopped, so those stay with a human."""
    row = db.execute(
        text("SELECT order_status, payment_status, awb_number, invoice_number "
             "FROM orders WHERE order_id = :o"),
        {"o": order_id},
    ).mappings().first()
    if not row:
        return "not found"
    if (row["order_status"] or "").upper() in ("REJECTED", "REJ", "CANCELLED", "CANCELED"):
        return "already cancelled"
    if (row["payment_status"] or "").lower() in ("paid", "cancelled"):
        return "paid"
    if (row["awb_number"] or "").strip() not in ("", "To be assigned"):
        return "shipped"
    if (row["invoice_number"] or "").strip().upper() not in ("", "NA"):
        return "invoiced"
    return ""


def _cancellable_orders(db: Session, phone: str) -> list[dict]:
    from services.customer_rag import unpaid_orders
    return [o for o in unpaid_orders(db, phone) if not _not_cancellable_reason(db, o["order_id"])]


def _last_ai_meta(db: Session, session_id: int) -> dict:
    import json as _json
    row = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id = :s AND sender = 'ai' "
             "ORDER BY id DESC LIMIT 1"),
        {"s": session_id},
    ).first()
    try:
        meta = _json.loads(row[0]) if row and isinstance(row[0], str) else (row[0] if row else None)
    except Exception:
        meta = None
    return meta if isinstance(meta, dict) else {}


def _cancel_order_from_chat(db: Session, order_id: str, customer_text: str) -> bool:
    """Cancel exactly like the lightbox Reject button (routes/orders.reject_order:
    REJECTED, payment cancelled, invoice NA, WhatsApp muted, offline value zeroed)
    and note on the order that the customer cancelled it in chat. Re-checks the
    order first — the ask and the yes are two messages apart."""
    if _not_cancellable_reason(db, order_id):
        return False
    from routes.orders import reject_order, notify_order_change  # lazy: routes.orders imports this module
    try:
        reject_order(order_id, db)
    except Exception as exc:
        logger.error("chat cancel of %s failed: %s", order_id, exc)
        return False
    note = (f"Cancelled by customer on WhatsApp {datetime.now():%d %b %Y %H:%M}: "
            f"\"{(customer_text or '').strip()[:80]}\"")
    db.execute(
        text("UPDATE orders SET remarks = LEFT(TRIM(CONCAT_WS(' | ', NULLIF(remarks, ''), :n)), 255) "
             "WHERE order_id = :o"),
        {"n": note, "o": order_id},
    )
    db.commit()
    notify_order_change(order_id, "updated")
    return True


_MEDIA_UNREADABLE_EN = (
    "Thanks for sharing! 🙏 I couldn't make that out clearly. "
    "Please TYPE your question or concern in a message and I'll help you right away."
)
_MEDIA_UNREADABLE_HI = (
    "Share karne ke liye dhanyavaad! 🙏 Ye mujhe theek se samajh nahi aaya. "
    "Kripya apni baat ya sawaal TYPE karke bhej dein, main turant aapki madad karungi."
)
_PAYMENT_PROOF_ACK = (
    "Payment screenshot ke liye dhanyavaad 🙏 Hamari team ise verify karke "
    "aapko jaldi confirm karegi. Confirm hote hi order dispatch ho jayega."
)


def _media_type_request(language: str, media_kind: str = "file") -> str:
    """Ask the customer to TYPE their concern, in the chat's language.

    This is now the LAST resort, not the standard answer to a picture: photos are
    read by vision_service and handled like a typed message. It still fires for
    audio/video, for an unreadable image, and whenever image reading is down."""
    block = ("msg_media_unreadable_en" if (language or "en").lower() == "en"
             else "msg_media_unreadable_hi")
    fallback = _MEDIA_UNREADABLE_EN if block.endswith("_en") else _MEDIA_UNREADABLE_HI
    return core_rules.text_for(block) or fallback


# COD / cancel / payment-method / refund — about an existing order, never a
# product browse. Used to keep the product-card path from firing on "COD available?".
_NON_PRODUCT_QUERY_WORDS = (
    "cod", "cash on delivery", "cash on delivary", "cancel", "refund",
    "emi", "credit card", "debit card", "wallet", "net banking",
    "payment kaise", "payment kese", "kaise pay", "kese pay", "how to pay",
)


def _is_non_product_query(message: str) -> bool:
    t = (message or "").lower()
    return any(w in t for w in _NON_PRODUCT_QUERY_WORDS)


def _pending_product_confirm(db: Session, session_id: int) -> Optional[dict]:
    """If the last AI message asked the customer to confirm a model, return its sku/name."""
    import json as _json
    row = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id = :sid AND sender IN ('ai','system') ORDER BY timestamp DESC LIMIT 1"),
        {"sid": session_id},
    ).first()
    if not row or not row[0]:
        return None
    try:
        meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except Exception:
        return None
    if isinstance(meta, dict) and meta.get("flow") == "product_confirm" and meta.get("sku"):
        return {"sku": meta.get("sku"), "product": meta.get("product", "")}
    return None


def _pending_order_summary_confirm(db: Session, session_id: int) -> bool:
    """True if the last AI/system message was the order-summary confirmation the
    AI shows just before placing the order (flow=order_summary_confirm, tagged via
    _ORDER_SUMMARY_MARKER). Used so a customer's "yes/sahi hai" reply goes straight
    back to the AI to emit the order JSON, instead of being misrouted by intent
    classification into order-status/order-dispatch lookups."""
    import json as _json
    row = db.execute(
        text("SELECT meta FROM chat_messages WHERE session_id = :sid AND sender IN ('ai','system') "
             "ORDER BY timestamp DESC LIMIT 1"),
        {"sid": session_id},
    ).first()
    if not row or not row[0]:
        return False
    try:
        meta = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except Exception:
        return False
    # The cart summary is shown as a menu (flow="menu"), so it is recognised by its id.
    return isinstance(meta, dict) and (meta.get("flow") == "order_summary_confirm"
                                       or meta.get("menu_id") == "order_confirm")


def _set_current_product(db: Session, session_id: int, sku: str, name: str) -> None:
    """Remember the product the customer is discussing (conversation state)."""
    sku = (sku or "").strip()
    if not sku:
        return
    try:
        db.execute(
            text("UPDATE chat_sessions SET current_product_sku = :s, current_product_name = :n "
                 "WHERE id = :sid"),
            {"s": sku[:120], "n": (name or "")[:255], "sid": session_id},
        )
        db.commit()
    except Exception as exc:
        logger.debug("set_current_product failed for %s: %s", session_id, exc)
        db.rollback()


def _get_current_product(db: Session, session_id: int) -> Optional[dict]:
    """The product currently in context for this session, or None."""
    try:
        row = db.execute(
            text("SELECT current_product_sku, current_product_name FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).first()
    except Exception:
        return None
    if row and row[0]:
        return {"sku": row[0], "name": row[1] or ""}
    return None


def _awaiting_personal_field(history: list[dict]) -> bool:
    """True when the last substantive AI turn asked for a personal order field."""
    for turn in reversed(history):
        if turn.get("role") != "assistant":
            continue
        content = (turn.get("content") or "").strip().lower()
        if not content:
            continue
        # Skip image stubs and product cards — they are not field prompts.
        if content.startswith("[image]") or "product photo" in content or "🔗" in content:
            return False
        return any(marker in content for marker in _PERSONAL_FIELD_MARKERS)
    return False


# Interrogatives across the languages customers actually write in (Hinglish first,
# since that's the bulk of it). Used to make sure a QUESTION never gets treated as
# a plain order-field answer.
_QUESTION_MARKERS = (
    "kya", "kyu", "kyun", "kaise", "kese", "kaisa", "kaisi", "kitna", "kitni", "kitne",
    "kaun", "kon", "konsa", "kaunsa", "kab", "kahan", "kahaan",
    "sakta", "sakti", "sakte", "hai kya", "ya nahi", "ya nhi",
    "what", "which", "when", "where", "why", "how", "does", "do you", "can it",
    "can i", "is it", "are they", "will it", "compatible", "support",
)

# Hinglish asks a yes/no question by ending on a future-tense verb, usually with no
# question mark at all: "Union bank me kaam karega", "ye Bihar me chalega",
# "kitne din lagega", "warranty milegi". A word list can't keep up with the verbs,
# so match the -ega/-egi/-enge/-oga ending itself. Written as its own rule because
# it is the single most common question form in these chats.
_HINGLISH_Q_VERB_RE = re.compile(r"\b[a-z]{2,}(ega|egi|enge|ogi|oge)\b")


def _looks_like_question(message: str) -> bool:
    """Is the customer ASKING something (as opposed to just answering a field)?

    A message can do both — "Noida 201301, aur iski warranty kitni hai?" answers
    the pincode AND asks about warranty. Treating that as a pure field answer would
    drop the knowledge layer and leave the question unanswered, so anything that
    looks like a question keeps its retrieval."""
    text_value = (message or "").strip().lower()
    if not text_value:
        return False
    if "?" in text_value or "？" in text_value:
        return True
    if _HINGLISH_Q_VERB_RE.search(text_value):
        return True
    words = set(re.sub(r"[^0-9a-zऀ-ॿ ]+", " ", text_value).split())
    return any(
        (marker in words) if " " not in marker else (marker in text_value)
        for marker in _QUESTION_MARKERS
    )


def _extract_order_id_candidate(message: str, history: list[dict]) -> Optional[str]:
    match = re.search(
        r"\b(\d{5}#\d{5}|WIX#\d+|ORD-\d+|AI-\d{5})\b",
        message or "",
        re.IGNORECASE,
    )
    if match:
        return match.group(1)
    if _history_asked_for_order_id(history):
        raw_match = re.search(r"\b(\d{4,8})\b", message or "")
        if raw_match:
            return raw_match.group(1)
    return None


def _infer_language(message: str, fallback: str = "en") -> str:
    """The chat language. Delegates to services/language.py, which owns BOTH the
    script table and the display names — keeping them in one place is what stops
    a detected language from having no name and silently becoming English."""
    from services.language import detect
    return detect(message, fallback=fallback)


def _log_ai_failure(db: Session, session_id: int, reason: str, extra: Optional[dict] = None) -> None:
    """Record a non-fatal AI issue (e.g. a photo that couldn't be shared) as an
    internal system note so it surfaces in the dashboard 'AI Failures' tab for
    later review. NOT sent to the customer — no silent failing."""
    meta = {"flow": "ai_failure", "ai_failure": True, "error_response": reason[:1000]}
    if extra:
        meta.update(extra)
    try:
        save_message(db, session_id, "system", f"[ai_failure] {reason[:180]}", meta=meta)
    except Exception as exc:
        logger.debug("could not log ai_failure for %s: %s", session_id, exc)


def _wholesale_handover_notice(db: Session, session_id: int, sku: str, qty: int,
                               reason: str) -> None:
    """Tell the watching admin — and only the admin — that this chat is now being
    answered by the Wholesale Agent.

    Saved as a `system` message, which is never delivered to WhatsApp (only
    `_send_text_and_save_ai` sends), so the customer never learns they were routed
    or that bulk pricing exists for them.

    Posted once per (session, product): re-announcing it on every haggle would
    bury the conversation an operator is trying to read."""
    try:
        from services import wholesale_agent as wsa
        already = db.execute(
            text("""SELECT 1 FROM chat_messages
                    WHERE session_id = :sid AND sender = 'system'
                      AND message LIKE :marker LIMIT 1"""),
            {"sid": session_id, "marker": f"%[wholesale] {sku}%"},
        ).first()
        if already:
            return
        why = wsa.REASON_TEXT.get(reason, reason or "bulk enquiry")
        save_message(
            db, session_id, "system",
            f"[wholesale] {sku} — chat forwarded to the Wholesale Agent ({why}, {qty} pcs). "
            "Pricing is now quoted from the wholesale price book.",
            meta={"flow": "wholesale_handover", "level": "warning", "admin_only": True,
                  "sku": sku, "qty": qty, "reason": reason},
        )
    except Exception as exc:
        logger.debug("wholesale handover notice failed for %s: %s", session_id, exc)


_BULK_HANDOVER_EN = (
    "Thank you for the bulk enquiry! 🙏 For {qty} pieces of {product} our wholesale team "
    "handles the pricing personally. I've passed this chat to them and they will get back "
    "to you here shortly with their best offer."
)
_BULK_HANDOVER_HI = (
    "Bulk enquiry ke liye dhanyavaad! 🙏 {product} ke {qty} pieces ke liye pricing hamari "
    "wholesale team khud handle karti hai. Maine ye chat unhe forward kar di hai — wo jaldi "
    "yahin aapko apna best rate bhejenge."
)


def _bulk_handover_message(language: str, qty: int, product: str) -> str:
    """What the customer is told when a bulk enquiry goes to the sales team.

    Fixed text, not an AI-composed reply, on purpose: this fires precisely because
    there is no wholesale price to quote, and a composed reply is exactly where an
    invented rate would appear."""
    english = (language or "en").lower() == "en"
    block = "msg_bulk_handover_en" if english else "msg_bulk_handover_hi"
    fallback = _BULK_HANDOVER_EN if english else _BULK_HANDOVER_HI
    subs = {"qty": qty, "product": product or "this product"}
    text_value = core_rules.text_for(block, **subs)
    if not text_value:
        text_value = fallback.format(**subs)
    return f"{text_value}\n\n{_support_footer(language)}"


def _bulk_no_pricebook_notice(db: Session, session_id: int, sku: str, qty: int) -> None:
    """Tell the watching admin why this chat stopped selling — and that a price
    slab is missing. Saved as a `system` message, so it never reaches WhatsApp.

    Deliberately separate from _wholesale_handover_notice: that one says pricing
    is now quoted from the wholesale price book, which is the opposite of what
    happened here. Posted once per (session, product), same as that one."""
    try:
        already = db.execute(
            text("""SELECT 1 FROM chat_messages
                    WHERE session_id = :sid AND sender = 'system'
                      AND message LIKE :marker LIMIT 1"""),
            {"sid": session_id, "marker": f"%[bulk-no-price] {sku}%"},
        ).first()
        if already:
            return
        save_message(
            db, session_id, "system",
            f"[bulk-no-price] {sku} — customer asked for {qty} pcs, but this product has NO "
            "row in wholesale_price, so the Wholesale Agent cannot negotiate. Chat handed to "
            "the sales team. Add a price slab (Dashboard → Wholesale Pricing) to let the agent "
            "handle this product automatically.",
            meta={"flow": "wholesale_no_pricebook", "level": "warning", "admin_only": True,
                  "sku": sku, "qty": qty},
        )
    except Exception as exc:
        logger.debug("bulk no-pricebook notice failed for %s: %s", session_id, exc)


def _mark_session_urgent_for_human(db: Session, session_id: int) -> None:
    ensure_chat_session_columns(db)
    db.execute(
        text("""
            UPDATE chat_sessions
            SET flag = 'urgent', is_human = TRUE, updated_at = :now
            WHERE id = :sid
        """),
        {"sid": session_id, "now": datetime.now()},
    )
    db.commit()


def _flag_session_for_review(db: Session, session_id: int, reply_text: str, reason: str) -> None:
    """Flag a session for a human to look at, WITHOUT silencing the bot — unlike
    _mark_session_urgent_for_human, this never sets is_human, so the AI keeps
    replying normally. Used by the policy-compliance safety net: a reply that
    looks like it may contradict policy gets flagged for review, but the
    customer still gets a live, un-blocked reply."""
    ensure_chat_session_columns(db)
    try:
        db.execute(
            text("""
                UPDATE chat_sessions
                SET flag = 'flagged', updated_at = :now
                WHERE id = :sid AND (flag IS NULL OR flag = '')
            """),
            {"sid": session_id, "now": datetime.now()},
        )
        db.commit()
    except Exception as exc:
        logger.debug("could not flag session %s for review: %s", session_id, exc)
        db.rollback()
    _log_ai_failure(
        db, session_id,
        f"Policy compliance check flagged a reply for review ({reason})",
        extra={"policy_check": True, "flagged_reply": reply_text[:500]},
    )


# Order fields the customer can actually answer, in the order we'd ask for them,
# with the plain wording used when we have to ask again.
_ORDER_FIELD_PROMPTS = [
    ("name", "poora naam"),
    ("mobile", "mobile number"),
    ("address", "poora address (ghar/flat, street)"),
    ("city", "city"),
    ("state", "state"),
    ("pincode", "pincode"),
]
_ORDER_DRAFT_MAX_AGE_MIN = 90


def _merge_order_draft(db: Session, session_id: int, order_data: dict) -> list[str]:
    """Fill blanks in a fresh order JSON from the last FAILED attempt in this chat.

    The LLM regenerates the whole JSON every turn from the conversation, so a
    rejected attempt often comes back missing fields it previously had right — the
    customer then gets asked for the same thing twice and the order stalls. The
    last attempt's values are ground truth for anything the new JSON left blank;
    non-empty new values always win (the customer may be correcting something).

    Only merges recent drafts, so a chat that moves on to a different order days
    later can't inherit stale details. Returns the field names it restored."""
    import json as _json
    try:
        row = db.execute(
            text("""
                SELECT meta FROM chat_messages
                WHERE session_id = :sid
                  AND JSON_UNQUOTE(JSON_EXTRACT(meta, '$.flow')) = 'ai_order_json'
                  AND JSON_EXTRACT(meta, '$.order_success') = false
                  AND timestamp >= NOW() - INTERVAL :mins MINUTE
                ORDER BY timestamp DESC
                LIMIT 1
            """),
            {"sid": session_id, "mins": _ORDER_DRAFT_MAX_AGE_MIN},
        ).scalar()
        draft = (_json.loads(row) if isinstance(row, str) else (row or {})).get("order_data") or {}
    except Exception as exc:
        logger.debug("order draft merge skipped for session %s: %s", session_id, exc)
        return []

    if not isinstance(draft, dict):
        return []
    # Same product only — a draft for a different SKU is a different order.
    if draft.get("sku") and order_data.get("sku") and draft["sku"] != order_data["sku"]:
        return []

    restored = []
    for field, _label in _ORDER_FIELD_PROMPTS + [("email", "email")]:
        if str(order_data.get(field) or "").strip():
            continue
        value = str(draft.get(field) or "").strip()
        if value:
            order_data[field] = value
            restored.append(field)
    if restored:
        logger.info("AI order: restored %s from the previous attempt (session %s)",
                    ", ".join(restored), session_id)
    return restored


def _norm_sku(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _unpaid_item_match(unpaid: list[dict], sku: str, message: str) -> Optional[dict]:
    """The customer's own unpaid order that ALREADY contains the product now being
    discussed — or None.

    Matched two ways, both exact rather than fuzzy: the SKU the session is locked
    onto (chat_sessions.current_sku, which is products.sku_id — the same value the
    unpaid rows carry), and any unpaid SKU literally present in what the customer
    just typed. Nothing is inferred from product NAMES: the similarity search that
    resolves a name always returns its closest match, so it would eventually match
    everything — the same trap that silently switched products mid-negotiation in
    wholesale_agent. A false positive here refuses a genuine sale.

    Only orders inside the re-order block window count, the SAME window
    ai_order_service uses to refuse a duplicate. If they disagreed, an abandoned
    order from months ago would have Aria refusing to sell while place_ai_order
    happily created the order the moment the model pushed the JSON through.

    Returns {"order_id", "total", "item"} for the matched line."""
    if not unpaid:
        return None
    from services.ai_order_service import _unpaid_dedup_days
    cutoff_days = _unpaid_dedup_days()
    want = _norm_sku(sku)
    typed = _norm_sku(message)
    now = datetime.now()
    for order in unpaid:
        placed = order.get("created_at")
        if placed and cutoff_days and (now - placed).days > cutoff_days:
            continue
        for item in order.get("items") or []:
            item_sku = _norm_sku(item.get("sku"))
            if not item_sku:
                continue
            if (want and item_sku == want) or (len(item_sku) >= 4 and item_sku in typed):
                return {"order_id": order["order_id"], "total": order.get("total") or 0,
                        "item": item}
    return None


async def _unpaid_same_item_context(db: Session, phone: str, hit: dict) -> str:
    """FACTS about the already-ordered-but-unpaid item + the rule for what to do
    about it. The pay link is fetched (reusing the order's existing Razorpay link
    when there is one) so the reply can actually close the loop instead of telling
    the customer to look for an older message."""
    item = hit["item"]
    amount = float(hit.get("total") or 0)
    fact = (
        f"ALREADY ORDERED — NOT PAID: {item['qty']}× {item['name']}"
        + (f" (SKU {item['sku']})" if item.get("sku") else "")
        + f" is on the customer's order {hit['order_id']}"
        + (f", total ₹{amount:,.0f}" if amount else "")
        + ", which is placed and waiting only for payment."
    )
    try:
        details = await create_payment_link_details(
            hit["order_id"], amount, "", phone,
        )
        pay_url = (details or {}).get("short_url") or ""
        if pay_url:
            fact += f" Payment link for this order: {pay_url}"
    except Exception as exc:
        logger.warning("unpaid-item pay link unavailable for %s: %s", hit["order_id"], exc)
    rule = core_rules.text_for("cm_unpaid_same_item")
    return f"{fact}\n{rule}" if rule else fact


def _order_attempt_fact(db: Session, session_id: int) -> str:
    """Ground truth about whether this chat has actually produced an order.

    Only emitted once an attempt has been made, so ordinary browsing chats carry
    no extra context. Reading the last attempt (not just any success) is what
    matters: after a rejection the model must not keep the earlier optimism."""
    try:
        row = db.execute(
            text("""
                SELECT JSON_EXTRACT(meta, '$.order_success') AS ok,
                       JSON_UNQUOTE(JSON_EXTRACT(meta, '$.created_order_id')) AS oid
                FROM chat_messages
                WHERE session_id = :sid
                  AND JSON_UNQUOTE(JSON_EXTRACT(meta, '$.flow')) = 'ai_order_json'
                ORDER BY timestamp DESC
                LIMIT 1
            """),
            {"sid": session_id},
        ).mappings().first()
    except Exception as exc:
        logger.debug("order attempt fact skipped for session %s: %s", session_id, exc)
        return ""
    if not row:
        return ""

    succeeded = str(row["ok"]).strip().lower() in ("true", "1")
    order_id = (row["oid"] or "").strip()
    if succeeded and order_id and order_id.lower() != "null":
        return (f"ORDER ATTEMPT (ground truth): order {order_id} WAS created in this chat. "
                "Refer to it by that ID; do not offer to place it again.")
    return (
        "ORDER ATTEMPT (ground truth): the last attempt to place this order FAILED and NO order "
        "exists yet. You must NOT say the order is placed, confirmed, or done, and must not "
        "promise delivery timelines for it. Collect whatever detail is still missing and let the "
        "system place it — only the JSON block creates an order."
    )


# How many times we'll ask the customer to fix the same order before handing over.
# Asking is always tried first, but an unanswerable loop is worse than a handover.
_MAX_ORDER_ASKS = 2


def _recent_order_asks(db: Session, session_id: int) -> int:
    """How many recoverable order-failure asks this chat has already sent."""
    try:
        return int(db.execute(
            text("""
                SELECT COUNT(*) FROM chat_messages
                WHERE session_id = :sid
                  AND JSON_EXTRACT(meta, '$.recoverable') = true
                  AND timestamp >= NOW() - INTERVAL :mins MINUTE
            """),
            {"sid": session_id, "mins": _ORDER_DRAFT_MAX_AGE_MIN},
        ).scalar() or 0)
    except Exception as exc:
        logger.debug("order-ask count failed for session %s: %s", session_id, exc)
        return 0


def _recoverable_order_ask(error_message: str, order_data: dict) -> str:
    """A question the CUSTOMER can answer to rescue a failed order, or "" when the
    failure is ours to fix.

    Escalating to a human is the last resort, not the first: most order failures
    are one detail the customer can supply in five seconds. The raw validator
    message used to go straight to WhatsApp — English field names, no request, and
    it read like the order had died ("Kya hua sir" was the customer's next line).
    Only a failure the customer genuinely cannot resolve (misconfigured price, a
    half-written order row) returns "" and hands over."""
    msg = (error_message or "").strip()
    low = msg.lower()
    name = str(order_data.get("name") or "").strip().split(" ")[0]
    greeting = f"{name}, b" if name else "B"

    if low.startswith("missing required order fields"):
        missing = {f.strip().lower() for f in msg.split(":", 1)[-1].split(",") if f.strip()}
        labels = [label for field, label in _ORDER_FIELD_PROMPTS if field in missing]
        if not labels:
            return ""
        if len(labels) == 1:
            return (f"{greeting}as ek cheez reh gayi — aapka {labels[0]} bata dijiye, "
                    f"main order turant place kar deta hoon 🙏")
        listed = ", ".join(labels[:-1]) + f" aur {labels[-1]}"
        return (f"{greeting}as {listed} reh gaya hai — ye bata dijiye, "
                f"main order turant place kar deta hoon 🙏")

    if low.startswith("invalid mobile number"):
        return (f"{greeting}as mobile number confirm kar dijiye — 10 digit ka number bhej dein, "
                f"main order place kar deta hoon 🙏")

    if low.startswith("invalid pincode"):
        return (f"{greeting}as pincode confirm kar dijiye — 6 digit ka pincode bhej dein, "
                f"main order turant place kar deta hoon 🙏")

    # The SKU is ours, never the customer's — but the MODEL name is something they
    # can confirm, and that re-resolves the product. Worth one ask before a human.
    if "not found" in low and "sku" in low:
        return ("Ek baar model ka naam confirm kar dijiye (jaise Mantra MFS110) — "
                "main wahi item order me laga deta hoon 🙏")

    return ""     # price misconfigured / DB write failed — not the customer's to fix


def _missing_field_ask(error_message: str, order_data: dict) -> str:
    """Back-compat alias for _recoverable_order_ask()."""
    return _recoverable_order_ask(error_message, order_data)


def _run_policy_check_bg(session_id: int, reply_text: str, reason: str) -> None:
    """Fire-and-forget: re-check an already-sent reply for a policy violation on a
    fresh DB session (the request session may already be closed by the time this
    runs). Never raises — a failed check is silently skipped, never surfaced to
    the customer and never delays/blocks the reply that already went out."""
    from database import SessionLocal
    from services.ai_service import check_policy_compliance

    async def _go():
        db = SessionLocal()
        try:
            result = await check_policy_compliance(reply_text)
            if result.get("violation"):
                _flag_session_for_review(db, session_id, reply_text, reason)
        except Exception as exc:
            logger.debug("policy check background task failed for session %s: %s", session_id, exc)
        finally:
            db.close()

    try:
        asyncio.create_task(_go())
    except Exception as exc:
        logger.debug("could not schedule policy check for session %s: %s", session_id, exc)


# Intents where a wrong reply has real money/trust consequences (COD promise,
# unconfirmed cancellation, payment claims) — the only cases the policy-check
# safety net runs on, to keep cost/latency off the other ~95% of turns.
_POLICY_SENSITIVE_INTENTS = {"cod_inquiry", "cancel_request", "order_payment", "order_dispatch"}


# ─────────────────────────────────────────────────────────────────────────────
# Session helpers
# ─────────────────────────────────────────────────────────────────────────────

def get_or_create_session(db: Session, phone: str, contact_name: str = "") -> dict:
    ensure_chat_session_columns(db)
    row = db.execute(
        text("SELECT * FROM chat_sessions WHERE phone_number = :ph"),
        {"ph": phone},
    ).fetchone()
    if row:
        return dict(row._mapping)

    db.execute(
        text("""
            INSERT INTO chat_sessions (phone_number, wa_contact_name, status, created_at, updated_at)
            VALUES (:ph, :name, 'active', :now, :now)
        """),
        {"ph": phone, "name": contact_name, "now": datetime.now()},
    )
    db.commit()

    row = db.execute(
        text("SELECT * FROM chat_sessions WHERE phone_number = :ph"),
        {"ph": phone},
    ).fetchone()
    return dict(row._mapping)


def save_message(
    db: Session,
    session_id: int,
    sender: str,
    message: str,
    wa_message_id: Optional[str] = None,
    meta: Optional[dict] = None,
) -> int:
    import json as _json

    result = db.execute(
        text("""
            INSERT INTO chat_messages (session_id, wa_message_id, sender, message, meta, timestamp)
            VALUES (:sid, :wid, :sender, :msg, :meta, :ts)
        """),
        {
            "sid":    session_id,
            "wid":    wa_message_id,
            "sender": sender,
            "msg":    message,
            "meta":   _json.dumps(meta) if meta else None,
            "ts":     datetime.now(),
        },
    )
    db.commit()

    db.execute(
        text("""
            UPDATE chat_sessions
            SET last_message = :msg, last_message_at = :ts, updated_at = :ts
            WHERE id = :sid
        """),
        {"msg": message[:255], "ts": datetime.now(), "sid": session_id},
    )
    db.commit()
    message_id = result.lastrowid
    phone = ""
    try:
        phone = str(db.execute(
            text("SELECT phone_number FROM chat_sessions WHERE id = :sid"), {"sid": session_id}
        ).scalar() or "")
    except Exception:
        logger.debug("Session phone lookup failed for %s", session_id, exc_info=True)
    try:
        from routes.chat import notify_chat_change
        notify_chat_change(
            session_id,
            "message",
            message_id=message_id,
            sender=sender,
            # Every dashboard socket gets this preview; the MD's private app
            # thread must not leak its text to staff screens.
            message=None if phone.startswith("md:") else message,
            private=phone.startswith("md:"),
        )
    except Exception:
        logger.debug("Chat websocket notify failed for session %s", session_id, exc_info=True)
    if sender == "user":
        try:
            from services.web_push_service import queue_chat_push_notification

            queue_chat_push_notification(session_id, message_id, message)
        except Exception:
            logger.debug("Chat web push queue failed for session %s", session_id, exc_info=True)
    else:
        # Staff/system message on a customer-app thread: the app is the only
        # delivery channel, so notify the customer's own devices.
        try:
            if phone.startswith(("md:", "st:")):
                import threading
                from services.web_push_service import send_app_customer_push

                agent = (meta or {}).get("agent_name") or ""
                payload = {
                    "type": "app_message",
                    "title": "MD" if phone.startswith("md:") else (agent or "Staff"),
                    "body": (message or "")[:200],
                    "kind": "md" if phone.startswith("md:") else "staff",
                    "tag": f"app-{session_id}",
                    "url": f"/c/?t={'md' if phone.startswith('md:') else 'staff'}",
                }
                threading.Thread(target=send_app_customer_push, args=(phone[3:], payload), daemon=True).start()
        except Exception:
            logger.debug("App customer push failed for session %s", session_id, exc_info=True)
    return message_id


def get_conversation_history(db: Session, session_id: int, limit: int = 40) -> list[dict]:
    rows = db.execute(
        text("""
            SELECT sender, message FROM chat_messages
            WHERE session_id = :sid
            ORDER BY timestamp DESC
            LIMIT :lim
        """),
        {"sid": session_id, "lim": limit},
    ).fetchall()

    history = []
    for r in reversed(rows):
        msg = r.message or ""
        # Skip image/media stubs — they have no text value and crowd the context
        # window, which made the AI forget the product / re-ask the address.
        if msg.startswith("[image]") or msg.startswith("[media:"):
            continue
        role = "user" if r.sender == "user" else "assistant"
        history.append({"role": role, "content": msg})
    return history


# ─────────────────────────────────────────────────────────────────────────────
# Rich inbound handlers — catalogue orders and media
# ─────────────────────────────────────────────────────────────────────────────

async def handle_inbound_order(
    db: Session,
    phone: str,
    items: list,
    note: str = "",
    catalog_id: str = "",
    contact_name: str = "",
    wa_message_id: Optional[str] = None,
    reply_to_wa_id: str = "",
) -> str:
    """A cart sent from the WhatsApp catalogue ("type": "order").

    Until this existed the message matched no extractor and was dropped by the
    webhook: no chat row, no reply, no log line — the customer's own order was
    invisible to the team and unanswered. It is now saved as the customer's
    message with the items on its meta (so the dashboard can draw the same card
    WhatsApp shows: photo, item, quantity, amount), then handed to the ordinary
    pipeline as a customer turn so Aria answers it like any other order request.

    `item_price` comes from Meta and is the price the customer actually saw in
    the catalogue when they built the cart, so it is what gets shown. Names and
    photos are resolved from our catalogue by sku (product_retailer_id).
    """
    phone      = normalize_phone(phone)
    session    = get_or_create_session(db, phone, contact_name)
    session_id = session["id"]

    if wa_message_id:
        existing = db.execute(
            text("SELECT id FROM chat_messages WHERE wa_message_id = :wid"),
            {"wid": wa_message_id},
        ).fetchone()
        if existing:
            return ""

    resolved = await _resolve_catalogue_order_items(items)
    total    = sum(li["total_price"] for li in resolved)
    currency = (resolved[0]["currency"] if resolved else "INR")

    summary = ", ".join(
        f"{li['name']} × {li['quantity']}" for li in resolved
    ) or "items"
    logger.info(
        "WA catalogue order from %s: %s (total ₹%.0f, catalog_id=%s)",
        phone, summary, total, catalog_id or "?",
    )

    meta = {
        "flow":       "catalogue_order",
        "catalog_id": catalog_id,
        "items":      resolved,
        "total":      total,
        "currency":   currency,
        "note":       note,
    }
    quoted = _resolve_quoted_message(db, reply_to_wa_id, session_id=session_id)
    if quoted:
        meta["reply_to"] = quoted
    save_message(
        db, session_id, "user",
        f"[catalogue_order] {summary} — ₹{total:,.0f}",
        wa_message_id=wa_message_id,
        meta=meta,
    )

    # From here it is an ordinary customer turn: the same pipeline that sells a
    # typed model name collects the address, applies the wholesale ladder and
    # places the order. Written as the customer's own words so the model treats
    # it as a request, not as a system note it should summarise back.
    lines = "\n".join(
        f"- {li['name']} (SKU {li['sku']}) × {li['quantity']} @ ₹{li['unit_price']:,.0f}"
        for li in resolved
    )
    turn = (
        f"Maine WhatsApp catalogue se ye order bheja hai:\n{lines}\n"
        f"Total: ₹{total:,.0f}"
    )
    if note:
        turn += f"\nMera message: {note}"

    directive = (
        "NOTE: This turn is a WhatsApp CATALOGUE ORDER the customer sent from the "
        "product catalogue — they have already chosen these exact items, quantities "
        "and prices. Do not re-pitch the products or ask which model they want. "
        "Confirm the items back briefly and collect what is still missing to place "
        "the order (name, full address, city, state, pincode)."
    )
    return await handle_inbound_message(
        db=db,
        phone=phone,
        text_body=turn,
        contact_name=contact_name,
        reply_to_wa_id=reply_to_wa_id,
        prior_turn_note=directive,
    )


async def _resolve_catalogue_order_items(items: list) -> list:
    """Turn Meta's product_items into displayable lines: name and photo from our
    own catalogue (product_retailer_id IS our sku_id — meta_datafeed_service
    publishes the feed with `"id": sku`), price and quantity from the order.

    A sku we no longer publish still yields a line, keyed by the retailer id —
    an unrecognised product must not make the customer's order disappear, which
    is the whole failure this handler exists to end."""
    try:
        from services.product_catalogue import get_catalogue
        catalogue = await get_catalogue()
    except Exception as exc:
        logger.warning("catalogue unavailable while resolving a WA order: %s", exc)
        catalogue = []
    by_sku = {(p.get("sku") or "").strip().lower(): p for p in catalogue}

    resolved = []
    for item in items or []:
        sku      = str(item.get("retailer_id") or "").strip()
        product  = by_sku.get(sku.lower()) or {}
        quantity = int(item.get("quantity") or 1)
        unit     = float(item.get("unit_price") or 0)
        resolved.append({
            "sku":         sku,
            "name":        product.get("name") or sku or "Item",
            "image_url":   product.get("image_url") or product.get("og_image_url") or "",
            "link":        product.get("link") or "",
            "quantity":    quantity,
            "unit_price":  unit,
            "total_price": unit * quantity,
            "currency":    str(item.get("currency") or "INR"),
        })
    return resolved


async def handle_inbound_media(
    db: Session,
    phone: str,
    media_url: str,
    media_type: str,
    media_id: str = "",
    filename: str = "",
    contact_name: str = "",
    wa_message_id: Optional[str] = None,
    reply_to_wa_id: str = "",
    caption: str = "",
    saved_message_id: Optional[int] = None,
    local_path: str = "",
) -> str:
    """A customer photo/file. From WhatsApp it is downloaded from Meta and saved
    here. From the customer chat app's Staff thread it is already stored:
    `saved_message_id` is its row and `local_path` the file, and `phone` is the
    thread's 'st:<mobile>' key — the vision reading is added to that row instead
    of saving a second one, and everything after that is the same pipeline."""
    if not str(phone).startswith(("md:", "st:")):
        phone = normalize_phone(phone)
    session    = get_or_create_session(db, phone, contact_name)
    session_id = session["id"]

    if wa_message_id and not saved_message_id:
        existing = db.execute(
            text("SELECT id FROM chat_messages WHERE wa_message_id = :wid"),
            {"wid": wa_message_id},
        ).fetchone()
        if existing:
            return ""

    local_media_url = media_url or ""
    local_download_url = local_media_url
    local_mime_type = media_type or "application/octet-stream"
    local_file_name = filename or f"whatsapp-{local_mime_type.split('/')[0]}"
    local_file_size = None
    media_bytes = b""
    if saved_message_id and local_path:
        try:
            with open(local_path, "rb") as fh:
                media_bytes = fh.read()
        except OSError as exc:
            logger.warning("Could not read app media %s: %s", local_path, exc)

    if media_id:
        try:
            resolved_url = await get_media_url(media_id)
            media_bytes, downloaded_type = await download_media_bytes(resolved_url)
            if media_bytes:
                saved = save_media_bytes(
                    media_bytes,
                    filename=local_file_name,
                    folder=f"chat/{session_id}/inbound",
                    content_type=downloaded_type or local_mime_type,
                )
                local_media_url = saved["public_url"]
                local_download_url = saved["download_url"]
                local_mime_type = saved["content_type"]
                local_file_name = saved["filename"]
                local_file_size = saved["size"]
                local_path = saved["path"]
        except Exception as exc:
            logger.warning("Could not store inbound WA media %s: %s", media_id, exc)
    media_kind = "image" if str(local_mime_type).startswith("image/") else "document"

    # The admin number's vendor bills: captioned "Bill", or a reply on a bill card.
    from services.payment_receipt_service import ACCOUNTS_PHONE
    if phone == ACCOUNTS_PHONE and local_path:
        from services import admin_bill_service
        bill_file = {"path": local_path, "mime": local_mime_type, "name": local_file_name}
        if admin_bill_service.is_bill_caption(caption) or admin_bill_service.is_bill_reply(db, reply_to_wa_id):
            save_message(db, session_id, "user", f"[media:{media_kind}] {caption or local_file_name}",
                         wa_message_id=wa_message_id,
                         meta={"flow": "admin_bill", "media_type": media_kind, "mime_type": local_mime_type,
                               "media_url": local_media_url, "download_url": local_download_url,
                               "file_name": local_file_name, "file_size": local_file_size, "wa_media_id": media_id})
            await admin_bill_service.handle_media(db, session_id, phone, bill_file, caption, reply_to_wa_id)
            return ""

    # ── Look at the picture ───────────────────────────────────────────────────
    # One vision call answers everything we need to know about it: what it is, what
    # it shows, any text on it. Before this, an image could only ever answer "is
    # this a payment screenshot?" and every other photo — a product the customer
    # wants, a damaged delivery, a written address — got the "I can't see images"
    # dead end, on the most engaged messages in the chat.
    reading: dict = {}
    if media_kind == "image":
        try:
            from services import vision_service
            reading = await vision_service.understand_image(
                image_url=local_media_url or media_url,
                image_bytes=media_bytes or None,
                mime=local_mime_type,
            )
        except Exception as exc:
            logger.warning("image reading failed for %s: %s", phone, exc)

    image_kind = (reading or {}).get("kind") or ""
    description = (reading or {}).get("description") or ""

    meta = {
        "flow": "customer_media",
        "media_type": media_kind,
        "mime_type": local_mime_type,
        "media_url": local_media_url,
        "download_url": local_download_url,
        "file_name": local_file_name,
        "file_size": local_file_size,
        "wa_media_id": media_id,
    }
    if reading:
        # Kept on the message so the dashboard shows what Aria saw, and so a wrong
        # reading can be recognised from the transcript instead of guessed at.
        meta["vision"] = reading
    quoted = _resolve_quoted_message(db, reply_to_wa_id, session_id=session_id)
    if quoted:
        meta["reply_to"] = quoted
    if saved_message_id:
        # App upload: keep its row (and its own meta) and attach what Aria saw.
        if reading:
            import json as _json
            row = db.execute(text("SELECT meta FROM chat_messages WHERE id = :id"),
                             {"id": saved_message_id}).scalar()
            try:
                existing_meta = _json.loads(row) if isinstance(row, str) else (row or {})
            except Exception:
                existing_meta = {}
            existing_meta["vision"] = reading
            db.execute(text("UPDATE chat_messages SET meta = :m WHERE id = :id"),
                       {"m": _json.dumps(existing_meta), "id": saved_message_id})
            db.commit()
    else:
        save_message(
            db,
            session_id,
            "user",
            f"[media:{media_kind}] {description or local_file_name}",
            wa_message_id=wa_message_id,
            meta=meta,
        )

    # Payment screenshot? Acknowledge it and flag the chat so the team verifies —
    # don't let a payment proof fall through to a generic "thanks for the image".
    if image_kind == KIND_PAYMENT:
        reply = core_rules.text_for("msg_payment_proof_ack") or _PAYMENT_PROOF_ACK
        _mark_session_urgent_for_human(db, session_id)
        await _send_text_and_save_ai(
            db,
            session_id,
            phone,
            reply,
            meta={"flow": "payment_proof", "flag": "urgent",
                  "amount_seen": (reading or {}).get("amount", ""),
                  "reference_seen": (reading or {}).get("reference", "")},
            log_label="payment-proof ack",
        )
        return reply

    # Anything else we could actually read becomes the customer's message and goes
    # through the ordinary pipeline — product search, the brain, the wholesale
    # branch, order collection. A photo of a product now sells like a typed model
    # name, because from here down it IS one.
    turn = as_customer_turn(reading) if reading else ""
    if turn:
        directive = core_rules.text_for("dir_photo_seen")
        if image_kind == KIND_DAMAGE:
            # A damage photo is a complaint, not a lead. Flag it for a human before
            # replying — the AI has no returns flow and must not invent one.
            _mark_session_urgent_for_human(db, session_id)
            directive = "\n".join(p for p in [directive, core_rules.text_for("dir_photo_damage")] if p)
        elif image_kind == KIND_DOCUMENT:
            directive = "\n".join(p for p in [directive, core_rules.text_for("dir_photo_document")] if p)
        return await handle_inbound_message(
            db=db,
            phone=phone,
            text_body=turn,
            contact_name=contact_name,
            reply_to_wa_id=reply_to_wa_id,
            prior_turn_note=directive or " ",
        )

    # Audio / video / an unreadable photo / vision switched off: we still can't act
    # on it — ask the customer, in their chat language, to TYPE their concern.
    language = _chat_language(db, session_id)
    reply = _media_type_request(language, media_kind)
    await _send_text_and_save_ai(
        db,
        session_id,
        phone,
        reply,
        meta={"flow": "media_type_request"},
        log_label="Media reply",
    )

    return reply


# ─────────────────────────────────────────────────────────────────────────────
# Main inbound handler
# ─────────────────────────────────────────────────────────────────────────────

def _quoted_preview(sender: str, message: str, meta_value=None, wa_id: str = "") -> dict:
    import json as _json

    meta = {}
    if meta_value:
        try:
            meta = _json.loads(meta_value) if isinstance(meta_value, str) else meta_value
        except Exception:
            meta = {}
    text_val = (message or "").strip()
    if isinstance(meta, dict):
        if meta.get("product_name"):
            text_val = f"Product: {meta.get('product_name')}"
        elif meta.get("file_name") and (
            text_val.startswith("[media") or text_val.startswith("[image") or text_val.startswith("[file")
        ):
            media_label = "Photo" if meta.get("media_type") == "image" else "File"
            text_val = f"{media_label}: {meta.get('file_name')}"
    if text_val.startswith("[media") or text_val.startswith("[image"):
        text_val = "(media message)"
    if not text_val:
        text_val = "(message)"
    return {"wa_id": wa_id, "text": text_val[:400], "sender": sender}


def _resolve_quoted_message(
    db: Session,
    reply_to_wa_id: str,
    session_id: Optional[int] = None,
) -> Optional[dict]:
    """Look up the message the customer quote-replied to (by its WA id). Returns
    {wa_id, text, sender} or None. Used to show the tag + make the AI aware."""
    if not reply_to_wa_id:
        return None
    try:
        row = db.execute(
            text("SELECT sender, message, meta FROM chat_messages WHERE wa_message_id = :wid LIMIT 1"),
            {"wid": reply_to_wa_id},
        ).first()
    except Exception:
        row = None
    if row:
        return _quoted_preview(row[0], row[1], row[2], reply_to_wa_id)

    if session_id and _QUOTE_APPROX_FALLBACK:
        try:
            fallback = db.execute(
                text("""
                    SELECT wa_message_id, sender, message, meta
                    FROM chat_messages
                    WHERE session_id = :sid
                      AND sender IN ('ai', 'system')
                      AND wa_message_id IS NOT NULL
                    ORDER BY timestamp DESC, id DESC
                    LIMIT 1
                """),
                {"sid": session_id},
            ).first()
        except Exception:
            fallback = None
        if fallback:
            preview = _quoted_preview(fallback[1], fallback[2], fallback[3], reply_to_wa_id)
            preview["matched_approximately"] = True
            preview["matched_wa_id"] = fallback[0]
            return preview

    if _QUOTE_SHOW_UNRESOLVED:
        return {
            "wa_id": reply_to_wa_id,
            "text": "Quoted message unavailable",
            "sender": "unknown",
            "missing": True,
        }
    return None


def _assemble_rag_context(cust_ctx: str, text_body: str, extra: str = "", product_hint: str = "",
                          skip_knowledge: bool = False) -> str:
    """Layer customer context (Layer 4) + product/FAQ knowledge (Layer 2) +
    sales-learning examples (Layer 3) — the full RAG stack from customer_rag.py —
    into one extra_context block for generate_reply(). `extra` (e.g. an ORDER FACTS
    block or an escalation directive) is appended last. Shared by every AI-composed
    reply path (order lookups, escalations, nudges, the general fallback) so none
    of them silently lose the RAG layers the rest of the bot relies on.

    `product_hint` (the current product's name, when known) is prefixed onto the
    KNOWLEDGE retrieval query only — context-dependent questions like "iski RAM
    kitni hai?" name no product, so without the hint the vector search can't reach
    the right product/FAQ chunks. Admin-answer retrieval stays on the raw message
    (curated answers are matched by question phrasing, not product)."""
    from services.customer_rag import retrieve_knowledge, retrieve_admin_answers
    if skip_knowledge:
        # Mid order-collection: keep who the customer is, drop the lookup layers.
        return "\n\n".join(p for p in [cust_ctx, extra] if p)
    knowledge_query = f"{product_hint} {text_body}".strip() if product_hint else text_body
    knowledge = retrieve_knowledge(knowledge_query)
    admin_ans = retrieve_admin_answers(text_body)
    parts = [p for p in [cust_ctx, knowledge, admin_ans, extra] if p]
    return "\n\n".join(parts)


async def _share_product_with_next_menu(
    db: Session, session_id: int, phone: str, sku: str, language: str,
) -> Optional[str]:
    """Menu-flow product share: photo + price/delivery caption, then the labeled
    next-steps menu (1 Order / 2 Details / 3 Main menu). Returns the caption or
    None if the SKU can't be resolved."""
    from services.ai_service import product_card_by_sku
    from services.menu_service import build_product_next_menu
    share = await product_card_by_sku(sku)
    if not share:
        return None
    name = share.get("product", "")
    _set_current_product(db, session_id, sku, name)
    _cart = order_cart.load(db, session_id)
    if order_cart.set_main(_cart, sku, name):
        order_cart.save(db, session_id, _cart)

    caption_lines = [f"📦 *{name}*", ""]
    if share.get("price"):
        caption_lines.append(f"💰 Price: {share['price']}")
    _dc = share.get("delivery_cost")
    if _dc is not None:
        caption_lines.append("🚚 Delivery: Free" if _dc == 0 else f"🚚 Delivery: ₹{_dc:,.0f}")
    caption = "\n".join(caption_lines)

    primary = next(iter(share.get("images") or []), None)
    if primary:
        try:
            wa_resp = await asyncio.wait_for(send_image_message(phone, primary, caption=caption), timeout=12.0)
            save_message(db, session_id, "ai", caption, wa_message_id=_wa_message_id(wa_resp),
                         meta={"flow": "product_confirm_share", "sku": sku, "media_type": "image",
                               "mime_type": "image/jpeg", "media_url": primary, "download_url": primary})
        except Exception as exc:
            logger.error("menu product image send failed %s: %s", phone, exc)
            await _send_text_and_save_ai(db, session_id, phone, caption,
                                         meta={"flow": "product_confirm_share", "sku": sku},
                                         log_label="menu product caption")
    else:
        await _send_text_and_save_ai(db, session_id, phone, caption,
                                     meta={"flow": "product_confirm_share", "sku": sku},
                                     log_label="menu product caption")

    menu_text, menu_meta = build_product_next_menu(name, sku, language)
    await _send_text_and_save_ai(db, session_id, phone, menu_text, meta=menu_meta,
                                 log_label="product next menu")
    return caption


async def _share_confirmed_product(
    db: Session, session_id: int, phone: str, sku: str, language: str, history_for_context: list[dict],
) -> Optional[str]:
    """The product the customer accepted: ONE photo with price, delivery and a
    style-matched order CTA. It becomes the product in play AND the main line of
    the order cart. None if the SKU can't be resolved (caller falls through)."""
    from services.ai_service import product_card_by_sku, generate_order_cta
    share = await product_card_by_sku(sku)
    if not share:
        return None
    _set_current_product(db, session_id, sku, share.get("product", ""))
    _cart = order_cart.load(db, session_id)
    if order_cart.set_main(_cart, sku, share.get("product", "")):
        order_cart.save(db, session_id, _cart)
    # ONE primary photo, with a caption carrying the price, the ₹delivery
    # charge and a style-matched order-confirmation CTA.
    primary = next(iter(share.get("images") or []), None)
    name    = share.get("product", "")
    price   = share.get("price", "")
    try:
        cta = await generate_order_cta(history_for_context, language=language, product_name=name)
    except Exception as exc:
        logger.warning("confirmed product cta failed (%s) — using fallback", exc)
        cta = ""
    if not cta:
        cta = ("Aapke liye order place kar dun? Confirm karein 🙂"
               if (language or "en").lower() != "en"
               else "Shall I place your order? Please confirm 🙂")

    caption_lines = [f"📦 *{name}*", ""]
    if price:
        caption_lines.append(f"💰 Price: {price}")
    # Delivery charge comes ONLY from the catalogue (products.delivery_cost)
    # — never a guessed flat figure. Omit the line if the DB has no value.
    _dc = share.get("delivery_cost")
    if _dc is not None:
        caption_lines.append("🚚 Delivery: Free" if _dc == 0 else f"🚚 Delivery: ₹{_dc:,.0f}")
    caption_lines += ["", cta]
    caption = "\n".join(caption_lines)

    if primary:
        try:
            wa_resp = await asyncio.wait_for(
                send_image_message(phone, primary, caption=caption), timeout=12.0
            )
            save_message(
                db, session_id, "ai", caption,
                wa_message_id=_wa_message_id(wa_resp),
                meta={"flow": "product_confirm_share", "sku": sku,
                      "media_type": "image", "mime_type": "image/jpeg",
                      "media_url": primary, "download_url": primary},
            )
            return caption
        except Exception as exc:
            logger.error("confirmed product image+caption send failed %s: %s", phone, exc)
    # No image (or send failed) → still deliver the caption as text.
    await _send_text_and_save_ai(
        db,
        session_id,
        phone,
        caption,
        meta={"flow": "product_confirm_share", "sku": sku},
        log_label="confirmed product caption",
    )
    return caption


def _last_cart_summary(db: Session, session_id: int) -> str:
    """Text of the last bot message IF it was the cart summary, else "" — a yes
    only places the order when it answers that summary, not an older one."""
    import json as _json
    row = db.execute(
        text("SELECT message, meta FROM chat_messages WHERE session_id = :s AND sender = 'ai' "
             "ORDER BY id DESC LIMIT 1"),
        {"s": session_id},
    ).first()
    if not row or not row[1]:
        return ""
    meta = _json.loads(row[1]) if isinstance(row[1], str) else row[1]
    return (row[0] or "") if (meta or {}).get("cart_summary") else ""


async def _summary_agreed(summary: str, reply: str, understanding: Optional[dict]) -> bool:
    """The summary judge decides (any language, emoji or reaction — no word list).
    Only if it is unreachable does the understanding layer's own LLM read stand in."""
    from services.ai_service import judge_summary_confirmation
    agreed = await judge_summary_confirmation(summary, reply)
    if agreed is None and understanding:
        agreed = (understanding.get("is_affirmative") or understanding.get("confirms_order_summary")) \
            and not understanding.get("is_negative")
    return bool(agreed)


async def handle_inbound_reaction(
    db: Session, phone: str, emoji: str, reacted_wa_id: str,
    wa_message_id: Optional[str] = None, contact_name: str = "",
) -> str:
    """A WhatsApp reaction. One that lands on the cart summary is the customer's
    answer to it — the judge reads it and an agreeing one places the order. A
    reaction to anything else stays ignored, as before (it used to be dropped)."""
    phone = normalize_phone(phone)
    session = get_or_create_session(db, phone, contact_name)
    if session.get("is_human") or not (emoji or "").strip() or not reacted_wa_id:
        return ""
    session_id = session["id"]
    import json as _json
    row = db.execute(
        text("SELECT message, meta, wa_message_id FROM chat_messages WHERE session_id = :s AND sender = 'ai' "
             "ORDER BY id DESC LIMIT 1"),
        {"s": session_id},
    ).first()
    meta = (_json.loads(row[1]) if isinstance(row[1], str) else row[1]) if row and row[1] else {}
    cart = order_cart.load(db, session_id)
    if not (row and row[2] == reacted_wa_id and meta.get("cart_summary")
            and cart.get("sku") and cart.get("shown") == order_cart.fingerprint(cart)):
        return ""
    turn = f"[reaction] {emoji}"
    save_message(db, session_id, "user", turn, wa_message_id=wa_message_id,
                 meta={"flow": "reaction", "reacted_to": reacted_wa_id})
    if not await _summary_agreed(row[0] or "", f"(reacted to the summary message with {emoji})", None):
        return ""
    logger.info("handle_inbound_reaction: %s on the cart summary — placing session %s now", emoji, session_id)
    order_data = {**order_cart.details_from_summary(row[0] or ""), **order_cart.order_fields(cart)}
    return await _place_chat_order(db, session_id, phone, order_data,
                                   get_conversation_history(db, session_id), turn, False)


def _tokens(value: str) -> set:
    return set(re.sub(r"[^0-9a-z]+", " ", (value or "").lower()).split())


def _is_exact_catalogue_name(message: str, product_name: str) -> bool:
    """The customer typed (or pasted) the product's full catalogue name. Asking
    "Do you mean X?" then is pure friction — the confirm step exists for fuzzy
    matches, not for a name copied off our own card."""
    name = _tokens(product_name)
    return len(name) >= 3 and name <= _tokens(message)


_VARIANT_FILLER = {"wala", "wali", "vala", "vali", "chahiye", "chaiye", "ka", "ki", "ke", "option",
                   "variant", "price", "rate", "with", "for", "liye", "lena", "hai", "h"}


def _names_variant_option(query: str, message: str, variants: list) -> bool:
    """The words point at a VARIANT OPTION of the product in play ("3 year",
    "SBI wala") — a choice on it, not a new product. Product search reads "SBI"
    as the SBI Tab, a different product; this is checked first so it can't."""
    opts = [_tokens(o) for g in variants or [] for o in (g.get("options") or [])]
    opts = [o for o in opts if o]
    q = _tokens(query) - _VARIANT_FILLER
    if q:
        return any(q <= o for o in opts)
    msg = _tokens(message)
    return any(o <= msg for o in opts)


async def _resolve_catalogue_product(query: str, fuzzy: bool = False) -> Optional[dict]:
    """Best catalogue product for a phrase — generate_product_reply's resolution
    without the card and photo lookups."""
    from services.ai_service import _extract_product_search_term, resolve_product_semantic
    from services.product_catalogue import search_products
    term = _extract_product_search_term(query) or (query if fuzzy else "")
    if not term:
        return None
    hits = await search_products(term, limit=1, fuzzy=fuzzy)
    return hits[0] if hits else await resolve_product_semantic(term)


async def _direct_order_cart(order_lines: list[dict]) -> Optional[tuple[dict, list[str]]]:
    """A returning customer's one-message order ("DaSh antenna qty=4", or one line per
    product) as (fresh cart, names with no quantity stated), or None if any product
    doesn't resolve — a half-read order goes through the normal flow rather than
    being summarised wrong. Fuzzy like the wholesale path: "marfo l1" = Morpho L1."""
    cart, qty_missing = order_cart.empty(), []
    for li in order_lines:
        product = await _resolve_catalogue_product(li["product"], fuzzy=True)
        if not product or not product.get("sku"):
            logger.info("direct order: %r did not resolve — normal flow", li["product"])
            return None
        name = product.get("name") or product.get("product") or ""
        order_cart.add(cart, product["sku"], name, li["quantity"], set())
        if not li["quantity"]:
            qty_missing.append(name)
    return cart, qty_missing


async def _apply_cart_event(
    db: Session, session_id: int, cart: dict, current_product: dict, message: str,
    product_query: str, cart_edit: str, wants_more_items: bool, qty: Optional[int],
) -> bool:
    """Record an item change on the order cart instead of treating the named
    product as a NEW pick. True = handled (skip product discovery; the AI answers
    with the updated cart in context).

    Handles: a variant option of the product in play (no cart change — the AI
    has the add-ons block), a combo add-on of it, an extra product the customer
    is ADDING, and remove / keep-only edits."""
    from services.ai_order_service import get_product_addons
    main_sku = cart.get("sku") or current_product["sku"]
    addons = get_product_addons(main_sku, db)
    combos = {c["sku"]: c for c in addons["combos"]}

    if not cart_edit and not wants_more_items and _names_variant_option(
            product_query, message, addons["variants"]):
        logger.info("cart: %r names a variant option of %s — no product switch", message[:60], main_sku)
        return True

    line = order_cart.match_line(cart, product_query or message) if cart_edit else None
    if line:
        sku, name = line["sku"], line["name"]
    else:
        if not product_query:
            return False
        product = await _resolve_catalogue_product(product_query)
        if not product or not product.get("sku"):
            return False
        sku, name = product["sku"], product.get("name") or ""

    if cart_edit and not cart.get("sku"):
        return False                       # nothing in the order yet to edit
    if cart_edit == "remove":
        order_cart.remove(cart, sku)
    elif cart_edit == "only":
        order_cart.only(cart, sku, name)
    elif sku in combos or (wants_more_items and sku != main_sku):
        if not cart.get("sku"):
            order_cart.set_main(cart, current_product["sku"], current_product.get("name", ""))
        order_cart.add(cart, sku, combos[sku]["name"] if sku in combos else name, qty, set(combos))
    else:
        return False                       # the main again, or a different product = a switch
    order_cart.save(db, session_id, cart)
    if cart.get("sku") and cart["sku"] != current_product["sku"]:
        _set_current_product(db, session_id, cart["sku"], cart.get("name", ""))
    logger.info("cart: session %s %s → %s", session_id, cart_edit or "add", order_cart.skus(cart))
    return True


async def _handle_menu_choice(
    db: Session, session_id: int, phone: str, language: str,
    history: list[dict], choice: dict, cust_ctx: str,
):
    """Deterministic routing for a decoded menu selection.

    Returns: str (reply sent, stop) | {"rewrite": str} (replace the message text
    and continue the normal pipeline) | None (not handled → continue as free text).
    """
    from services import menu_service as ms
    action = choice.get("action") or ""
    kind = choice.get("kind") or ""
    _bump_style(db, session_id, -1)   # picking a menu option = prefers options
    if choice.get("rewrite"):          # the option IS a sentence — let the pipeline read it
        return {"rewrite": choice["rewrite"]}

    # ── Main menu ──────────────────────────────────────────────────────────────
    if action == ms.ACTION_PRODUCT_ENQUIRY:
        text_msg, meta = await ms.build_category_menu(language)
        await _send_text_and_save_ai(db, session_id, phone, text_msg, meta=meta, log_label="category menu")
        return text_msg

    if action == ms.ACTION_ORDER_STATUS:
        facts = await build_order_facts_for_phone(db, phone)
        reply = await generate_reply(
            history, "Mera order ka status kya hai?" if (language or "en") != "en" else "What is my order status?",
            language=language,
            extra_context=_assemble_rag_context(cust_ctx, "order status", extra=facts),
        )
        await _send_text_and_save_ai(db, session_id, phone, reply,
                                     meta={"flow": "order_status_menu"}, log_label="order status (menu)")
        return reply

    if action == ms.ACTION_SUPPORT:
        _mark_session_urgent_for_human(db, session_id)
        reply = await generate_reply(
            history, "Mujhe support chahiye" if (language or "en") != "en" else "I need support",
            language=language,
            extra_context=_assemble_rag_context(cust_ctx, "support request",
                                                extra=core_rules.text_for("dir_support_handoff")),
        )
        # Contact block appended in CODE, not left to the LLM — option 3 must
        # ALWAYS carry the call number, Mon–Sat 11–8 hours, and the wa.me line.
        reply = f"{reply}\n\n{_support_footer(language)}"
        await _send_text_and_save_ai(db, session_id, phone, reply,
                                     meta={"flow": "service_escalation", "flag": "urgent"},
                                     log_label="support (menu)")
        return reply

    if action == ms.ACTION_MAIN_MENU:
        text_msg, meta = ms.build_main_menu(language)
        await _send_text_and_save_ai(db, session_id, phone, text_msg, meta=meta, log_label="main menu")
        return text_msg

    # ── Category / model picks ─────────────────────────────────────────────────
    if kind == "category":
        text_msg, meta = await ms.build_model_menu(choice.get("value") or "", language)
        if not text_msg:
            # Category emptied since the menu was shown — show categories again.
            text_msg, meta = await ms.build_category_menu(language)
        await _send_text_and_save_ai(db, session_id, phone, text_msg, meta=meta, log_label="model menu")
        return text_msg

    if kind == "product" and choice.get("sku"):
        caption = await _share_product_with_next_menu(db, session_id, phone, choice["sku"], language)
        if caption:
            return caption
        return None   # sku vanished — fall through to free text

    # ── Product next-steps ─────────────────────────────────────────────────────
    if action == ms.ACTION_ORDER_PRODUCT:
        reply = await generate_reply(
            history, "Order place karna hai" if (language or "en") != "en" else "I want to place the order",
            language=language,
            extra_context=_assemble_rag_context(cust_ctx, "place order",
                                                extra=core_rules.text_for("dir_order_start")),
        )
        await _send_text_and_save_ai(db, session_id, phone, reply,
                                     meta={"flow": "order_collection_start"}, log_label="order start (menu)")
        return reply

    if action == ms.ACTION_PRODUCT_DETAILS:
        # Rewrite as a details question and continue the pipeline — the general
        # path injects CURRENT PRODUCT FULL DETAILS, so the answer is grounded.
        return {"rewrite": ("Iski poori details aur specifications batayein"
                            if (language or "en") != "en"
                            else "Please share this product's full details and specifications")}

    # ── Generic confirm (1 Haan / 2 Nahi) — carries sku when confirming a model ─
    menu_meta = choice.get("_menu_meta") or {}
    if action == ms.ACTION_YES and menu_meta.get("sku"):
        caption = await _share_product_with_next_menu(db, session_id, phone, menu_meta["sku"], language)
        if caption:
            return caption
        return None
    if action == ms.ACTION_NO and choice.get("_menu_id") == ms.CONFIRM:
        text_msg, meta = await ms.build_category_menu(language)
        header = ("Koi baat nahi! Kaunsa product chahiye, category chunein:" if (language or "en") != "en"
                  else "No problem! Which product do you need — pick a category:")
        text_msg = header + "\n" + text_msg.split("\n", 1)[1] if "\n" in text_msg else text_msg
        await _send_text_and_save_ai(db, session_id, phone, text_msg, meta=meta, log_label="category menu (retry)")
        return text_msg

    return None


async def _place_chat_order(
    db: Session, session_id: int, phone: str, order_data: dict,
    history_for_context: list[dict], text_body: str, _ws_mode: bool,
) -> str:
    """Place the order a chat agreed to and send the confirmation. ONE path for
    both triggers: the model's order JSON, and the customer's yes to the cart
    summary (which places it without waiting on the model)."""
    logger.info("handle_inbound: AI order JSON detected for session=%s", session_id)
    # Mobile sanitisation: customers often reply "same number" / "same" /
    # "is number pe" instead of typing it, and the AI copies that text into the
    # JSON. Any value that isn't a clean 10-digit number falls back to the
    # customer's own WhatsApp number.
    # CRITICAL: only trust a 10-digit number the customer ACTUALLY typed in chat.
    # If the LLM put a number the customer never gave (hallucination), use the
    # WhatsApp number — never place an order against an unconfirmed mobile.
    wa_digits = re.sub(r"\D", "", phone)[-10:]
    mob_digits = re.sub(r"\D", "", str(order_data.get("mobile") or ""))
    if len(mob_digits) > 10:
        mob_digits = mob_digits[-10:]
    typed_digits = "".join(
        re.sub(r"\D", "", (t.get("content") or ""))
        for t in history_for_context if t.get("role") == "user"
    ) + re.sub(r"\D", "", text_body or "")
    customer_typed_it = len(mob_digits) == 10 and mob_digits in typed_digits
    if len(mob_digits) == 10 and (mob_digits == wa_digits or customer_typed_it):
        order_data["mobile"] = mob_digits
    else:
        if len(mob_digits) == 10 and not customer_typed_it:
            logger.warning(
                "AI order: JSON mobile %s not typed by customer — using WhatsApp number %s",
                mob_digits, wa_digits,
            )
        order_data["mobile"] = wa_digits

    # Carry forward anything a PREVIOUS failed attempt in this chat already
    # collected. The LLM rebuilds the JSON from scratch each turn, so after one
    # rejection it would silently drop fields it had gotten right — one live
    # order went name+city+pincode → then no city, state OR pincode at all on
    # the retry, and was rejected twice for fields the customer had answered.
    _merge_order_draft(db, session_id, order_data)

    # City/state are decided by the pincode — never bounce an order the
    # customer already confirmed just because the model left one of them blank.
    try:
        _filled = await backfill_location(db, order_data)
        if _filled:
            logger.info("AI order: filled %s from pincode %s for session %s",
                        ", ".join(_filled), order_data.get("pincode"), session_id)
    except Exception as exc:
        logger.warning("AI order: pincode backfill failed for session %s: %s", session_id, exc)

    # The items come from the cart when the customer agreed to the cart's own
    # summary; otherwise the model's JSON stands (see order_cart.reconcile).
    # Never in a wholesale negotiation — its price is settled on the JSON's sku.
    _order_source = "json"
    # Only when the yes answers the cart's OWN summary. Live 4 Nov (TASPA): the
    # cart (L1 ×3) had been summarised, the customer restated "L1 ×1, Iris ×2",
    # the model summarised that, and the cart — still marked shown — overrode the
    # correct JSON on "1". The last summary they saw is the one they agreed to.
    if not _ws_mode and _last_cart_summary(db, session_id):
        try:
            _json_skus = [order_data.get("sku")] + [x.get("sku") for x in (order_data.get("add_ons") or [])] \
                + [x.get("sku") for x in (order_data.get("items") or [])]
            _order_source = order_cart.reconcile(order_cart.load(db, session_id), order_data)
            if _order_source == "cart":
                logger.info("AI order: session %s items from the confirmed cart (model JSON had %s)",
                            session_id, _json_skus)
        except Exception as exc:
            logger.warning("AI order: cart reconcile failed for session %s: %s", session_id, exc)

    # Wrap the whole placement so a failure NEVER leaves the customer with no
    # reply — they always get a confirmation or a graceful fallback message.
    # The price this chat settled on, read from the session BEFORE the order is
    # placed (placing it clears the negotiation). Server-side on purpose: the
    # order JSON carries no price, so nothing the model can be talked into
    # saying can become what the customer is billed.
    _ws_settled = None
    try:
        from services import wholesale_agent as wsa
        _ws_settled = wsa.settled_price(
            db, session_id,
            str(order_data.get("sku") or "").strip(),
            int(order_data.get("quantity") or 1),
        )
        if _ws_settled:
            logger.info("AI order: billing session %s at the negotiated ₹%s/pc (free delivery=%s)",
                        session_id, _ws_settled["unit_price"], _ws_settled["free_delivery"])
    except Exception:
        logger.warning("wholesale settled-price lookup failed for session %s", session_id,
                       exc_info=True)

    try:
        result        = place_ai_order(order_data, db, wholesale=_ws_settled, phone=phone)
        customer_name = order_data.get("name", "Customer")
        # A duplicate (order already exists) gets the dedup reminder, not a
        # fresh "order confirmed" message.
        confirm_msg   = (
            result.get("message")
            if result.get("duplicate") or result.get("out_of_stock")
            else build_order_confirmation_message(result, customer_name)
        )
        order_id      = result.get("order_id")
        raw_total     = result.get("total") or result.get("total_amount") or 0
        amount_str    = f"₹{float(raw_total):,.0f}" if raw_total else "—"

        if result.get("success") and order_id:
            order_cart.clear(db, session_id)   # this order is done; the next starts empty
            # Deal closed — clear the negotiation so a later enquiry starts
            # again at the opening quote instead of the floor we ended on.
            try:
                from services import wholesale_agent as wsa
                wsa.reset(db, session_id)
            except Exception:
                logger.debug("wholesale reset after order failed", exc_info=True)
            try:
                from routes.orders import notify_order_change
                notify_order_change(order_id, "created")
            except Exception:
                logger.debug("Order websocket notify failed for AI order %s", order_id, exc_info=True)

        # Store the raw order JSON as an INTERNAL system note (never as an "ai"
        # bubble) so the JSON is never shown to / sent to the customer. The
        # customer only ever sees the clean confirmation message below.
        save_message(
            db, session_id, "system",
            f"[ai_order_json] {result.get('order_id') or 'order'}",
            meta={
                "flow":             "ai_order_json",
                "order_data":       order_data,
                "created_order_id": result.get("order_id"),
                "order_success":    result.get("success"),
                "order_source":     _order_source,
            },
        )
        if result.get("success"):
            confirm_meta = {"order_id": result.get("order_id"), "flow": "ai_order_placed"}
        elif result.get("out_of_stock"):
            # Not an AI failure — the item simply isn't there. The customer
            # gets the stock message as-is; escalating this to a human would
            # only have them repeat it.
            confirm_meta = {"flow": "ai_order_out_of_stock", "order_data": order_data}
        else:
            # Failed placement — surface on the dashboard AI-failure log.
            confirm_meta = {
                "flow": "ai_failure",
                "ai_failure": True,
                "error_response": result.get("message") or "AI order placement failed",
                "order_data": order_data,
            }
            # ASK FIRST, ESCALATE LAST. Anything the customer can answer in one
            # line (a missing field, a bad pincode, which model they meant) is
            # asked for and the chat stays with the AI — escalating a missing
            # pincode left customers waiting on a message that never came.
            # A human takes over only when the failure isn't theirs to fix, or
            # when asking has already been tried _MAX_ORDER_ASKS times and the
            # order still won't go through (an unanswerable loop is worse than
            # a handover).
            ask = _recoverable_order_ask(result.get("message") or "", order_data)
            asks_so_far = _recent_order_asks(db, session_id) if ask else 0
            if ask and asks_so_far < _MAX_ORDER_ASKS:
                confirm_msg = ask
                confirm_meta["recoverable"] = True
                confirm_meta["order_ask_attempt"] = asks_so_far + 1
            else:
                if ask:
                    logger.info("AI order: asked %s times without success for session %s — handing over",
                                asks_so_far, session_id)
                    confirm_msg = (
                        "Aapki details mil gayi hain 🙏 Order place karne me ek choti si dikkat aa rahi hai — "
                        "hamari team turant aapse yahin connect karegi."
                    )
                _mark_session_urgent_for_human(db, session_id)
        confirm_wa_id = None
        try:
            confirm_wa_resp = await send_text_message(phone, confirm_msg)
            confirm_wa_id = _wa_message_id(confirm_wa_resp)
        except Exception as exc:
            logger.error("Order confirm send failed %s: %s", phone, exc)
            confirm_meta = {
                **confirm_meta,
                "wa_send_status": "failed",
                "error": str(exc),
            }
        save_message(
            db,
            session_id,
            "system",
            confirm_msg,
            wa_message_id=confirm_wa_id,
            meta=confirm_meta,
        )

        if result.get("success") and order_id and not result.get("duplicate"):
            # Email the customer + admin (sales@mtm-store.com) — off-thread so
            # SMTP latency never blocks the chat reply. No-op if SMTP unset.
            try:
                asyncio.create_task(asyncio.to_thread(_email_order_bg, order_id))
            except Exception as exc:
                logger.warning("order email scheduling failed for %s: %s", order_id, exc)
            try:
                from services.order_notification_poller import notify_order_created_and_mark

                await notify_order_created_and_mark(
                    order_id=order_id,
                    phone=phone,
                    customer_name=customer_name,
                    amount=amount_str,
                    address_line=order_data.get("address", ""),
                    payment_status=result.get("payment_status", "pending"),
                    source="ai_order",
                    # True → also send the payment link text + payment QR image
                    # after the pending template (customer can pay immediately).
                    send_followup_messages=True,
                )
            except Exception as exc:
                logger.error("notify_order_created failed %s: %s", phone, exc)

        return confirm_msg

    except Exception as exc:
        db.rollback()
        logger.exception("handle_inbound: AI order placement crashed for session=%s: %s", session_id, exc)
        _mark_session_urgent_for_human(db, session_id)
        fallback = (
            "Aapki details mil gayi hain 🙏 Order place karne me ek choti si dikkat aa gayi — "
            "hamari team turant aapse yahin connect karegi."
        )
        # Tag with ai_failure markers so it shows on the dashboard AI-failure log.
        await _send_text_and_save_ai(
            db,
            session_id,
            phone,
            fallback,
            meta={
                "flow": "ai_failure",
                "ai_failure": True,
                "error_response": f"AI order placement crashed: {exc}",
                "order_data": order_data,
            },
            log_label="AI order fallback",
        )
        return fallback


async def handle_inbound_message(
    db: Session,
    phone: str,
    text_body: str,
    contact_name: str = "",
    wa_message_id: Optional[str] = None,
    reply_to_wa_id: str = "",
    prior_turn_note: str = "",
    already_saved: bool = False,
) -> str:
    """The whole inbound pipeline for one customer turn.

    `already_saved` is the customer chat app's Staff thread: its route has
    already stored the message (with media/reply meta) and `phone` is the
    thread's 'st:<mobile>' key, kept as-is so the session lookup finds the app
    thread rather than the customer's WhatsApp chat. Replies still go through
    the normal send helpers, whose WhatsApp call is a no-op for 'st:' phones.

    `prior_turn_note` is set when this turn arrived as something richer than text
    — a PHOTO (handle_inbound_media) or a WhatsApp CATALOGUE ORDER
    (handle_inbound_order). Those handlers have already saved the customer's real
    message and `text_body` is that message rewritten as the customer's words;
    the note is the directive telling the model what it is actually looking at.
    It also means "the message row already exists" — saving it again would put a
    duplicate text bubble in the transcript beside the image or the order card."""
    if not str(phone).startswith(("md:", "st:")):
        phone = normalize_phone(phone)
    session    = get_or_create_session(db, phone, contact_name)
    session_id = session["id"]

    # ── Dedup ──────────────────────────────────────────────────────────────────
    if wa_message_id and not already_saved:
        existing = db.execute(
            text("SELECT id FROM chat_messages WHERE wa_message_id = :wid"),
            {"wid": wa_message_id},
        ).fetchone()
        if existing:
            logger.info("Duplicate WA message %s — skipping", wa_message_id)
            return ""

    # If the customer quote-replied to an older message, record it on the user
    # message so the dashboard shows the tag and the AI knows the context.
    quoted = _resolve_quoted_message(db, reply_to_wa_id, session_id=session_id)
    if not prior_turn_note and not already_saved:
        save_message(
            db, session_id, "user", text_body, wa_message_id=wa_message_id,
            meta=({"reply_to": quoted} if quoted else None),
        )

    # The accounts number is staff, not a customer: its only job is to confirm
    # payments by quote-replying "received", so it never reaches the AI.
    from services.payment_receipt_service import ACCOUNTS_PHONE, handle_accounts_reply
    if phone == ACCOUNTS_PHONE:
        from services.admin_order_service import is_admin_order, place_admin_order
        if is_admin_order(text_body):
            from services.payment_receipt_service import _reply_to_accounts
            await _reply_to_accounts(db, session_id, phone, await place_admin_order(db, text_body))
            return ""
        from services import admin_bill_service
        if await admin_bill_service.handle_text(db, session_id, phone, text_body, reply_to_wa_id):
            return ""
        from services.admin_serial_service import is_serial_entry, place_serial_entry
        if is_serial_entry(text_body):
            from services.payment_receipt_service import _reply_to_accounts
            await _reply_to_accounts(db, session_id, phone, place_serial_entry(db, text_body))
            return ""
        await handle_accounts_reply(db, session_id, phone, text_body, quoted)
        return ""

    # Whitelisted regular customers can order in the admin's typed format.
    from services.admin_order_service import FORMAT_ORDER_PHONES, customer_order_text
    if phone[-10:] in FORMAT_ORDER_PHONES and (order_text := customer_order_text(text_body)):
        from services.admin_order_service import place_admin_order
        from services.payment_receipt_service import _reply_to_accounts
        await _reply_to_accounts(db, session_id, phone,
                                 await place_admin_order(db, order_text, sender_mobile=phone))
        return ""

    # STOP to a review request: record the opt-out and acknowledge, even in human
    # mode. Order notices are untouched (orders.send_whatsapp is not changed).
    from services.review_requests import handle_opt_out, opt_out_ack
    if handle_opt_out(db, session_id, phone, text_body):
        ack = opt_out_ack(db, text_body)
        try:
            wa_resp = await send_text_message(phone, ack)
            save_message(db, session_id, "system", ack,
                         wa_message_id=((wa_resp or {}).get("messages") or [{}])[0].get("id"),
                         meta={"flow": "review_opt_out"})
        except Exception:
            logger.warning("Review opt-out ack failed for session %s", session_id, exc_info=True)
        return ""

    if session.get("is_human"):
        logger.info("Human mode ON for session %s — skipping AI", session_id)
        return ""

    # ── Debounce: wait for the customer to finish typing a burst of 2-3 messages
    #    so the AI reads them together and replies once. Each incoming message
    #    registers as the latest and waits; only the LAST one proceeds, the rest
    #    return after saving. The winner rebuilds text_body from all the unanswered
    #    user messages. (WhatsApp doesn't deliver typing events, so this is how we
    #    "wait for typing".)
    if _INBOUND_DEBOUNCE > 0 and wa_message_id:
        _INBOUND_LATEST[session_id] = wa_message_id
        # Tell the dashboard the AI is about to respond (typing bubble).
        _emit_typing(session_id)
        await asyncio.sleep(_INBOUND_DEBOUNCE)
        if _INBOUND_LATEST.get(session_id) != wa_message_id:
            return ""   # a newer message in the burst will handle the batch
        batched = _collect_unanswered_user_text(db, session_id)
        if batched:
            text_body = batched

    # ── Build history for context (exclude the user turn we just saved) ────────
    history = get_conversation_history(db, session_id, limit=40)
    if history and history[-1]["role"] == "user" and history[-1]["content"] == text_body:
        history_for_context = history[:-1]
    elif prior_turn_note and history and history[-1]["role"] == "user" \
            and history[-1]["content"].startswith(("[media:", "[catalogue_order]")):
        # This turn IS that photo / catalogue order — text_body is its reading.
        # Leaving the stub in would describe the same thing to the model twice,
        # in two wordings, which reads as two separate messages.
        history_for_context = history[:-1]
    else:
        history_for_context = history

    # NOTE: no language menu anymore — language is auto-detected. (Previously a
    # bare number like a quantity "2" was misread as a language choice.)

    # Auto-detect language from the customer's message (script + typed words) —
    # no language menu is shown.
    preferred_language = session.get("preferred_language") or ""
    if prior_turn_note:
        # text_body here is OUR wording (a vision reading, or an order summary),
        # not the customer's, so detecting the language from it would answer every
        # photo and every catalogue order in English. Carry the language the
        # customer has actually been typing in.
        language = preferred_language or _chat_language(db, session_id)
    else:
        language = preferred_language or _infer_language(text_body)

    # ── Customer context — fetched ONCE, up front, so every AI-composed reply
    #    below (order lookups, escalations, nudges, general chat) can be
    #    personalised and none of them silently lose this layer. (DB-only lookup,
    #    no LLM cost.) ──────────────────────────────────────────────────────────
    _early_cust_ctx = ""
    _has_pending_order = False
    _unpaid_orders: list[dict] = []
    try:
        from services.customer_rag import get_customer_context as _gcc, unpaid_orders as _uo
        _early_cust_ctx = _gcc(db, phone)
        _has_pending_order = "HAS A PENDING ORDER" in _early_cust_ctx
        # The unpaid orders WITH their SKUs — so "do they already own this?" is a
        # lookup, not something the model has to notice in a wall of context.
        if _has_pending_order:
            _unpaid_orders = _uo(db, phone)
    except Exception as _exc:
        logger.debug("Early customer context lookup failed: %s", _exc)

    # ── Menu selection — decode a numbered reply against the LAST menu shown ──
    # Deterministic and cheap (no LLM): fires only when the immediately-previous
    # bot message was a menu (flow="menu"), so a "2" after a quantity question is
    # never hijacked. A reply that doesn't parse falls through to free text —
    # menus assist, never gate.
    # A tagged reply is decoded against the menu it quotes; otherwise the last one.
    interaction_style = _get_interaction_style(db, session_id)
    _last_menu = _quoted_menu(db, quoted) or _pending_menu(db, session_id)
    if _last_menu:
        from services.menu_service import parse_menu_choice
        _choice = parse_menu_choice(text_body, _last_menu)
        if _choice:
            logger.info("handle_inbound: menu choice %s/%s for session=%s",
                        _choice.get("_menu_id"), _choice.get("_key"), session_id)
            _routed = await _handle_menu_choice(
                db, session_id, phone, language, history_for_context, _choice, _early_cust_ctx,
            )
            if isinstance(_routed, str):
                return _routed
            if isinstance(_routed, dict) and _routed.get("rewrite"):
                text_body = _routed["rewrite"]

    # ── Explicit order ID shortcut (structural regex is fine here — it's format
    #    detection like "WIX#12345", not a semantic judgment call). The AI composes
    #    the actual reply from real ORDER FACTS, found or not — never a canned string,
    #    so it can't dead-end even when it already has the right data.
    order_id = _extract_order_id_candidate(text_body, history_for_context)
    # "cancel 00042#00007" is a cancel, not a status lookup — let the cancel route have it.
    if order_id and not _is_cancel_request(text_body):
        facts = await build_order_facts_for_id(db, order_id)
        facts_ctx = _assemble_rag_context(_early_cust_ctx, text_body, extra=facts)
        status_reply = await generate_reply(history_for_context, text_body, language=language, extra_context=facts_ctx)
        if get_last_ai_failure_context():
            _mark_session_urgent_for_human(db, session_id)
        await _send_text_and_save_ai(
            db, session_id, phone, status_reply, log_label="Order ID lookup reply"
        )
        return status_reply

    # ── LLM understanding (intent + product the customer means + context ref) ──
    # The model extracts meaning from the conversation; the keyword classifier is
    # only a fallback so behaviour never regresses if the LLM call fails.
    current_product = _get_current_product(db, session_id)
    # Is the product in play ALREADY sitting on an unpaid order of theirs? Decided
    # here, before any routing, because the answer changes the route: the product
    # card and the order-collection path both have to stand down so the reply can
    # push the existing payment instead of starting the same order over.
    _unpaid_hit = _unpaid_item_match(
        _unpaid_orders, (current_product or {}).get("sku", ""), text_body,
    )
    if _unpaid_hit:
        logger.info("handle_inbound: session %s is asking about %s, already on UNPAID order %s",
                    session_id, _unpaid_hit["item"].get("sku") or _unpaid_hit["item"]["name"],
                    _unpaid_hit["order_id"])
    understanding = None
    try:
        from services.ai_service import understand_message
        understanding = await understand_message(
            text_body, history_for_context[-6:],
            current_product_name=(current_product or {}).get("name", ""),
            quoted=quoted,
        )
    except Exception as exc:
        logger.debug("understand_message call failed: %s", exc)

    # PRIMARY decision signals come from the LLM understanding. The keyword helpers
    # (_is_affirmative, _awaiting_personal_field, _is_cancel_request, _looks_like_greeting)
    # survive ONLY as a fallback for when the LLM call fails — so a customer's
    # spelling/typing style never has to be added to any list.
    cancel_request = False
    is_greeting = False
    if understanding:
        u_intent = understanding["intent"]
        llm_product_query = understanding.get("product_query") or ""
        refers_current = understanding.get("refers_to_current_product", False)
        wants_photo = understanding.get("wants_photo", False)
        is_affirmative = understanding.get("is_affirmative", False)
        is_greeting = understanding.get("is_greeting", False)
        field_answer = understanding.get("field_answer") or ""
        confidence = understanding.get("confidence", "medium")
        confirms_summary = understanding.get("confirms_order_summary", False)
        wants_more_items = understanding.get("wants_more_items", False)
        # Map the new intent labels onto the existing routing vocabulary.
        cancel_request = (u_intent == "cancel_request")
        intent = {"cod_inquiry": "general", "cancel_request": "general"}.get(u_intent, u_intent)
        # The customer is answering a field the agent asked for → treat as awaiting_field.
        awaiting_field = bool(field_answer)
        # Kept un-remapped (unlike `intent` above) so the policy-check safety net
        # can gate on the LLM's original label even after cod_inquiry/cancel_request
        # get folded into "general" for routing purposes.
        raw_intent = u_intent
    else:
        # ── Fallback: LLM unavailable → keyword heuristics (degraded mode) ──
        intent = await classify_intent(text_body, history_for_context[-5:])
        llm_product_query = ""
        refers_current = False
        wants_photo = False
        is_affirmative = _is_affirmative(text_body)
        is_greeting = _looks_like_greeting(text_body)
        field_answer = ""
        confidence = "medium"
        confirms_summary = False
        wants_more_items = False
        cancel_request = _is_cancel_request(text_body)
        awaiting_field = _awaiting_personal_field(history_for_context)
        raw_intent = intent

    # ── Direct order: a returning customer names the product(s) and quantity in
    # one message ("Order / DaSh antenna / Qty=4"). Live, Necola 23 Oct: that read
    # as a quantity ANSWER, which switches the product and cart routes off, so the
    # bot asked "kitne pieces?" again. The understanding layer lists the lines, the
    # cart is built here, and the reply goes straight to the summary — saved
    # address, the 1/2/3 menu, and the summary judge places it. Retail prices (the
    # team edits a wholesale price on the order later), so no Wholesale Agent.
    _direct = None
    # (llm_product_query: THIS message names a product — a bare "4" answering
    # "kitne pieces?" also comes back with order_lines, and must not rebuild the cart.)
    if (understanding and u_intent == "place_order" and understanding.get("order_lines") and llm_product_query
            and _early_cust_ctx and "New customer" not in _early_cust_ctx and not _unpaid_hit):
        try:
            _direct = await _direct_order_cart(understanding["order_lines"])
        except Exception as exc:
            logger.warning("direct order failed for session %s: %s", session_id, exc)
    if _direct:
        logger.info("direct order: session %s → %s (no qty: %s)",
                    session_id, order_cart.skus(_direct[0]), _direct[1])

    # ── Wholesale Agent: decide the MODE before any product routing ────────────
    # This has to happen here, not later. The first live bulk enquiry ("30 pcs
    # Mantra L1 price ?") was answered with retail pricing because the decision
    # sat further down and keyed off `current_product`, which still held the
    # PREVIOUS product — the one the customer had just moved on from. It also
    # never ran at all on the product-browse path, which returns early to ask
    # "is this the product you mean?".
    #
    # So: resolve the SKU this message is actually about, decide once, and record
    # the mode on the session. Everything downstream reads the mode.
    _ws_mode = False
    _ws_sku = ""
    _ws_qty = 0
    _ws_bulk_handover = None
    _ws_name = (current_product or {}).get("name", "")
    # The ONLY thing that moves the ladder down a rung. No LLM read = no push-back:
    # a missed haggle re-quotes the same price, a false one gives away margin.
    _ws_pushback = bool((understanding or {}).get("is_price_pushback"))
    if not _direct:
        try:
            from services import wholesale_agent as wsa
            _ws_sku = (current_product or {}).get("sku") or ""
            _ws_msg_qty = (understanding or {}).get("quantity")
            if not _ws_msg_qty:
                # The LLM is the primary reader of quantity, but it is ONE call — a
                # timeout or a 429 returned None and the bulk buyer dropped silently
                # back to retail pricing. "20 pcs" is not a judgement call, so it does
                # not need a model to survive. Only fills a gap; a number the LLM did
                # extract always wins (it reads "ek dozen", this doesn't).
                _ws_msg_qty = wsa.quantity_in_text(text_body)
                if _ws_msg_qty:
                    logger.info("wholesale: quantity %s read from the text (LLM gave none), session=%s",
                                _ws_msg_qty, session_id)
            # A message that names a product ("30 pcs Mantra L1", "Mantra L1 price ??")
            # is about the NEW product; resolve it before deciding, or we price the old
            # one. Mid-negotiation a bare haggle keeps the deal — see switches_product.
            _ws_negotiating = bool(wsa.get_state(db, session_id)["sku"])
            if llm_product_query and wsa.switches_product(
                    _ws_negotiating, _ws_msg_qty, refers_current, _ws_pushback):
                # Keyword-first, like the retail path. Vectors alone sent a wholesaler's
                # "marfo l1" to a Feitian POS and "mfs 110 l1" to a Dell laptop (Necola,
                # 12 Oct) — and straight into a bulk handover for the wrong product.
                from services.ai_service import _extract_product_search_term, resolve_product_semantic
                from services.product_catalogue import search_products
                _ws_term = _extract_product_search_term(llm_product_query) or llm_product_query
                _ws_hits = await search_products(_ws_term, limit=1, fuzzy=True)
                _resolved_ws = _ws_hits[0] if _ws_hits else await resolve_product_semantic(_ws_term)
                if _resolved_ws and _resolved_ws.get("sku"):
                    _ws_sku = _resolved_ws["sku"]
                    _ws_name = _resolved_ws.get("name") or _resolved_ws.get("product") or _ws_name
            _ws_decision = wsa.evaluate_entry(
                db, session_id, phone, _ws_sku,
                msg_qty=_ws_msg_qty,
                qty_is_field_answer=(field_answer == "quantity"),
            )
            if _ws_decision["enter"]:
                _ws_mode = True
                _ws_qty = _ws_decision["qty"]
                from services.customer_category import WHOLESALER, update_customer_category
                update_customer_category(db, phone, WHOLESALER)
                _set_current_product(db, session_id, _ws_sku, _ws_name)
                current_product = {"sku": _ws_sku, "name": _ws_name}
                _wholesale_handover_notice(db, session_id, _ws_sku, _ws_qty, _ws_decision["reason"])
                logger.info("wholesale mode ON: session=%s sku=%s qty=%s reason=%s",
                            session_id, _ws_sku, _ws_qty, _ws_decision["reason"])
            elif _ws_decision.get("handover"):
                # Real bulk quantity, no price book for this product. The agent has no
                # floor to enforce, so nobody quotes: the chat goes to the sales team.
                _ws_bulk_handover = {"sku": _ws_sku, "qty": _ws_decision["qty"],
                                     "name": _ws_name}
        except Exception as _ws_exc:
            logger.warning("wholesale mode evaluation failed: %s", _ws_exc)

    # ── Route: bulk enquiry we have no wholesale price for → a human ───────────
    # Returns before any retail quote goes out. Letting the AI carry on would
    # answer a 50-piece enquiry at single-unit price, and letting it improvise a
    # bulk rate is the one thing the wholesale design forbids — the floor is
    # server-side precisely so no prompt can be talked past it.
    if _ws_bulk_handover:
        _bulk_qty = _ws_bulk_handover["qty"]
        _bulk_name = _ws_bulk_handover["name"] or _ws_bulk_handover["sku"]
        _mark_session_urgent_for_human(db, session_id)
        _bulk_no_pricebook_notice(db, session_id, _ws_bulk_handover["sku"], _bulk_qty)
        try:
            from services.customer_category import WHOLESALER, update_customer_category
            update_customer_category(db, phone, WHOLESALER)
        except Exception:
            logger.debug("bulk handover: customer category update failed", exc_info=True)
        reply = _bulk_handover_message(language, _bulk_qty, _bulk_name)
        await _send_text_and_save_ai(
            db, session_id, phone, reply,
            meta={"flow": "wholesale_no_pricebook", "flag": "urgent",
                  "sku": _ws_bulk_handover["sku"], "qty": _bulk_qty},
            log_label="bulk handover (no price book)",
        )
        logger.info("bulk handover: session=%s sku=%s qty=%s — no wholesale slab, sent to the team",
                    session_id, _ws_bulk_handover["sku"], _bulk_qty)
        return reply

    # ── Order cart, read once. A picked variant is recorded on it; a yes to the
    # cart summary places the order NOW — after the summary nothing may be asked
    # (no add-on question, no re-confirm), or the order sits unplaced.
    _cart = order_cart.load(db, session_id) if not _ws_mode else order_cart.empty()
    if _direct:
        _cart = _direct[0]
        # In a hurry: no variant / option / add-on pitch for this whole order —
        # `quick` rides on the cart, so later turns of it stay quiet too.
        _cart.update(quick=True, addons_offered=True)
        order_cart.save(db, session_id, _cart)
        _set_current_product(db, session_id, _cart["sku"], _cart.get("name", ""))
        current_product = {"sku": _cart["sku"], "name": _cart.get("name", "")}
    _variant_choice = (understanding or {}).get("variant_choice") or ""
    _vsku = _cart.get("sku") or (current_product or {}).get("sku") or ""
    if not _ws_mode and _variant_choice and _vsku:
        try:
            from services.ai_order_service import get_product_addons
            _picked = order_cart.match_variant(get_product_addons(_vsku, db)["variants"], _variant_choice)
            if _picked:
                if not _cart.get("sku"):
                    order_cart.set_main(_cart, _vsku, (current_product or {}).get("name", ""))
                order_cart.set_variant(_cart, *_picked)
                order_cart.save(db, session_id, _cart)
                logger.info("cart: session %s variant %s = %s", session_id, *_picked)
        except Exception as exc:
            logger.warning("cart variant capture failed for session %s: %s", session_id, exc)

    if (not _ws_mode and _cart.get("sku") and _cart.get("shown") == order_cart.fingerprint(_cart)
            and not cancel_request and not (understanding or {}).get("cart_edit") and not wants_more_items
            and field_answer in ("", "confirmation")):
        # (A variant that CHANGED the cart already broke `shown`; a "haan" that merely
        # repeats the chosen option — seen in the replay — must still place.)
        _shown_text = _last_cart_summary(db, session_id)
        if _shown_text and await _summary_agreed(_shown_text, text_body, understanding):
            logger.info("handle_inbound: yes to the cart summary — placing session %s now", session_id)
            order_data = {**order_cart.details_from_summary(_shown_text), **order_cart.order_fields(_cart)}
            return await _place_chat_order(db, session_id, phone, order_data,
                                           history_for_context, text_body, _ws_mode)

    # ── Greeting → personalised, language-aware welcome (recognises returning
    #    customers from the orders DB; mirrors Hinglish/Hindi/English style). The
    #    LLM itself decides "is_greeting" — no keyword list; a message that greets
    #    AND asks for something (e.g. "hi, mujhe fingerprint scanner chahiye")
    #    correctly falls through to normal routing instead. ─────────────────────
    if is_greeting:
        # LOW-TYPING (options) customers — the default for unknown/new sessions —
        # get a warm opener + the numbered MAIN MENU instead of an open question.
        # Rural-market reality: selecting beats typing.
        if interaction_style != "text":
            from services.menu_service import build_main_menu
            _name_m = re.search(r"-\s([^\n—]+?)\s—", _early_cust_ctx or "")
            _known_name = (_name_m.group(1).strip() if _name_m else "").split()[0] if _name_m else ""
            hi = (language or "en").lower() != "en"
            if _known_name and "New customer" not in (_early_cust_ctx or ""):
                opener = (f"Namaste {_known_name} ji! 🙏 Wapas aane ke liye dhanyavaad."
                          if hi else f"Welcome back, {_known_name}! 🙏")
            else:
                opener = ("Namaste! 🙏 mTm DaSh Store me swagat hai."
                          if hi else "Hello! 🙏 Welcome to mTm DaSh Store.")
            menu_text, menu_meta = build_main_menu(language, opener=opener)
            await _send_text_and_save_ai(db, session_id, phone, menu_text,
                                         meta=menu_meta, log_label="greeting main menu")
            return menu_text
        try:
            from services.customer_rag import retrieve_admin_answers
            # Reuse the customer context already fetched above (avoids a duplicate
            # DB lookup). Admin-curated answers can enhance greetings too.
            cust_ctx = _early_cust_ctx
            admin_ans = retrieve_admin_answers(text_body, k=2)
            if admin_ans:
                cust_ctx = (cust_ctx + "\n\n" + admin_ans).strip() if cust_ctx else admin_ans
        except Exception:
            cust_ctx = ""
        from services.ai_service import generate_greeting
        first_contact = not any(t.get("role") == "assistant" for t in history_for_context)
        greeting = await generate_greeting(history_for_context, language=language,
                                           customer_context=cust_ctx, include_catalogue=first_contact)
        await _send_text_and_save_ai(
            db,
            session_id,
            phone,
            greeting,
            meta={"flow": "greeting"},
            log_label="Greeting",
        )
        return greeting

    logger.info(
        "handle_inbound: session=%s intent=%s awaiting_field=%s(%s) affirm=%s conf=%s refers=%s q=%r msg=%r",
        session_id, intent, awaiting_field, field_answer, is_affirmative, confidence,
        refers_current, llm_product_query, text_body[:60],
    )

    # ── Literacy signal (adaptive interaction style) ───────────────────────────
    # Fluent multi-word typing drifts the session toward 'text' (conversational);
    # bare numbers / very short non-answers drift toward 'options' (menus). Field
    # answers (a name, a pincode) carry no signal — everyone types those short.
    if not awaiting_field:
        _fluent = (understanding.get("fluent_typing") if understanding else None)
        if _fluent is None:
            _fluent = _fluent_typing(text_body)
        if _fluent:
            _bump_style(db, session_id, +1)
        elif len(text_body.split()) <= 2:
            _bump_style(db, session_id, -1)

    support_query = _is_support_query(text_body)

    # ── Route: order cancellation — hand over to a human urgently ──────────────
    # The escalation ACTION (silence the bot, flag urgent) stays deterministic —
    # only the acknowledgment TEXT is now AI-composed instead of a fixed string.
    # Step 2: our last message asked "cancel order X?" and they said yes (or asked
    # to cancel again — "haan cancel karo" can read as negative because of "cancel").
    _pending_cancel = _last_ai_meta(db, session_id)
    if _pending_cancel.get("flow") == "cancel_confirm" and (is_affirmative or cancel_request):
        _oid = _pending_cancel.get("order_id") or ""
        if _cancel_order_from_chat(db, _oid, text_body):
            reply = await generate_reply(
                history_for_context, text_body, language=language,
                extra_context=core_rules.text_for("dir_cancel_done", order_id=_oid),
            )
            await _send_text_and_save_ai(
                db, session_id, phone, reply,
                meta={"flow": "cancel_done", "order_id": _oid},
                log_label="Cancel done reply",
            )
            return reply
        cancel_request = True  # could not cancel (paid/shipped meanwhile) → human handoff below

    # Step 1: a cancel request for an order the bot may cancel itself → ask first.
    if cancel_request and _pending_cancel.get("flow") != "cancel_confirm" \
            and not _last_cart_summary(db, session_id):
        _targets = _cancellable_orders(db, phone)
        _named = [o for o in _targets if o["order_id"].lower() in text_body.lower()]
        _target = _named[0] if _named else (_targets[0] if len(_targets) == 1 else None)
        if _target:
            _desc = (f"order {_target['order_id']} — "
                     + ", ".join(f"{i['qty']} x {i['name']}" for i in _target["items"])
                     + f", total Rs {_target['total']:.0f}")
            reply = await generate_reply(
                history_for_context, text_body, language=language,
                extra_context=_assemble_rag_context(_early_cust_ctx, text_body, extra=core_rules.text_for(
                    "dir_cancel_confirm", order_id=_target["order_id"], order=_desc)),
            )
            await _send_text_and_save_ai(
                db, session_id, phone, reply,
                meta={"flow": "cancel_confirm", "order_id": _target["order_id"]},
                log_label="Cancel confirm ask",
            )
            return reply

    if cancel_request:
        reply = await generate_reply(
            history_for_context, text_body, language=language,
            extra_context=_assemble_rag_context(_early_cust_ctx, text_body,
                                                extra=core_rules.text_for("dir_cancel_handoff")),
        )
        # "nahi, theek hai sab" (= no changes) reads as a cancel, yet the model,
        # seeing the whole chat, answered with the order — place it (Necola, 12 Oct).
        _cancel_order = extract_order_json(reply) if _ws_mode else None
        if _cancel_order:
            return await _place_chat_order(db, session_id, phone, _cancel_order,
                                           history_for_context, text_body, _ws_mode)
        _mark_session_urgent_for_human(db, session_id)
        # Cancellations are a human handover too — same deterministic contact block.
        reply = f"{reply}\n\n{_support_footer(language)}"
        _run_policy_check_bg(session_id, reply, reason="cancel_request")
        await _send_text_and_save_ai(
            db,
            session_id,
            phone,
            reply,
            meta={"flow": "cancel_escalation", "flag": "urgent"},
            log_label="Cancel escalation reply",
        )
        return reply

    # ── Route: COD / cash-on-delivery question — explain prepaid-only policy ───
    # No special-cased reply here anymore: the system prompt already states the
    # prepaid-only policy, so a plain COD question just falls through to the
    # general AI reply below like any other FAQ — the policy-check safety net
    # (Stage B) watches these replies for drift.

    # ── Route: service / complaint — hand over to human urgently ───────────────
    # Guard: do NOT escalate when the customer is simply providing order details —
    # an address block or an answer to a field we just asked for ("Aapka address
    # kya hai?") can be mis-classified as service_request and wrongly escalated.
    # The escalation ACTION stays deterministic; only the acknowledgment TEXT is
    # now AI-composed instead of a fixed string.
    if (is_service_intent(intent) and not support_query
            and not awaiting_field and not _looks_like_address_block(text_body)):
        _mark_session_urgent_for_human(db, session_id)
        reply = await generate_reply(
            history_for_context, text_body, language=language,
            extra_context=_assemble_rag_context(_early_cust_ctx, text_body,
                                                extra=core_rules.text_for("dir_service_handoff")),
        )
        # Deterministic: every service escalation carries the official contact
        # block AND Solvo's WhatsApp line. The LLM intent classifier already
        # decided this is a device problem (no keyword triggers), and Solvo is
        # where the troubleshooting knowledge lives — so it goes out every time,
        # not only to customers we can match to a past order.
        reply = f"{reply}\n\n{_support_footer(language, include_wa_link=True)}"
        await _send_text_and_save_ai(
            db,
            session_id,
            phone,
            reply,
            meta={"flow": "service_escalation", "flag": "urgent"},
            log_label="Service escalation reply",
        )
        return reply

    # ── Confirmed model → share photo + card + CTA ─────────────────────────────
    # Runs regardless of intent: a bare "yes"/"haan"/"photo bhejo" often classifies
    # as general, which previously skipped the share after a model confirmation.
    # NOTE: we deliberately do NOT gate this on `awaiting_field`. The model-confirm
    # prompt itself says "Confirm karein…", and "confirm" is a personal-field
    # marker, so `_awaiting_personal_field` falsely returns True here — which used
    # to skip the share and let the LLM reply with a text-only card (no photo).
    # A truthy `pending` (meta.flow == "product_confirm" + sku) is a precise signal
    # that we're confirming a model, so an affirmative MUST trigger the photo share.
    pending = _pending_product_confirm(db, session_id)
    if pending and (is_affirmative or wants_photo or _asks_for_media(text_body)):
        caption = await _share_confirmed_product(db, session_id, phone, pending.get("sku"),
                                                 language, history_for_context)
        if caption:
            return caption

    # ── Route: reply to a sent template (order_confirmation / payment_pending) ──
    # The customer is responding inside an existing order's context — do NOT start
    # or re-place an order. Confirm + reassure, or nudge payment. The flow-tag check
    # (_template_reply_context) is legitimate state — it reads OUR OWN saved meta,
    # not the customer's wording — so it stays; only the reply TEXT is now AI-composed,
    # and the gate uses the LLM's own is_affirmative instead of a separate keyword
    # yes/no detector.
    # Two independent signals for "they just agreed to the order summary", because
    # the AI does not always tag its summary with the marker (live chats show
    # summaries going out untagged, after which the customer's "sahi hai" was
    # misrouted and the order was never placed): the marker-tagged flow, OR the
    # understanding engine reading the agent's last message as the confirmation ask.
    # Computed here (not at its use below) so the routes in between can defer to it.
    _confirming_order_summary = confirms_summary or (
        is_affirmative and _pending_order_summary_confirm(db, session_id)
    )

    # A "haan" confirming a NEW order's summary must not be answered with an older
    # order's dispatch/payment ack — _template_reply_context scans back several
    # outbound turns, so a previous order's payment template can still be in range.
    if not awaiting_field and is_affirmative and not _confirming_order_summary:
        tctx = _template_reply_context(db, session_id)
        if tctx == "confirmed_dispatch":
            reply = await generate_reply(
                history_for_context, text_body, language=language,
                extra_context=_assemble_rag_context(_early_cust_ctx, text_body,
                                                    extra=core_rules.text_for("dir_dispatch_ack")),
            )
            await _send_text_and_save_ai(
                db,
                session_id,
                phone,
                reply,
                meta={"flow": "address_confirmed_ack"},
                log_label="confirmed-dispatch ack",
            )
            return reply
        if tctx == "payment_pending":
            reply = await generate_reply(
                history_for_context, text_body, language=language,
                extra_context=_assemble_rag_context(_early_cust_ctx, text_body,
                                                    extra=core_rules.text_for("dir_payment_nudge")),
            )
            _run_policy_check_bg(session_id, reply, reason="payment_pending_nudge")
            await _send_text_and_save_ai(
                db,
                session_id,
                phone,
                reply,
                meta={"flow": "payment_nudge"},
                log_label="payment-nudge",
            )
            return reply

    # ── Route: order management ────────────────────────────────────────────────
    # Ground the AI in the customer's REAL order data instead of guessing or
    # hitting a hardcoded dead-end — it composes the actual status/payment/dispatch
    # reply itself, found or not found, in its own words. No early return: this
    # only gathers facts and lets them flow into the general AI reply below, so a
    # follow-up question in the same turn still gets answered naturally.
    # Don't attach order facts when the customer is confirming the order summary
    # we just showed — that must go straight back to the AI to emit the order
    # JSON, not into an order-status/dispatch detour (see _pending_order_summary_confirm).
    _order_facts_context = ""
    if not awaiting_field and not _confirming_order_summary and is_order_management_intent(intent):
        _order_facts_context = await build_order_facts_for_phone(db, phone)

    # Pending-order gate below reuses _early_cust_ctx (fetched up top) to decide
    # whether to show a new product card — see "If the customer already has an
    # unpaid order" below.

    # ── Order cart: an item CHANGE is recorded, never read as a new product pick ──
    # (services/order_cart.py). Live chat 916392831290: accepting a combo add-on
    # went through product discovery, swapped the GPS out for the cable and asked
    # "Do you mean …?" again; "only the cable" later restarted the details
    # collection. Add-ons, items being ADDED, variant options and remove/keep-only
    # edits are settled here; the AI then answers with the updated cart.
    _cart_handled = bool(_direct)
    _cart_edit = (understanding or {}).get("cart_edit") or ""
    if (not _ws_mode and not _direct and not awaiting_field and current_product and current_product.get("sku")
            and (_cart_edit or wants_more_items or llm_product_query)):
        try:
            _cart_handled = await _apply_cart_event(
                db, session_id, _cart, current_product, text_body, llm_product_query,
                _cart_edit, wants_more_items, (understanding or {}).get("quantity"),
            )
            if _cart_handled:
                current_product = _get_current_product(db, session_id) or current_product
        except Exception as exc:
            logger.warning("cart event failed for session %s: %s", session_id, exc)
    if (not _ws_mode and not _direct and field_answer == "quantity" and _cart.get("sku")
            and order_cart.set_quantity(_cart, (understanding or {}).get("quantity"))):
        order_cart.save(db, session_id, _cart)

    # ── Route: product recognised → share photo + link + order CTA ─────────────
    # Fires for both "product_browse" and "place_order" intents: as soon as the
    # customer names a specific catalogue product, we share it like the manual
    # product share (card + photo + link) and invite them to order. If the
    # message names no real product (a detail answer / "haan"), generate_product_reply
    # returns None and we fall through to the AI to continue/place the order.
    # SKIP the product card path if the customer has a pending (unpaid) order — the
    # AI will remind them to pay instead of suggesting more products.
    address_block = _looks_like_address_block(text_body)
    non_product_query = _is_non_product_query(text_body)

    # ── Context reshare: customer asks about the CURRENT product without naming a
    # new one ("photo bhejo", "iska price", "share catalogue") → re-share its
    # card+photo instead of searching filler words. Driven by the LLM understanding.
    # Fires on a photo/details request for the current product, whatever the intent
    # label (these often classify as "general").
    #
    # ALSO fires when refers_current=True AND the LLM supplied a product_query —
    # this covers the case where the AI suggested a product conversationally (no
    # structured card was sent) so current_product is None but the LLM still knows
    # which product the conversation is about (e.g. "Epson Eco Tank → Full details
    # or image"). In that case we use the LLM query to resolve and share the card.
    _reshare_sku = current_product.get("sku") if current_product else None
    if (not awaiting_field and not non_product_query and not _cart_handled
            and refers_current and not _reshare_sku and llm_product_query
            and (wants_photo or intent in ("product_browse", "place_order", "general"))):
        from services.ai_service import generate_product_reply as _gpr
        _resolved = await _gpr(text_body, explicit_query=llm_product_query)
        if _resolved and _resolved.get("sku"):
            _reshare_sku = _resolved["sku"]
            _set_current_product(db, session_id, _resolved["sku"], _resolved.get("product", ""))

    # A photo request for the already-known product is unambiguous — but "not
    # llm_product_query" alone is NOT a reliable guard for it: understand_message
    # sometimes echoes the CURRENT product's own name into product_query even when
    # refers_current=True and the customer named nothing new (observed live for
    # "Kya mujhe or photo mil sakti he" — refers_current=True but product_query
    # got filled with the current product's name anyway). Trust refers_current
    # first; only fall back to requiring an empty product_query when it's False.
    # Previously requiring refers_current=True unconditionally let a bare "another
    # photo" request fall through to a plain generate_reply() call, which has no
    # photo to attach and would hallucinate a fake "sending your photo" text with
    # a made-up link instead of actually resending the image (reproduced live).
    _wants_current_photo = wants_photo and _reshare_sku and (refers_current or not llm_product_query)
    # A bare "haan" / "sahi hai" / "ok" agrees to move the ORDER forward — it is not
    # a request to see the card again. refers_current is true for those replies, so
    # without this guard the card gets re-shared instead, and the AI then re-opens
    # the confirmation ("Confirm karen?") → "ha" → card → … which is the live loop
    # where the customer confirmed three times and no order was ever placed.
    # Affirmatives fall through to the AI, which continues the order instead.
    _wants_current_details = (
        refers_current and not llm_product_query and _reshare_sku
        and not is_affirmative and not confirms_summary
        and intent in ("product_browse", "place_order")
    )
    if (not awaiting_field and not non_product_query and not _cart_handled
            and (_wants_current_photo or _wants_current_details)):
        from services.ai_service import product_card_by_sku, generate_order_cta
        share = await product_card_by_sku(_reshare_sku)
        if share and not (share.get("images") or []) and wants_photo:
            _log_ai_failure(db, session_id,
                            f"Photo requested but no image found for product "
                            f"{share.get('product')} (sku={_reshare_sku})",
                            extra={"sku": _reshare_sku})
        if share:
            logger.info("handle_inbound: context reshare of product %r (sku=%s)", share.get("product"), _reshare_sku)
            for img_url in (share.get("images") or [])[:2]:
                try:
                    wa_resp = await asyncio.wait_for(send_image_message(phone, img_url), timeout=10.0)
                    save_message(db, session_id, "ai", "[image] Product photo",
                                 wa_message_id=_wa_message_id(wa_resp),
                                 meta={"flow": "product_image", "media_type": "image",
                                       "mime_type": "image/jpeg", "media_url": img_url, "download_url": img_url})
                    await asyncio.sleep(0.3)
                except Exception as exc:
                    logger.error("context reshare image failed %s: %s", phone, exc)
            await _send_text_and_save_ai(
                db, session_id, phone, share["text"],
                meta={"flow": "product_confirm_share", "sku": _reshare_sku, "product": share.get("product", "")},
                preview_url=True,
                log_label="context reshare text",
            )
            return share["text"]

    # Pending-order gate: if the customer has an unpaid order AND has not yet chosen
    # a specific product in this conversation, redirect to the general AI (which
    # will remind them to pay). Once they have a current_product set (they are mid-
    # browse), let them continue so they can compare and eventually place a new order.
    # …and ALWAYS block it when the product they are on is the very item sitting
    # unpaid: having a current_product is normally the signal that they are mid-
    # browse and may legitimately order, but not when the browse is of something
    # they have already ordered and not paid for.
    _block_for_pending = _has_pending_order and (
        bool(_unpaid_hit) or not (current_product and current_product.get("sku"))
    )
    # Stop the re-confirm loop: once the current product's card was already shown and
    # the customer is NOT naming a new product (refers_current / affirmative), do NOT
    # re-enter product discovery — fall through to the AI for ORDER COLLECTION.
    _already_shared = bool(
        current_product and current_product.get("sku")
        and _product_already_shared(db, session_id, current_product["sku"])
    )
    _skip_for_collection = _already_shared and (refers_current or is_affirmative)
    # Confidence layer: if the LLM is UNSURE and the customer named no clear product
    # (e.g. a bare "Ek"/"5"/one-word reply), don't fire deterministic product
    # discovery — let the context-aware AI reply clarify instead of misrouting.
    _low_conf_ambiguous = (confidence == "low" and not llm_product_query)
    if (not awaiting_field and not address_block and not support_query and not _cart_handled
            and not non_product_query and not _block_for_pending and not _skip_for_collection
            and not _low_conf_ambiguous and not _ws_mode
            and intent in ("product_browse", "place_order")):
        logger.info("handle_inbound: %s intent — trying product card+photo for %r", intent, text_body[:60])
        share = None
        if share is None:
            # LLM-primary: if the understanding extracted NO specific product name,
            # the customer asked a general/recommendation question ("koi or model
            # he?", "SBI ke liye kya hai?") — defer to the AI (which recommends from
            # the catalogue + product FAQ) instead of fuzzy-matching raw text to a
            # wrong single product. Only keyword-fall-back when the LLM was down.
            if understanding and not llm_product_query:
                product_result = None
            else:
                product_result = await generate_product_reply(text_body, explicit_query=llm_product_query)
            if (product_result and not wants_photo
                    and product_result.get("sku")
                    and product_result["sku"] == (current_product or {}).get("sku")):
                # Naming the product already in play ("Morpho L1 ka 3 year price?") is a
                # question about it, not a new pick. Re-asking "Do you mean X?" here was
                # 45 redundant confirms in a month — let the AI answer it instead.
                logger.info("handle_inbound: %r is already the current product — no re-confirm",
                            product_result.get("product"))
                product_result = None
            if (product_result and product_result.get("sku")
                    and _is_exact_catalogue_name(text_body, product_result.get("product", ""))):
                # They typed / pasted the full catalogue name — that IS the pick.
                # Share it straight away instead of asking "Do you mean …?".
                logger.info("handle_inbound: exact catalogue name %r — sharing without confirm",
                            product_result.get("product"))
                _shared = (
                    await _share_product_with_next_menu(db, session_id, phone, product_result["sku"], language)
                    if interaction_style != "text" else
                    await _share_confirmed_product(db, session_id, phone, product_result["sku"],
                                                   language, history_for_context)
                )
                if _shared:
                    return _shared
            if product_result and product_result.get("sku"):
                # Specific model named → CONFIRM the model before sharing photo+card.
                _set_current_product(db, session_id, product_result["sku"], product_result.get("product", ""))
                _pname = product_result.get("product", "")
                if interaction_style != "text":
                    # Labeled 1/2 confirm for low-typing customers — reply "1" = yes.
                    from services.menu_service import build_confirm_menu
                    _q = (f"Kya aap *{_pname}* ki baat kar rahe hain?"
                          if (language or "en").lower() != "en"
                          else f"Do you mean *{_pname}*?")
                    confirm, _cmeta = build_confirm_menu(
                        _q, language,
                        extra_meta={"sku": product_result["sku"], "product": _pname},
                    )
                    await _send_text_and_save_ai(db, session_id, phone, confirm,
                                                 meta=_cmeta, log_label="Model confirm menu")
                    return confirm
                from services.ai_service import generate_model_confirm
                confirm = await generate_model_confirm(history_for_context, _pname, language=language)
                await _send_text_and_save_ai(
                    db,
                    session_id,
                    phone,
                    confirm,
                    meta={
                        "flow": "product_confirm",
                        "sku": product_result["sku"],
                        "product": _pname,
                    },
                    log_label="Model confirm",
                )
                return confirm
            if product_result:
                share = product_result   # category list (no sku) → show directly

        if share:
            text_msg = share["text"]
            images   = share.get("images") or []

            logger.info(
                "handle_inbound: product reply ready — %d image(s) to send for phone=%s",
                len(images), phone,
            )

            # PHOTO(S) FIRST, then details + purchase link. Customers were
            # ignoring the link when it arrived before the photo.
            for img_url in images[:3]:
                try:
                    logger.debug("handle_inbound: sending image url=%s to phone=%s", img_url[:80], phone)
                    wa_resp = await asyncio.wait_for(
                        send_image_message(phone, img_url),
                        timeout=10.0,
                    )
                    save_message(
                        db,
                        session_id,
                        "ai",
                        "[image] Product photo",
                        wa_message_id=_wa_message_id(wa_resp),
                        meta={
                            "flow": "product_image",
                            "media_type": "image",
                            "mime_type": "image/jpeg",
                            "media_url": img_url,
                            "download_url": img_url,
                        },
                    )
                    await asyncio.sleep(0.3)
                except asyncio.TimeoutError:
                    logger.warning("handle_inbound: image send timeout phone=%s url=%s", phone, img_url[:60])
                except Exception as exc:
                    logger.error("handle_inbound: image send failed phone=%s url=%s err=%s", phone, img_url[:60], exc)

            # Now the details + purchase link (after the photo).
            await _send_text_and_save_ai(
                db,
                session_id,
                phone,
                text_msg,
                preview_url=True,
                log_label="Product text",
            )

            # Separate, style + language matched message asking them to order
            # (only for a single-product share, not the category list).
            if images:
                try:
                    from services.ai_service import generate_order_cta
                    cta = await generate_order_cta(history_for_context, language=language,
                                                   product_name=share.get("product", ""))
                    if cta:
                        wa_resp = await send_text_message(phone, cta)
                        save_message(db, session_id, "ai", cta,
                                     wa_message_id=_wa_message_id(wa_resp), meta={"flow": "order_cta"})
                except Exception as exc:
                    logger.error("Order CTA send failed %s: %s", phone, exc)

            return text_msg

        logger.info("handle_inbound: product intent had no usable search term, falling through to AI reply")

    # Photo was requested but NO structured path actually sent an image — the LLM
    # reply below cannot attach photos, so log it for review instead of silently
    # letting the model claim "photo bhej raha hoon" without sending one.
    if wants_photo:
        _log_ai_failure(
            db, session_id,
            "Customer asked for a product photo but none was sent (no current product "
            f"resolved). msg={text_body[:120]!r}; current_product={(current_product or {}).get('name')}",
            extra={"wants_photo": True},
        )

    # ── Route: everything else → full AI reply (with customer + knowledge RAG) ──
    _product_hint = (current_product or {}).get("name") or ""
    # While we're collecting order details the customer's reply IS a form field —
    # a name, an address, a pincode, an email, a bare "ok". There is nothing to
    # look up, but the vector search always returned its closest few anyway and
    # pasted them in under "RELEVANT KNOWLEDGE (use for the answer)". Live traces:
    # "Ji" pulled 4kB about wireless keyboards, "201301" pulled cash-counting
    # machines, the customer's own address pulled GNSS receivers. That is noise
    # competing with the fields the model is supposed to be holding on to, so skip
    # the knowledge layer here and keep only who the customer is.
    #
    # A QUESTION is never skipped, even mid-collection: customers routinely ask
    # "aur iski warranty kitni hai?" while giving their address, and that has to be
    # answered, not swallowed. (The current product's full specs are injected
    # separately below either way — this only governs the similarity-search layer.)
    _skip_knowledge = (
        bool(awaiting_field)
        and not _asks_for_media(text_body)
        and not _looks_like_question(text_body)
    )
    try:
        if _early_cust_ctx:
            # Reuse the customer context already fetched above; only retrieve the knowledge/sales layers.
            rag_context = _assemble_rag_context(_early_cust_ctx, text_body, product_hint=_product_hint,
                                                skip_knowledge=_skip_knowledge)
        elif _skip_knowledge:
            rag_context = ""
        else:
            from services.customer_rag import build_rag_context
            rag_context = build_rag_context(db, phone, text_body)
    except Exception as exc:
        logger.warning("RAG context build failed: %s", exc)
        rag_context = ""
    # This turn arrived as a photo or a catalogue order, already read and written
    # out above. Say so, so the model answers the thing itself instead of
    # apologising for not being able to see it.
    if prior_turn_note and prior_turn_note.strip():
        rag_context = (rag_context + "\n\n" + prior_turn_note).strip() if rag_context else prior_turn_note
    # Make the AI aware of the quoted/tagged message the customer is replying to.
    if quoted and quoted.get("text"):
        who = "your earlier message" if quoted.get("sender") != "user" else "their own earlier message"
        quote_note = (
            f"NOTE: The customer is replying to {who}: \"{quoted['text']}\". "
            "Answer their new message in the context of that quoted message."
        )
        rag_context = (rag_context + "\n\n" + quote_note).strip() if rag_context else quote_note
    if _order_facts_context:
        rag_context = (rag_context + "\n\n" + _order_facts_context).strip() if rag_context else _order_facts_context

    # Whether an order actually got CREATED in this chat. The model was reading the
    # summary + the customer's "haan" out of the history and announcing "Aapka
    # order place ho gaya hai" when placement had in fact been rejected — the
    # policy checker flagged it twice on one live chat. This states it outright.
    _attempt_fact = _order_attempt_fact(db, session_id)
    if _attempt_fact:
        rag_context = (rag_context + "\n\n" + _attempt_fact).strip() if rag_context else _attempt_fact

    # The item they are asking about is already on an unpaid order of their own.
    # This goes in LAST of the order facts and carries the live pay link, so the
    # reply pushes that payment instead of re-collecting the same order.
    if _unpaid_hit:
        try:
            _unpaid_ctx = await _unpaid_same_item_context(db, phone, _unpaid_hit)
            rag_context = (rag_context + "\n\n" + _unpaid_ctx).strip() if rag_context else _unpaid_ctx
        except Exception as exc:
            logger.warning("unpaid same-item context failed for session %s: %s", session_id, exc)

    # ORDER STAGE — tell the model where this order actually stands, from session
    # state rather than leaving it to re-read 40 turns of history. Without it the
    # model kept re-summarising and re-asking "Confirm karen?" after the customer
    # had already said yes, and the order never got its JSON.
    _stage_directive = ""
    if _confirming_order_summary:
        _stage_directive = core_rules.text_for("dir_order_confirmed")
    elif _direct:
        _stage_directive = core_rules.text_for("dir_direct_order", missing=(
            f"The customer did not say how many of: {', '.join(_direct[1])} — ask ONLY that quantity now. "
            if _direct[1] else ""))
    elif wants_more_items:
        _stage_directive = core_rules.text_for("dir_order_more_items")
    if _stage_directive:
        rag_context = (rag_context + "\n\n" + _stage_directive).strip() if rag_context else _stage_directive
    # Lock the product identity as an explicit fact rather than leaving the model to
    # re-infer it from free-text history alone. Root cause of a real production bug:
    # after several tangential turns (warranty, photo, WhatsApp number, video call,
    # bulk pricing) with no structured product-card resend in between, the model
    # lost track of which product was in play and emitted the order JSON with
    # sku="" and product_name="5 pieces" (the quantity, not the product) — the order
    # then failed validation. current_product is already tracked deterministically
    # in chat_sessions; surface it every turn so the model can't drift on it.
    if current_product and current_product.get("sku"):
        product_lock = core_rules.text_for(
            "dir_product_lock",
            name=current_product.get("name"), sku=current_product.get("sku"),
        )
        if product_lock:
            rag_context = (rag_context + "\n\n" + product_lock).strip() if rag_context else product_lock

    # ── Wholesale Agent: the quote for this turn ──────────────────────────────
    # The MODE was decided at the top of the turn (see "Wholesale Agent: decide the
    # MODE"); all that is left is to compute the rung and hand the model the one
    # price it may quote. The floor stays server-side.
    if _ws_mode and _ws_sku and _ws_qty:
        try:
            from services import wholesale_agent as wsa
            _ws_block = wsa.build_context(db, session_id, _ws_sku, _ws_qty,
                                          (current_product or {}).get("name", ""),
                                          advance=_ws_pushback)
            if _ws_block:
                # Order matters: how-to-negotiate is read immediately BEFORE the
                # computed quote it governs, and anything the admin added to this
                # branch is read last, so it wins a contradiction with the built-ins.
                _ws_text = "\n\n".join(p for p in [
                    core_rules.text_for("ws_negotiation"),
                    _ws_block,
                    core_rules.text_for("ws_order_collection"),
                    core_rules.text_for("ws_escalation"),
                    *core_rules.custom_texts(core_rules.GROUP_WHOLESALE),
                ] if p)
                rag_context = (rag_context + "\n\n" + _ws_text).strip() if rag_context else _ws_text
        except Exception as _ws_exc:
            # A negotiation that cannot be priced must never break the reply.
            logger.warning("wholesale quote failed: %s", _ws_exc)

        # Inject the current product's FULL knowledge (specs, FAQ, delivery charge,
        # warranty, description) DETERMINISTICALLY — not via similarity search.
        # Spec questions arrive as "iski RAM kitni hai?" / "iska display size?" with
        # no product name in the message, so vector retrieval over the message text
        # can never surface the right product doc (live-verified failure). We know
        # exactly which product is in play; give the model its ground truth directly.
        try:
            from services.product_catalogue import get_catalogue, get_product_detail_cached
            from services.knowledge_ingest import build_product_document
            _cat = await get_catalogue()
            _cp = next(
                (x for x in _cat if (x.get("sku") or "").strip() == current_product["sku"]), None
            )
            if _cp:
                _detail = await get_product_detail_cached(_cp.get("id"))
                _doc = build_product_document(_cp, detail=_detail)
                if _doc:
                    details_block = core_rules.text_for("ret_product_details_header") + "\n" + _doc
                    rag_context = (rag_context + "\n\n" + details_block).strip()
        except Exception as _exc:
            logger.warning("current-product details injection failed: %s", _exc)

    # Surface this product's real variant sub-options / combo add-ons (if any —
    # most products have neither, so this is a no-op most of the time). Only
    # instruct the AI to actually MENTION them on the turn it hasn't already
    # done so in this session; live chats have shown the model can't reliably
    # track "did I already ask this?" from history alone across many turns.
    _addon_suggest_sku = None
    if current_product and current_product.get("sku") and not _cart.get("quick"):
        from services.ai_order_service import get_product_addons
        _addons = get_product_addons(current_product["sku"], db)
        if _addons["variants"] or _addons["combos"]:
            addon_lines = [
                core_rules.text_for("dir_addons_header", product=current_product.get("name"))
            ]
            for v in _addons["variants"]:
                prices = v.get("prices") or {}
                opts = ", ".join(
                    f"{o} (+₹{prices[o]:,.0f})" if prices.get(o) else f"{o} (included)"
                    for o in (v.get("options") or [])
                )
                addon_lines.append(f'- Variant "{v.get("name")}": {opts}')
            for c in _addons["combos"]:
                addon_lines.append(
                    f'- Combo add-on: "{c["name"]}" (sku {c["sku"]}) — bundle price ₹{c["combo_price"]:,.0f} '
                    "if added to this order"
                )
            if _addon_suggestion_already_sent(db, session_id, current_product["sku"]):
                addon_lines.append(core_rules.text_for("dir_addons_asked"))
            else:
                addon_lines.append(core_rules.text_for("dir_addons_suggest"))
                _addon_suggest_sku = current_product["sku"]
            addon_block = "\n".join(line for line in addon_lines if line)
            rag_context = (rag_context + "\n\n" + addon_block).strip() if rag_context else addon_block

    # The order as the system holds it, priced by the same function that bills it.
    if not _ws_mode and _cart.get("sku"):
        _cart_block = order_cart.prompt_block(_cart, db)
        if _cart_block:
            rag_context = (rag_context + "\n\n" + _cart_block).strip() if rag_context else _cart_block

    # Adaptive style directive — the "smart options" layer. For low-typing
    # customers every finite-answer question the AI asks becomes a short numbered
    # list they can answer with one digit.
    if interaction_style != "text":
        style_directive = core_rules.text_for("dir_interaction_style")
        if style_directive:
            rag_context = (rag_context + "\n\n" + style_directive).strip() if rag_context else style_directive

    ai_reply = await generate_reply(history_for_context, text_body, language=language, extra_context=rag_context)
    ai_failure_context = get_last_ai_failure_context()
    if ai_failure_context:
        _mark_session_urgent_for_human(db, session_id)

    # ── Knowledge-gap capture: the AI deflected to "confirm with the team" ⇒ the
    # requested info is missing from our knowledge. Log it (deduped) so the admin
    # sees it on the Knowledge page and can add the answer — live immediately.
    try:
        if re.search(r"(team|टीम)\s*(se|से)?\s*(check|confirm|पूछ|puch)|confirm.{0,25}(with|from)\s+(the\s+)?team",
                     ai_reply, re.IGNORECASE):
            from services.knowledge_gaps import log_gap, KIND_INFO_MISSING
            log_gap(text_body, kind=KIND_INFO_MISSING, session_id=session_id,
                    product_hint=(current_product or {}).get("name", ""))
    except Exception:
        pass

    # ── Check if AI produced a complete order JSON ─────────────────────────────
    order_data = extract_order_json(ai_reply)
    if order_data:
        return await _place_chat_order(db, session_id, phone, order_data,
                                       history_for_context, text_body, _ws_mode)

    # ── Normal AI reply ────────────────────────────────────────────────────────
    from services.ai_service import get_last_ai_usage
    _usage = get_last_ai_usage() or {}
    _reply_meta = {**(ai_failure_context or {}), **_usage}
    if _addon_suggest_sku:
        _reply_meta["addon_suggested_sku"] = _addon_suggest_sku
    # Persist the un-remapped intent label (e.g. "cod_inquiry") so it can be
    # counted later — the classifier already computes this for routing, this
    # just stops it being thrown away. Feeds the daily chat-summary digest.
    if raw_intent:
        _reply_meta["raw_intent"] = raw_intent

    clean_reply = ai_reply.strip()

    # The AI tags its order-summary confirmation message with this marker (per its
    # system prompt) — strip it before the customer sees it, and record the flow
    # so the customer's next "yes/sahi hai" reply is recognised deterministically.
    if _ORDER_SUMMARY_MARKER in clean_reply:
        clean_reply = clean_reply.replace(_ORDER_SUMMARY_MARKER, "").strip()
        _reply_meta["flow"] = "order_summary_confirm"

    # Installation / driver / RD-service / "kaise use karein" questions are
    # answered here from the training doc rather than escalated (see
    # _is_support_query), so the service-escalation footer above never runs for
    # them — which left the one place that genuinely needs Solvo without his
    # link. Append it to the answer instead of handing the turn to a human.
    if support_query and "flow" not in _reply_meta:
        _wa_line = support_wa_line(language)
        if _wa_line and _SUPPORT_WA_LINK not in clean_reply:
            clean_reply = f"{clean_reply}\n\n{_wa_line}"
            _reply_meta["support_wa_link"] = True

    if raw_intent in _POLICY_SENSITIVE_INTENTS:
        _run_policy_check_bg(session_id, clean_reply, reason=raw_intent)

    # An order summary carries the CART's lines, not the model's own arithmetic —
    # and remembering exactly what was shown is what lets the order be built from
    # the cart when the customer agrees (order_cart.reconcile).
    _is_summary = order_cart.looks_like_summary(clean_reply)
    _cp = current_product or {}
    if (_is_summary and not _ws_mode and not _cart.get("sku") and _cp.get("sku")
            and set(re.findall(r"[0-9a-z]+", _cp.get("name", "").lower())[:3]) <= _tokens(clean_reply)):
        # The summary is about the product in play but no step put it in the cart
        # (e.g. picked conversationally) — it is the order.
        order_cart.set_main(_cart, _cp["sku"], _cp.get("name", ""))
    _main_addons, _has_addons = None, False
    if not _ws_mode and _cart.get("sku"):
        from services.ai_order_service import get_product_addons
        _main_addons = get_product_addons(_cart["sku"], db)
        _has_addons = bool(_main_addons["variants"] or _main_addons["combos"])
        if _has_addons and not _cart.get("addons_offered") and (
                _cart.get("variants") or _cart.get("add_ons")
                or (not _is_summary and order_cart.mentions_addons(clean_reply, _main_addons))):
            _cart["addons_offered"] = True
            order_cart.save(db, session_id, _cart)
    _missing = order_cart.missing_fields(clean_reply) if _is_summary else []
    if _missing:
        # A "summary" full of placeholders is a question for details, not
        # something to confirm — ask for exactly what's missing instead.
        _priced = order_cart.priced(_cart, db) if (not _ws_mode and _cart.get("sku")) else None
        clean_reply = ((order_cart.lines_text(_priced, _cart) + "\n\n") if _priced else "") \
            + order_cart.ask_missing(_missing, language)
        _reply_meta["summary_placeholders"] = _missing
    elif _is_summary and not _ws_mode and _cart.get("sku") and _has_addons and not _cart.get("addons_offered"):
        # Add-ons are settled BEFORE the summary: a "haan" to the summary places
        # the order at once, so it must not leave an add-on question open.
        clean_reply = order_cart.addon_question(_main_addons, language)
        _cart["addons_offered"] = True
        order_cart.save(db, session_id, _cart)
        _reply_meta["addon_question"] = _cart["sku"]
    elif _is_summary and not _ws_mode and _cart.get("sku"):
        _priced = order_cart.priced(_cart, db)
        _body = order_cart.strip_addon_lines(clean_reply, _main_addons) if _main_addons else clean_reply
        _rewritten = order_cart.rewrite_summary(_body, order_cart.lines_text(_priced, _cart)) \
            if _priced else None
        if _rewritten:
            from services.menu_service import build_order_confirm_menu
            clean_reply, _menu_meta = build_order_confirm_menu(_rewritten, language)
            _reply_meta.update(_menu_meta)
            _cart["shown"] = order_cart.fingerprint(_cart)
            order_cart.save(db, session_id, _cart)
            _reply_meta["cart_summary"] = order_cart.skus(_cart)

    await _send_text_and_save_ai(
        db,
        session_id,
        phone,
        clean_reply,
        meta=_reply_meta or None,
        log_label="WA reply",
    )

    return ai_reply


# ─────────────────────────────────────────────────────────────────────────────
# Outbound notification helpers
# ─────────────────────────────────────────────────────────────────────────────

async def notify_order_created(
    db: Session,
    phone: str,
    order_id: str,
    customer_name: str = "",
    amount: str = "",
    address_line: str = "",
    payment_status: str = "pending",
    send_followup_messages: bool = True,
) -> dict:
    report = {
        "order_id": order_id,
        "payment_status": payment_status,
        "order_template_sent": False,
        "payment_template_sent": False,
        "payment_template_button_sent": False,
        "payment_link_sent": False,
        "payment_qr_sent": False,
        "errors": [],
    }
    phone = normalize_phone(phone)
    if not phone:
        logger.warning("notify_order_created skipped — missing phone for order %s", order_id)
        report["skipped"] = "missing_phone"
        return report

    session    = get_or_create_session(db, phone)
    session_id = session["id"]
    # Only a confirmed payment skips the payment-pending template. Everything else
    # — including "pending" and "pending_verification" (customer claims paid but
    # not yet verified) — gets the payment-pending template + pay link/QR.
    status_norm = (payment_status or "").lower()
    is_paid     = status_norm in ("paid", "success", "accepted")

    if is_paid:
        try:
            wa_resp = await send_order_confirmation(
                to=phone,
                customer_name=customer_name or "Customer",
                order_id=order_id,
                amount=amount or "—",
            )
            save_message(
                db, session_id, "system",
                f"[template:order_confirmation] {customer_name} / {order_id} / {amount}",
                wa_message_id=_wa_message_id(wa_resp),
                meta={"order_id": order_id, "flow": "order_confirmation_template", "payment": "paid"},
            )
            report["order_template_sent"] = True
        except Exception as exc:
            logger.error("order_confirmation template failed for %s: %s", phone, exc)
            report["errors"].append(f"order_confirmation_template:{exc}")

        if send_followup_messages and address_line:
            body = (
                f"📦 Delivery address on file:\n{address_line}\n\n"
                "Reply *YES* to confirm, or send your corrected address."
            )
            save_message(
                db, session_id, "system", body,
                meta={"order_id": order_id, "flow": "address_confirm"},
            )
            try:
                await send_text_message(phone, body)
            except Exception as exc:
                logger.error("Address nudge failed for %s: %s", phone, exc)
                report["errors"].append(f"address_nudge:{exc}")

    else:
        payment_link = None
        pay_link = ""
        payment_button_value = ""
        try:
            payment_link = await create_payment_link_details(
                order_id=order_id,
                amount=parse_amount(amount),
                name=customer_name or "Customer",
                phone=phone,
            )
            pay_link = payment_link.get("short_url") or ""
            if not pay_link:
                raise PaymentLinkError("No payment link returned")
            payment_button_value = build_payment_template_button_value(order_id, pay_link)
            report["payment_url"] = pay_link
            report["razorpay_payment_link_id"] = payment_link.get("id")
            report["payment_button_value"] = payment_button_value
        except PaymentLinkError as exc:
            logger.error("Razorpay payment link creation failed for %s order %s: %s", phone, order_id, exc)
            report["errors"].append(f"payment_link_create:{exc}")
            save_message(
                db, session_id, "system",
                f"[payment_link_create_failed] {order_id}: {exc}",
                meta={"order_id": order_id, "flow": "payment_link_create_failed", "error": str(exc)},
            )
        except Exception as exc:
            logger.error("Payment link preparation failed for %s order %s: %s", phone, order_id, exc)
            report["errors"].append(f"payment_link_prepare:{exc}")
            save_message(
                db, session_id, "system",
                f"[payment_link_prepare_failed] {order_id}: {exc}",
                meta={"order_id": order_id, "flow": "payment_link_prepare_failed", "error": str(exc)},
            )

        payment_template_components = [{
            "type": "body",
            "parameters": [
                {"type": "text", "text": customer_name or "Customer"},
                {"type": "text", "text": order_id},
                {"type": "text", "text": "your order"},
                {"type": "text", "text": amount or "—"},
            ],
        }]
        payment_template_components_with_button = payment_template_components
        if payment_button_value:
            payment_template_components_with_button = [
                *payment_template_components,
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": "0",
                    "parameters": [{"type": "text", "text": payment_button_value}],
                },
            ]

        try:
            wa_resp = await send_template_message(
                to=phone,
                template_name=_TEMPLATE_PAYMENT_PENDING,
                language="en",
                components=payment_template_components_with_button,
            )
            save_message(
                db, session_id, "system",
                f"[template:payment_pending] {customer_name} / {order_id} / {amount}",
                wa_message_id=_wa_message_id(wa_resp),
                meta={
                    "order_id": order_id,
                    "flow": "payment_pending_template",
                    "payment": "pending",
                    "payment_url": pay_link,
                    "payment_button_value": payment_button_value,
                    "payment_button": bool(payment_button_value),
                },
            )
            report["payment_template_sent"] = True
            report["payment_template_button_sent"] = bool(payment_button_value)
        except Exception as exc:
            logger.error("payment_pending template with pay button failed for %s: %s", phone, exc)
            report["errors"].append(f"payment_pending_template_button:{exc}")
            try:
                wa_resp = await send_template_message(
                    to=phone,
                    template_name=_TEMPLATE_PAYMENT_PENDING,
                    language="en",
                    components=payment_template_components,
                )
                save_message(
                    db, session_id, "system",
                    f"[template:payment_pending] {customer_name} / {order_id} / {amount}",
                    wa_message_id=_wa_message_id(wa_resp),
                    meta={"order_id": order_id, "flow": "payment_pending_template", "payment": "pending"},
                )
                report["payment_template_sent"] = True
            except Exception as fallback_exc:
                logger.error("payment_pending template fallback failed for %s: %s", phone, fallback_exc)
                report["errors"].append(f"payment_pending_template:{fallback_exc}")

        if not send_followup_messages:
            return report

        # The template (with pay button) is the immediate pay path. The pay-link
        # TEXT + QR image are sent after a delay so we don't bombard the customer
        # with 3-4 messages at once (confirmation + template + link + QR).
        if pay_link:
            asyncio.create_task(_send_payment_assets_later(
                phone, order_id, customer_name, amount, pay_link,
                payment_link.get("id"), _PAYMENT_ASSETS_DELAY,
            ))
            report["payment_assets_scheduled_in"] = _PAYMENT_ASSETS_DELAY

    return report


def _chat_language(db: Session, session_id: int) -> str:
    """Resolve the chat's language: the session's saved preferred_language, else
    inferred from the customer's most recent message. Defaults to 'en'."""
    try:
        pref = db.execute(
            text("SELECT preferred_language FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).scalar()
        if pref:
            return str(pref).lower()
        # Skip media stubs: what a photo shows is described in ENGLISH by the vision
        # model, so inferring the chat language from it would answer a Hindi
        # customer in English for the rest of the conversation.
        last_user = db.execute(
            text("SELECT message FROM chat_messages WHERE session_id = :sid AND sender = 'user' "
                 "AND message NOT LIKE '[media:%' ORDER BY timestamp DESC LIMIT 1"),
            {"sid": session_id},
        ).scalar()
        return _infer_language(last_user or "")
    except Exception:
        return "en"


def _payment_assets_text(language: str, upi_id: str, amount: str, order_id: str) -> tuple[str, str]:
    """Return (pay_msg, qr_caption) in the customer's language. English for 'en',
    Hinglish for everything else (the vast majority of chats are Hindi/Hinglish)."""
    amt = amount or "pending amount"
    if (language or "en").lower() == "en":
        pay_msg = (
            f"💳 To save Razorpay charges, make the payment directly via UPI ID or QR code:\n"
            f"💳 Razorpay ke charges bachayein direct humare QR/UPI ID pr payment karein\n"
            f"UPI ID: {upi_id}\n"
            f"Amount: {amount}\n"
            f"Order: {order_id}\n\n"
            "We'll dispatch the same day once payment is received. Reply here if you need any help! 🙏"
        )
        qr_caption = (
            f"💸 Pay directly via UPI (saves the Razorpay convenience charge):\n"
            f"💸 QR Code pr Direct Payment karne se aapke razorpay charges bachenge:\n"
            f"UPI ID: {upi_id}\n"
            f"Amount: {amt}\n"
            f"Order: {order_id}"
        )
    else:
        pay_msg = (
            f"💳 Aapka order confirm karne ke liye payment complete karein — seedha UPI se bhejein:\n"
            f"UPI ID: {upi_id}\n"
            f"Amount: {amount}\n"
            f"Order: {order_id}\n\n"
            "Payment hote hi hum aaj hi dispatch kar denge. Koi help chahiye to yahan reply karein! 🙏"
        )
        qr_caption = (
            f"💸 Seedha UPI se payment karein (Razorpay convenience charge bachega):\n"
            f"UPI ID: {upi_id}\n"
            f"Amount: {amt}\n"
            f"Order: {order_id}"
        )
    return pay_msg, qr_caption


async def _send_payment_assets_later(
    phone: str, order_id: str, customer_name: str, amount: str,
    pay_link: str, payment_link_id: Optional[str], delay: int,
) -> None:
    """After `delay` seconds, send the pay-link text + QR image on a fresh DB
    session (the request session is long gone). Lost on a process restart, but the
    payment_pending template's pay button already covers the immediate path."""
    try:
        await asyncio.sleep(max(0, int(delay)))
    except Exception:
        pass
    from database import SessionLocal
    db = SessionLocal()
    try:
        session = get_or_create_session(db, phone)
        session_id = session["id"]

        # CRITICAL: re-check payment status before sending. This runs ~10 min after
        # the order was placed; if the customer already paid (e.g. via the Razorpay
        # button), the free-UPI pay-link + QR "bait" must NOT go out — it offends a
        # customer who just paid the Razorpay convenience fee. The scheduled task
        # can't be cancelled from the payment webhook, so we gate it here instead.
        if _order_is_paid(db, order_id):
            logger.info("payment assets skipped for %s — order already paid", order_id)
            save_message(
                db, session_id, "system", f"[payment_assets_skipped_paid] {order_id}",
                meta={"order_id": order_id, "flow": "payment_assets_skipped_paid"},
            )
            return

        _UPI_ID = os.getenv("STORE_UPI_ID", "mtm-store@axl")
        language = _chat_language(db, session_id)
        pay_msg, upi_caption = _payment_assets_text(language, _UPI_ID, amount, order_id)
        try:
            wa_resp = await send_text_message(phone, pay_msg, preview_url=False)
            save_message(db, session_id, "system", pay_msg, wa_message_id=_wa_message_id(wa_resp),
                         meta={"order_id": order_id, "flow": "payment_link",
                               "payment_url": pay_link, "razorpay_payment_link_id": payment_link_id})
        except Exception as exc:
            logger.error("delayed payment link send failed %s %s: %s", phone, order_id, exc)

        # Send a UPI QR for direct payment to mtm-store@axl (no Razorpay convenience
        # charge). This acts as a customer bait — they save the extra fee by scanning.
        _amt_str = parse_amount(amount)
        _upi_url = (
            f"upi://pay?pa={_UPI_ID}"
            f"&am={_amt_str:.2f}"
            f"&pn=mTm+DaSh+Store"
            f"&tn=Order+{order_id}"
            f"&cu=INR"
        )
        qr_url = build_payment_qr_url(_upi_url)
        razorpay_qr_id = None
        if qr_url:
            # QR message carries ONLY the UPI ID + order amount, in the chat's language.
            try:
                wa_resp = await send_image_message(phone, qr_url, caption=upi_caption)
                save_message(db, session_id, "system", f"[payment_qr] {order_id}",
                             wa_message_id=_wa_message_id(wa_resp),
                             meta={"order_id": order_id, "flow": "payment_qr", "payment_url": pay_link,
                                   "qr_url": qr_url, "upi_id": _UPI_ID,
                                   "razorpay_payment_link_id": payment_link_id,
                                   "razorpay_qr_id": razorpay_qr_id})
            except Exception as exc:
                logger.error("delayed UPI QR send failed %s %s: %s", phone, order_id, exc)
    finally:
        db.close()


async def notify_order_shipped(db: Session, phone: str, order_id: str, awb: str) -> None:
    if not order_allows_whatsapp(db, order_id):
        logger.info("notify_order_shipped skipped for %s — WhatsApp disabled on order", order_id)
        return

    phone = normalize_phone(phone)
    if not phone:
        logger.warning("notify_order_shipped skipped — missing phone for order %s", order_id)
        return

    session    = get_or_create_session(db, phone)
    session_id = session["id"]

    body = (
        f"🚚 *Your order has been shipped!*\n\n"
        f"Order ID: `{order_id}`\n"
        f"AWB / Tracking: *{awb}*\n\n"
        "Track your shipment with the AWB number above. Reply here if you need help."
    )
    save_message(db, session_id, "system", body, meta={"order_id": order_id, "awb": awb})
    try:
        await send_text_message(phone, body)
    except Exception as exc:
        logger.error("notify_order_shipped failed for %s: %s", phone, exc)
