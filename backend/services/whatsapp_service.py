"""
services/whatsapp_service.py
────────────────────────────
Thin async wrapper around Meta WhatsApp Cloud API v20.
All tokens / IDs come from environment — never hardcoded.
"""

import os
import httpx
import logging
from typing import Optional

logger = logging.getLogger(__name__)

_WA_TOKEN    = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
_WA_PHONE_ID = os.getenv("WHATSAPP_PHONE_ID", "")
_WA_VERSION  = os.getenv("WHATSAPP_API_VERSION", "v20.0")
_WA_BASE     = f"https://graph.facebook.com/{_WA_VERSION}/{_WA_PHONE_ID}/messages"
_WA_GRAPH_BASE = f"https://graph.facebook.com/{_WA_VERSION}"

_HEADERS = {
    "Authorization": f"Bearer {_WA_TOKEN}",
    "Content-Type": "application/json",
}


def _check_credentials() -> bool:
    """Return True if credentials look present; log clearly if not."""
    if not _WA_TOKEN:
        logger.error("WHATSAPP_ACCESS_TOKEN is not set in environment.")
        return False
    if not _WA_PHONE_ID:
        logger.error("WHATSAPP_PHONE_ID is not set in environment.")
        return False
    return True


async def _post(payload: dict) -> dict:
    """
    Internal: POST to WA messages endpoint.
    Logs the full response body on any non-200 so you can see Meta's error code.
    """
    # Customer chat-app threads ('md:<mobile>' / 'st:<mobile>') live in
    # chat_sessions too. The message row is already saved by the caller and the
    # app reads it from there, so every inbox tool (send, media, saved replies,
    # products...) works on an app thread by NOT calling Meta here.
    if str(payload.get("to") or "").startswith(("md:", "st:")):
        import uuid
        return {"messages": [{"id": f"app.{uuid.uuid4().hex}"}], "channel": "app"}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(_WA_BASE, json=payload, headers=_HEADERS)

        if resp.status_code != 200:
            # Always log the body — this is where Meta tells you exactly what's wrong
            logger.error(
                "WA API error %s for %s | body: %s",
                resp.status_code,
                _WA_BASE,
                resp.text,
            )
            resp.raise_for_status()   # still raise so callers know it failed

        data = resp.json()
        msg_id = data.get("messages", [{}])[0].get("id", "?")
        logger.info("WA message sent | phone_id=%s msg_id=%s", _WA_PHONE_ID, msg_id)
        return data


async def send_text_message(to: str, body: str, preview_url: bool = False,
                            context_message_id: str = "") -> dict:
    """Send a plain-text WhatsApp message. Returns the API response JSON.
    If context_message_id is given, the message is sent as a quote-reply to it."""
    if not _check_credentials():
        return {"status": "skipped", "reason": "credentials_missing"}

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _normalise_phone(to),
        "type": "text",
        "text": {"preview_url": bool(preview_url), "body": body},
    }
    if context_message_id:
        payload["context"] = {"message_id": context_message_id}
    return await _post(payload)


async def get_media_url(media_id: str) -> str:
    """Resolve a WhatsApp media ID to its temporary download URL."""
    if not media_id or not _check_credentials():
        return ""

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(f"{_WA_GRAPH_BASE}/{media_id}", headers=_HEADERS)
        if resp.status_code != 200:
            logger.error("WA media URL lookup failed %s: %s", resp.status_code, resp.text)
            resp.raise_for_status()
        return resp.json().get("url", "")


async def download_media_bytes(media_url: str) -> tuple[bytes, str]:
    """Download bytes from a WhatsApp media URL using the configured token."""
    if not media_url or not _check_credentials():
        return b"", ""

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(media_url, headers={"Authorization": f"Bearer {_WA_TOKEN}"})
        if resp.status_code != 200:
            logger.error("WA media download failed %s: %s", resp.status_code, resp.text)
            resp.raise_for_status()
        return resp.content, resp.headers.get("content-type", "")


async def send_template_message(
    to: str,
    template_name: str,
    language: str = "en_US",
    components: Optional[list] = None,
) -> dict:
    """
    Send a pre-approved WhatsApp template message.

    Example — order_confirmation template with 3 body params:
        await send_template_message(
            to="919311886444",
            template_name="order_confirmation",
            components=[{
                "type": "body",
                "parameters": [
                    {"type": "text", "text": customer_name},
                    {"type": "text", "text": order_id},
                    {"type": "text", "text": amount},
                ]
            }]
        )
    """
    if not _check_credentials():
        return {"status": "skipped", "reason": "credentials_missing"}

    payload = {
        "messaging_product": "whatsapp",
        "to": _normalise_phone(to),
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": language},
            "components": components or [],
        },
    }
    return await _post(payload)


