"""
services/calling/adapters.py
────────────────────────────
The ONLY file in the calling module that imports the existing business services.
It calls them; it never changes them, and it contains no business logic of its
own. If a rule about orders, tracking, products, knowledge or WhatsApp lives
anywhere, it lives in the module being called here — so voice and chat can never
drift into two sets of rules.

Every import is inside a function. That is not style: `routes/chat.py` imports
half the service layer at module scope, so importing it at the top of a service
would close a cycle at boot. Deferring also means a broken optional dependency
degrades one tool instead of the whole module.

Mapping (see ARCHITECTURE.md §6 for the full table):

    CustomerAdapter              → services/customer_rag.py
    ExistingOrderServiceAdapter  → services/order_status_service.py,
                                   services/ai_order_service.py
    TrackingAdapter              → order_status_service.fetch_tracking_status,
                                   which routes Delhivery vs Ekart off
                                   orders.courier_partner
    KnowledgeAdapter             → customer_rag.retrieve_knowledge (the same
                                   MySQL brain the chat bot reads)
    ProductAdapter               → services/product_catalogue.py
    WhatsAppAdapter              → whatsapp_service.send_shop_now_template plus
                                   the param builders in routes/chat.py
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def _tail(phone: str) -> str:
    return _digits(phone)[-10:]


# ── Customer ──────────────────────────────────────────────────────────────────

class CustomerAdapter:
    """Customer identity and context, from the existing customer service.

    The identity of a buyer in this database is split across `customer` and
    `offline_customer` and neither is keyed by phone, which is why this defers to
    customer_rag rather than writing its own lookup."""

    @staticmethod
    def find_by_phone(db, phone: str) -> Dict[str, Any]:
        from sqlalchemy import text

        tail = _tail(phone)
        if len(tail) < 10:
            return {"found": False, "reason": "no usable phone number"}
        # Two queries, not a UNION. `customer` and `offline_customer` are declared
        # with different collations on this database, so UNION-ing them fails with
        # "Illegal mix of collations" — the same trap the chat_sessions joins hit.
        # Online first: a buyer who exists in both is the online account.
        for table, kind in (("customer", "online"), ("offline_customer", "offline")):
            row = db.execute(
                text(f"SELECT customer_id, name FROM {table} WHERE mobile LIKE :t LIMIT 1"),
                {"t": f"%{tail}"},
            ).first()
            if row:
                data = dict(row._mapping)
                return {
                    "found": True,
                    "customer_id": data.get("customer_id"),
                    "name": data.get("name") or "",
                    "kind": kind,
                    "phone_tail": tail[-4:],
                }
        return {"found": False, "phone_tail": tail[-4:]}

    @staticmethod
    def context(db, phone: str) -> str:
        """The same customer context block the chat bot is given.

        Note it is a prose block written for a model, not a record dump — which
        is also the answer to "do not expose unnecessary private information":
        whatever customer_rag decided the assistant may know is exactly what the
        voice agent knows, no more."""
        from services import customer_rag

        try:
            return customer_rag.get_customer_context(db, phone) or ""
        except Exception as exc:
            logger.warning("calling: customer context failed for %s: %s", _tail(phone)[-4:], exc)
            return ""


# ── Orders — the existing order service, wrapped, not reimplemented ───────────

class ExistingOrderServiceAdapter:
    """Exposes the order service the chat system already uses.

    Chat → services/order_status_service + services/ai_order_service
    Call → the same two modules, through here.

    The only difference between the channels is the channel."""

    @staticmethod
    def find_orders_by_phone(db, phone: str, limit: int = 3) -> List[dict]:
        from services.order_status_service import find_orders_by_phone

        return find_orders_by_phone(db, phone, limit=limit)

    @staticmethod
    def find_order_by_id(db, order_id: str) -> Optional[dict]:
        from services.order_status_service import find_order_by_id

        return find_order_by_id(db, order_id)

    @staticmethod
    async def order_facts_for_phone(db, phone: str) -> str:
        """The ground-truth ORDER FACTS block, courier tracking already folded in.

        This is the single most important reuse in the module: it is the exact
        block the WhatsApp bot is handed, so a customer who asks the same question
        on the phone and on WhatsApp cannot be told two different things."""
        from services.order_status_service import build_order_facts_for_phone

        return await build_order_facts_for_phone(db, phone)

    @staticmethod
    async def order_facts_for_id(db, order_id: str) -> str:
        from services.order_status_service import build_order_facts_for_id

        return await build_order_facts_for_id(db, order_id)

    @staticmethod
    def create_order(order_data: dict, db, phone: Optional[str] = None) -> dict:
        """Place an order through the existing service, with its existing validation.

        NOT armed by default — see agent.DEFAULT_AGENT["enabled_tools"]. Every
        business validation, dedup guard and pricing rule in place_ai_order applies
        unchanged; nothing about ordering is re-decided here."""
        from services.ai_order_service import place_ai_order

        return place_ai_order(order_data, db, phone=phone)


# ── Courier tracking (Delhivery + Ekart) ──────────────────────────────────────

class TrackingAdapter:
    """Live shipment position from whichever courier actually carries the order.

    Routing is `order_status_service.fetch_tracking_status`, which reads
    orders.courier_partner — sending an Ekart AWB to Delhivery's API returns
    nothing, which is how the AI used to end up telling customers tracking was
    unavailable."""

    @staticmethod
    async def for_order(order: dict) -> Optional[dict]:
        from services.order_status_service import fetch_tracking_status

        return await fetch_tracking_status(order)

    @staticmethod
    async def delhivery(awb: str) -> Optional[dict]:
        from services.order_status_service import fetch_delhivery_status

        return await fetch_delhivery_status(awb)

    @staticmethod
    async def ekart(tracking_id: str) -> Optional[dict]:
        from services.order_status_service import fetch_ekart_status

        return await fetch_ekart_status(tracking_id)

    @staticmethod
    def link(order: dict) -> dict:
        from services.courier_tracking import tracking_for

        return tracking_for(order)


# ── Knowledge — the same brain, not a second one ──────────────────────────────

class KnowledgeAdapter:
    """The existing RAG. There is no second knowledge base and no second index.

    Reads services/customer_rag.py, which reads services/brain_db.py — the MySQL
    tables the Brain Map edits. An edit made in Knowledge is live for the voice
    agent within a second, for the same reason it is live for the chat bot."""

    @staticmethod
    def search(query: str, k: Optional[int] = None) -> str:
        from services import customer_rag

        try:
            return customer_rag.retrieve_knowledge(query, k) or ""
        except Exception as exc:
            logger.warning("calling: knowledge retrieval failed: %s", exc)
            return ""

    @staticmethod
    async def system_prompt(language_code: str = "") -> str:
        """Aria's own system prompt, assembled by the existing ai_service.

        `build_prompt_layers(language)` + `join_layers()` is what the WhatsApp bot
        itself calls — NOT the leaner `build_system_prompt()`, which deliberately
        drops the trailing directives. Going through the layers is what gives the
        voice agent the Brain Map's own `dir_language` block ("reply in Marathi")
        and `dir_style_mirroring`, edited in one place for both channels."""
        from services import ai_service

        layers = await ai_service.build_prompt_layers(language_code or None)
        return ai_service.join_layers(layers)


def detect_language(message: str, fallback: str = "en") -> str:
    """Which language the caller is speaking, via the existing detector.

    services/language.py owns this for all 22 scheduled languages and is shared
    with chat — so a Marathi speaker gets Marathi on the phone for exactly the
    same reason they get it on WhatsApp, including the REPLY_IN redirects that
    answer a low-resource language in its regional lingua franca.

    The voice-specific caveat: browser speech recognition returns text in the
    script of ITS configured locale. Recognition running as en-IN romanises a
    Hindi sentence, and romanised text is undetectable by script — the same hard
    ceiling language.py documents. That is why the locale is switched back to the
    browser after every turn (see agent.voice_locale)."""
    from services import language

    return language.detect(message or "", fallback or "en")


# ── Products ──────────────────────────────────────────────────────────────────

class ProductAdapter:
    @staticmethod
    async def search(query: str, limit: int = 5) -> List[dict]:
        from services.product_catalogue import search_products

        return await search_products(query, limit=limit) or []

    @staticmethod
    async def details(query: str) -> Optional[dict]:
        """One product, semantically resolved the same way chat resolves it."""
        from services import ai_service
        from services.product_catalogue import search_products

        hit = await ai_service.resolve_product_semantic(query)
        if hit:
            return hit
        found = await search_products(query, limit=1)
        return found[0] if found else None


# ── WhatsApp shop_now — the existing template, the existing params ────────────

class WhatsAppAdapter:
    """Sends the approved `shop_now` template through the existing implementation.

    The parameter builders come from routes/chat.py so the message a voice call
    sends is byte-identical to the one the chat sidebar sends. There is no second
    WhatsApp sender, no second template and no second price calculation."""

    @staticmethod
    async def send_shop_now(phone: str, *, sku: str = "", product_id: str = "") -> dict:
        from routes.chat import (
            _resolve_catalogue_product,
            _shop_now_fields,
            _shop_now_image_url,
        )
        from services.chat_service import normalize_phone
        from services.whatsapp_service import (
            extract_error_detail,
            send_shop_now_template,
        )

        number = normalize_phone(phone or "")
        if len(number) != 12:
            return {"sent": False, "error": "That is not a valid 10-digit Indian mobile number."}

        product = await _resolve_catalogue_product(sku=sku, product_id=product_id)
        if not product:
            return {"sent": False, "error": "Product not found in the store catalogue."}

        fields = _shop_now_fields(product, await _shop_now_image_url(product))
        if fields["missing"]:
            return {
                "sent": False,
                "error": f"This product has no {', '.join(fields['missing'])}, so the template cannot be built.",
            }

        try:
            response = await send_shop_now_template(
                to=number,
                image_url=fields["image_url"],
                product_name=fields["product_name"],
                offer_price=fields["offer_price"],
                order_now_suffix=fields["order_now_suffix"],
                view_details_suffix=fields["view_details_suffix"],
            )
        except Exception as exc:
            return {"sent": False, "error": extract_error_detail(exc)}

        # send_template_message returns {"status": "skipped"} instead of raising
        # when credentials are missing. Without this branch a config gap would look
        # like a successful send — and the AI would tell a customer it had sent
        # something that never left.
        if (response or {}).get("status") == "skipped":
            return {"sent": False, "error": (response or {}).get("reason", "WhatsApp is not configured")}

        wa_id = ""
        try:
            wa_id = (((response or {}).get("messages") or [{}])[0]).get("id") or ""
        except Exception:
            wa_id = ""

        return {
            "sent": True,
            "phone": number,
            "product": fields["product_name"],
            "price": fields["offer_price"],
            "template": "shop_now",
            "wa_message_id": wa_id,
        }


# ── OpenAI/LLM configuration — the existing wallet ────────────────────────────

def llm_config() -> dict:
    """The project's existing LLM credentials, read from services/ai_service.

    There is no OpenAI account in this project: the wallet is OpenRouter
    (OPENROUTER_API_KEY / OPENROUTER_MODEL), configured once in ai_service and
    reused here rather than re-read from the environment, so a change there
    reaches the voice agent too. No second key, no second billing relationship."""
    from services import ai_service

    return {
        "api_key": ai_service._OPENROUTER_KEY,
        "model": ai_service._OPENROUTER_MODEL,
        "url": ai_service._OPENROUTER_URL,
        "enabled": ai_service._OPENROUTER_ENABLED,
    }