async def send_order_confirmation(
    to: str,
    customer_name: str,
    order_id: str,
    amount: str,
) -> dict:
    """
    Convenience wrapper for the 'order_confirmation' template.
    Matches the 3-parameter body you have approved on WhatsApp Manager.
    """
    return await send_template_message(
        to=to,
        template_name="order_confirmation",
        language="en_US",
        components=[{
            "type": "body",
            "parameters": [
                {"type": "text", "text": customer_name},
                {"type": "text", "text": order_id},
                {"type": "text", "text": amount},
            ],
        }],
    )


async def send_shop_now_template(
    to: str,
    image_url: str,
    product_name: str,
    offer_price: str,
    order_now_suffix: str,
    view_details_suffix: str,
) -> dict:
    """
    Convenience wrapper for the 'shop_now' template (affiliate lead trigger).

    Button index MUST match the order the buttons are configured in on
    WhatsApp Manager — as of the current template that's index 0 = "Order Now",
    index 1 = "View Details". If the buttons are ever reordered in Manager,
    swap the index values below to match, otherwise the two links get sent
    to the wrong buttons.

    Language is "en" (not "en_US" like the other templates) — shop_now is
    approved under plain English on WhatsApp Manager.
    """
    return await send_template_message(
        to=to,
        template_name="shop_now",
        language="en",
        components=[
            {
                "type": "header",
                "parameters": [{"type": "image", "image": {"link": image_url}}],
            },
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": product_name},
                    {"type": "text", "text": offer_price},
                ],
            },
            {
                "type": "button",
                "sub_type": "url",
                "index": "0",
                "parameters": [{"type": "text", "text": order_now_suffix}],
            },
            {
                "type": "button",
                "sub_type": "url",
                "index": "1",
                "parameters": [{"type": "text", "text": view_details_suffix}],
            },
        ],
    )


async def send_abandoned_cart_template(
    to: str,
    customer_name: str,
    product_name: str,
    cart_token: str,
) -> dict:
    """
    Convenience wrapper for the 'abandoned_cart' template
    (services/abandoned_cart_poller.py).

        Header : Your product awaits you in your cart      ← static, no param
        Body   : Hello, {{1}}, / You have left {{2}} in your cart, ...
        Button : View Cart → https://mtm-store.com/cart?ct={{1}}

    The header is fixed text, so it takes no component — only a header with a
    variable or a media placeholder needs one.

    `cart_token` fills the button's own {{1}}, which is numbered per-component
    and is unrelated to the body's {{1}}. It is the URL SUFFIX only: the base
    "https://mtm-store.com/cart?ct=" is configured on the button in WhatsApp
    Manager, and Meta appends this value to it.

    Language is "en" (not "en_US" like order_confirmation) — matching how the
    template is approved on WhatsApp Manager, same as shop_now.
    """
    return await send_template_message(
        to=to,
        template_name="abandoned_cart",
        language="en",
        components=[
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": customer_name},
                    {"type": "text", "text": product_name},
                ],
            },
            {
                "type": "button",
                "sub_type": "url",
                "index": "0",
                "parameters": [{"type": "text", "text": cart_token}],
            },
        ],
    )


async def mark_message_read(wa_message_id: str) -> None:
    """Mark an incoming WA message as read (shows double-blue ticks)."""
    if not _check_credentials():
        return

    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": wa_message_id,
    }
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            resp = await client.post(_WA_BASE, json=payload, headers=_HEADERS)
            if resp.status_code != 200:
                logger.warning("mark_message_read failed: %s", resp.text)
        except Exception as exc:
            logger.warning("mark_message_read exception: %s", exc)


# ─── helpers ──────────────────────────────────────────────────────────────────

def _normalise_phone(phone: str) -> str:
    """
    Strip leading + or spaces; WhatsApp expects E.164 without '+'.
    e.g. '+91 93118 86444' → '919311886444'
    """
    return phone.strip().lstrip("+").replace(" ", "").replace("-", "")


# Meta's code for "this number is not on WhatsApp" — a dead end, not a retry.
NOT_ON_WHATSAPP_CODES = {131026}


def looks_like_not_on_whatsapp(exc: Exception) -> bool:
    """True when Meta rejected the send because the number has no WhatsApp account."""
    response = getattr(exc, "response", None)
    if response is None:
        return False
    try:
        body = response.json()
    except Exception:
        return False
    return ((body or {}).get("error") or {}).get("code") in NOT_ON_WHATSAPP_CODES


def extract_error_detail(exc: Exception) -> str:
    """Meta's own message/code out of a failed send, not the generic httpx string.

    Whoever has to act on a failure is usually reading it somewhere other than the
    server log — a lead note, or a toast in the dashboard — so the useful half of
    the response has to travel with the exception. Codes worth recognising on
    sight: 131026 (not on WhatsApp), 131049 (Meta's marketing-template pacing cap),
    132000-series (template param mismatch).
    """
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            error = (response.json() or {}).get("error") or {}
            code = error.get("code")
            message = error.get("message") or error.get("error_user_msg") or ""
            details = (error.get("error_data") or {}).get("details") or ""
            parts = [p for p in (f"code={code}" if code else "", message, details) if p]
            if parts:
                return " | ".join(str(p) for p in parts)
        except Exception:
            pass
    return str(exc)


def extract_incoming_message(webhook_body: dict) -> Optional[dict]:
    """
    Parse a WhatsApp Cloud API webhook payload.
    Returns a flat dict:
      { phone, wa_message_id, text, contact_name, timestamp }
    or None if the payload is a status update / not a text message.
    """
    try:
        entry   = webhook_body["entry"][0]
        changes = entry["changes"][0]
        value   = changes["value"]

        # status updates (delivered, read …) — ignore
        if "statuses" in value:
            return None

        messages = value.get("messages", [])
        if not messages:
            return None

        msg = messages[0]
        if msg.get("type") != "text":
            # Media is picked up by extract_incoming_media, catalogue orders by
            # extract_incoming_order. Anything still unhandled is logged by the
            # webhook rather than dropped in silence — see routes/webhook.py.
            return None

        contacts = value.get("contacts", [{}])
        contact_name = contacts[0].get("profile", {}).get("name", "")

        return {
            "phone":         msg["from"],
            "wa_message_id": msg["id"],
            "text":          msg["text"]["body"],
            "contact_name":  contact_name,
            "timestamp":     int(msg.get("timestamp", 0)),
            # When the customer quote-replies to an earlier message, WhatsApp sends
            # the quoted message's id in context.id — used to show + AI-tag the reply.
            "reply_to_wa_id": (msg.get("context") or {}).get("id") or "",
        }
    except (KeyError, IndexError, TypeError):
        return None


def extract_incoming_order(webhook_body: dict) -> Optional[dict]:
    """Parse a WhatsApp CATALOGUE order — the cart a customer sends from the
    business catalogue inside WhatsApp ("type": "order").

    Meta's shape:
        {"type": "order",
         "order": {"catalog_id": "...", "text": "<customer note>",
                   "product_items": [{"product_retailer_id": "<our sku_id>",
                                      "quantity": 2, "item_price": 2361,
                                      "currency": "INR"}]}}

    product_retailer_id is our own sku_id: services/meta_datafeed_service.py
    publishes the feed with `"id": sku`, so it maps straight back to products.

    item_price is the price Meta had for that product when the customer built
    the cart — the number they actually saw and agreed to — so it is carried
    through as-is rather than re-priced from our catalogue.

    Returns None for anything that isn't an order message.
    """
    try:
        value = webhook_body["entry"][0]["changes"][0]["value"]
        if "statuses" in value:
            return None
        messages = value.get("messages", [])
        if not messages:
            return None

        msg = messages[0]
        if msg.get("type") != "order":
            return None

        order = msg.get("order") or {}
        items = []
        for raw in (order.get("product_items") or []):
            retailer_id = str((raw or {}).get("product_retailer_id") or "").strip()
            if not retailer_id:
                continue
            try:
                quantity = max(1, int(raw.get("quantity") or 1))
            except (TypeError, ValueError):
                quantity = 1
            try:
                unit_price = float(raw.get("item_price") or 0)
            except (TypeError, ValueError):
                unit_price = 0.0
            items.append({
                "retailer_id": retailer_id,
                "quantity":    quantity,
                "unit_price":  unit_price,
                "currency":    str(raw.get("currency") or "INR"),
            })
        if not items:
            return None

        contacts = value.get("contacts", [{}])
        return {
            "phone":          msg["from"],
            "wa_message_id":  msg["id"],
            "catalog_id":     str(order.get("catalog_id") or ""),
            "note":           str(order.get("text") or "").strip(),
            "items":          items,
            "contact_name":   contacts[0].get("profile", {}).get("name", ""),
            "timestamp":      int(msg.get("timestamp", 0)),
            "reply_to_wa_id": (msg.get("context") or {}).get("id") or "",
        }
    except (KeyError, IndexError, TypeError):
        return None


async def send_image_message(to: str, image_url: str, caption: str = "") -> dict:
    """Send an image by URL via WhatsApp Cloud API."""
    if not _check_credentials():
        return {"status": "skipped", "reason": "credentials_missing"}
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _normalise_phone(to),
        "type": "image",
        "image": {"link": image_url, "caption": caption},
    }
    return await _post(payload)


async def send_video_message(to: str, video_url: str, caption: str = "") -> dict:
    """Send a video by URL via WhatsApp Cloud API."""
    if not _check_credentials():
        return {"status": "skipped", "reason": "credentials_missing"}
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _normalise_phone(to),
        "type": "video",
        "video": {"link": video_url, "caption": caption},
    }
    return await _post(payload)


async def send_document_message(to: str, document_url: str, filename: str, caption: str = "") -> dict:
    """Send a document by URL via WhatsApp Cloud API."""
    if not _check_credentials():
        return {"status": "skipped", "reason": "credentials_missing"}
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": _normalise_phone(to),
        "type": "document",
        "document": {
            "link": document_url,
            "filename": filename or "document",
            "caption": caption or "",
        },
    }
    return await _post(payload)
