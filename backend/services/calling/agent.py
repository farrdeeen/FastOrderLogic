"""
services/calling/agent.py
─────────────────────────
The voice agent: the tool layer, the LLM turn, and the end-of-call summary.

WHY THERE IS AN LLM CALL HERE AT ALL, RATHER THAN REUSING generate_reply()
    `ai_service.generate_reply()` is a text-in/text-out call with no tool
    support, and `chat_service.handle_inbound_message()` — the orchestrator that
    *does* wire tools together — sends WhatsApp messages and writes chat_messages
    rows as it goes. Calling either from a phone call would either lose the tools
    or WhatsApp the customer mid-sentence. So this module owns ~60 lines of
    OpenRouter transport (the same key, the same model, from adapters.llm_config)
    and **zero** business logic: every tool below is a pass-through to a service
    that already exists.

    The system prompt is `ai_service.build_system_prompt()` — Aria's real
    identity, rules and catalogue, edited from the Brain Map. The voice agent is
    the same assistant on a different channel, not a second one.

GROUND TRUTH
    Nothing the customer is told is composed here. Stock, price, shipment
    position, order state and whether a WhatsApp actually left all arrive as tool
    results, and the prompt says so in as many words. A tool that fails returns
    its failure verbatim so the model has to say "I can't check that right now"
    rather than fill the gap.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from database import SessionLocal
from services.ai_service import reasoning_off

from . import store
from .adapters import (
    CustomerAdapter,
    detect_language,
    ExistingOrderServiceAdapter,
    KnowledgeAdapter,
    ProductAdapter,
    TrackingAdapter,
    WhatsAppAdapter,
    llm_config,
)

logger = logging.getLogger(__name__)

AGENT_CONFIG_KEY = "calling_agent"

#: Agent settings. Stored in brain_config (services/brain_db.py) — the same
#: key/value store the marketing agents and core rules use, so it costs no table
#: and propagates across gunicorn workers within a second.
#: Browser speech locales, keyed by the codes services/language.py can RESOLVE to
#: (i.e. the output of reply_language(), after its low-resource redirects). Keeping
#: the map on the resolved set rather than on all 23 codes is what stops it drifting
#: out of step with language.py — a code with no locale would silently drop the
#: caller back to English, which is the exact failure mode that module exists to
#: prevent. tests/test_calling.py asserts every resolvable code has one.
VOICE_LOCALES: Dict[str, str] = {
    "en": "en-IN", "hi": "hi-IN", "bn": "bn-IN", "gu": "gu-IN", "kn": "kn-IN",
    "ml": "ml-IN", "mr": "mr-IN", "ta": "ta-IN", "te": "te-IN", "ur": "ur-IN",
    "pa": "pa-IN", "or": "or-IN", "as": "as-IN", "ne": "ne-NP", "sa": "sa-IN",
}


def voice_locale(code: str) -> str:
    """The BCP-47 locale the browser should listen and speak in for this language.

    Goes through language.reply_language() first, so a Konkani caller is heard and
    answered in Marathi exactly as they are on WhatsApp — one decision, one place."""
    from services import language

    return VOICE_LOCALES.get(language.reply_language(code or "en"), "en-IN")


DEFAULT_AGENT: Dict[str, Any] = {
    "name": "Aria (Voice)",
    "voice": "en-IN",
    # The locale recognition STARTS in. Speech recognition needs one language up
    # front, so the first utterance is heard in this one; from the caller's first
    # sentence onward the detected language drives both recognition and speech.
    "language": "en-IN",
    # Languages an operator wants offered. Empty = every language language.py can
    # resolve. Narrowing it makes the first-turn guess better in a single-language
    # market without touching the detector.
    "languages": [],
    "greeting": "Thank you for calling mTm DaSh. This is Aria. How can I help you?",
    "instructions": (
        "You are on a PHONE CALL, not a chat. Keep every reply to one or two short "
        "spoken sentences. Never read out URLs, SKUs or long numbers unless asked — "
        "offer to send them on WhatsApp instead. Ask one question at a time and wait.\n"
        "SCRIPT MATTERS HERE IN A WAY IT DOES NOT ON WHATSAPP: your reply is read "
        "aloud by a speech engine, so write every language in its OWN script. Hindi "
        "as \u0939\u093f\u0928\u094d\u0926\u0940 in Devanagari, never as romanised "
        "Hinglish — a voice reading Latin letters pronounces \"hoon\" as \"hoon\" the "
        "English word, and the caller hears nonsense. Same for Marathi, Tamil, "
        "Telugu, Bengali and the rest: native script, always."
    ),
    # create_order is deliberately absent: placing a real, billable order from a
    # synthesised voice call is a switch an operator flips in /calling → Agents,
    # not something a deploy turns on. The adapter exists and works.
    "enabled_tools": [
        "find_customer_by_phone",
        "get_customer_history",
        "find_orders_by_customer",
        "find_order_by_id",
        "get_delivery_tracking",
        "get_ekart_tracking",
        "search_products",
        "get_product_details",
        "search_knowledge",
        "send_whatsapp_shop_now",
        "request_human",
    ],
    # Who picks up a REAL call. "human_first" keeps the AI out of the audio path
    # entirely — no speech engine, no per-minute AI cost — which is how telephony
    # gets switched on before the voice agent is decided. Test calls always start
    # with the AI regardless, since that is what they exist to exercise.
    "answer_mode": "human_first",
    "escalate_on_request": True,
    "business_hours": "",           # blank = always on
    "max_tool_rounds": 3,
}


def config() -> Dict[str, Any]:
    from services import brain_db

    stored = brain_db.get_json(AGENT_CONFIG_KEY, None) or {}
    return {**DEFAULT_AGENT, **stored}


def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    from services import brain_db

    merged = {**config(), **{k: v for k, v in patch.items() if k in DEFAULT_AGENT}}
    brain_db.set_json(AGENT_CONFIG_KEY, merged)
    return merged


# ── Tool schemas (OpenAI/OpenRouter function-calling shape) ───────────────────

def _tool(name: str, description: str, properties: dict, required: list) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


TOOL_SCHEMAS: Dict[str, dict] = {
    "find_customer_by_phone": _tool(
        "find_customer_by_phone",
        "Look up the caller in the customer database by phone number. Call this first on every call.",
        {"phone": {"type": "string", "description": "Digits only. Omit to use the caller's own number."}},
        [],
    ),
    "get_customer_history": _tool(
        "get_customer_history",
        "Past purchases, unpaid orders and relevant history for the caller.",
        {"phone": {"type": "string"}},
        [],
    ),
    "find_orders_by_customer": _tool(
        "find_orders_by_customer",
        "Find this caller's recent orders WITH live courier tracking. Use for 'where is my order'. "
        "If it returns more than one order, ask which one before answering.",
        {"phone": {"type": "string"}},
        [],
    ),
    "find_order_by_id": _tool(
        "find_order_by_id",
        "Look up one order by its Order ID, WITH live courier tracking. Use when no order was found "
        "for the caller's number and they have given you an ID.",
        {"order_id": {"type": "string"}},
        ["order_id"],
    ),
    "get_delivery_tracking": _tool(
        "get_delivery_tracking",
        "Live Delhivery shipment position for an AWB. Only for orders the order tools said ship with Delhivery.",
        {"awb": {"type": "string"}},
        ["awb"],
    ),
    "get_ekart_tracking": _tool(
        "get_ekart_tracking",
        "Live Ekart shipment position for a tracking ID. Only for orders the order tools said ship with Ekart.",
        {"tracking_id": {"type": "string"}},
        ["tracking_id"],
    ),
    "search_products": _tool(
        "search_products",
        "Search the live store catalogue. The ONLY source of product names, prices and availability.",
        {"query": {"type": "string"}, "limit": {"type": "integer"}},
        ["query"],
    ),
    "get_product_details": _tool(
        "get_product_details",
        "Full details and price for one product.",
        {"query": {"type": "string", "description": "Product name or SKU"}},
        ["query"],
    ),
    "search_knowledge": _tool(
        "search_knowledge",
        "Search company knowledge: FAQs, policies, warranty, delivery terms, business information. "
        "Never use this for order or shipment status — those have their own tools.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    "send_whatsapp_shop_now": _tool(
        "send_whatsapp_shop_now",
        "Send a product to the customer's WhatsApp using the approved shop_now template. "
        "You MUST read the number back to the customer and get a yes before calling this. "
        "Only say it was sent if this returns sent=true.",
        {
            "sku": {"type": "string", "description": "SKU from a product tool result"},
            "phone": {"type": "string", "description": "Confirmed WhatsApp number. Omit to use the caller's number."},
        },
        ["sku"],
    ),
    "request_human": _tool(
        "request_human",
        "Hand the call to a human. Use when the customer asks for a person, when you are stuck, "
        "or when they are upset. Say you are transferring them before calling this.",
        {"reason": {"type": "string"}},
        ["reason"],
    ),
    "create_order": _tool(
        "create_order",
        "Place an order in the system. Requires name, full address, city, state, 6-digit pincode, SKU and quantity.",
        {
            "name": {"type": "string"}, "mobile": {"type": "string"},
            "address": {"type": "string"}, "city": {"type": "string"},
            "state": {"type": "string"}, "pincode": {"type": "string"},
            "sku": {"type": "string"}, "quantity": {"type": "integer"},
        },
        ["name", "address", "city", "state", "pincode", "sku"],
    ),
}


def enabled_tool_schemas() -> List[dict]:
    return [TOOL_SCHEMAS[n] for n in config()["enabled_tools"] if n in TOOL_SCHEMAS]


# ── Tool execution ────────────────────────────────────────────────────────────

def _order_brief(order: dict, tracking: Optional[dict]) -> dict:
    """One order, flattened for the model. Every value comes from the order row or
    the courier response — nothing is derived, defaulted or guessed."""
    link = TrackingAdapter.link(order)
    brief = {
        "order_id": order.get("order_id"),
        "payment_status": order.get("payment_status"),
        "delivery_status": order.get("delivery_status"),
        "total_amount": float(order.get("total_amount") or 0),
        "placed_on": str(order.get("created_at") or "")[:10],
        "courier": link["label"] if link["awb"] else None,
        "awb": link["awb"] or None,
        "tracking_link": link["link"] or None,
    }
    if tracking and tracking.get("status"):
        brief["shipment_status"] = tracking.get("status")
        brief["last_scan"] = tracking.get("latest_scan")
        brief["last_location"] = tracking.get("latest_location")
        brief["expected_delivery"] = tracking.get("expected_date")
    elif brief["awb"]:
        brief["shipment_status"] = "TRACKING_UNAVAILABLE"
        brief["_instruction"] = (
            "The courier's tracking system did not respond. Tell the customer tracking is "
            "temporarily unavailable and share the tracking link. Do NOT state a location."
        )
    return brief


async def run_tool(name: str, args: dict, call: dict) -> dict:
    """Execute one tool. Never raises — a failure is a result the model must handle."""
    phone = call.get("caller_number") or ""
    db = SessionLocal()
    try:
        if name == "find_customer_by_phone":
            return CustomerAdapter.find_by_phone(db, args.get("phone") or phone)

        if name == "get_customer_history":
            context = CustomerAdapter.context(db, args.get("phone") or phone)
            return {"history": context or "No history on file for this number."}

        if name == "find_orders_by_customer":
            orders = ExistingOrderServiceAdapter.find_orders_by_phone(db, args.get("phone") or phone)
            if not orders:
                return {
                    "count": 0,
                    "_instruction": (
                        "No order is linked to this number. Say so, and ask the customer for their "
                        "Order ID. Do not invent an order."
                    ),
                }
            result = []
            for order in orders:
                result.append(_order_brief(order, await TrackingAdapter.for_order(order)))
            return {"count": len(result), "orders": result}

        if name == "find_order_by_id":
            order = ExistingOrderServiceAdapter.find_order_by_id(db, args.get("order_id") or "")
            if not order:
                return {
                    "found": False,
                    "_instruction": "No order matches that ID. Say so plainly and ask them to re-check it.",
                }
            return {"found": True, "order": _order_brief(order, await TrackingAdapter.for_order(order))}

        if name == "get_delivery_tracking":
            data = await TrackingAdapter.delhivery(args.get("awb") or "")
            return data or {"available": False, "_instruction": "Delhivery did not respond. Say tracking is temporarily unavailable."}

        if name == "get_ekart_tracking":
            data = await TrackingAdapter.ekart(args.get("tracking_id") or "")
            return data or {"available": False, "_instruction": "Ekart did not respond. Say tracking is temporarily unavailable."}

        if name == "search_products":
            found = await ProductAdapter.search(args.get("query") or "", int(args.get("limit") or 3))
            return {
                "count": len(found),
                "products": [
                    {
                        "name": p.get("name"), "sku": p.get("sku"),
                        "price": p.get("price"), "in_stock": p.get("in_stock"),
                    }
                    for p in found[:5]
                ],
            }

        if name == "get_product_details":
            product = await ProductAdapter.details(args.get("query") or "")
            if not product:
                return {"found": False, "_instruction": "Not in the catalogue. Do not describe it."}
            return {
                "found": True,
                "name": product.get("name"), "sku": product.get("sku"),
                "price": product.get("price"), "in_stock": product.get("in_stock"),
                "description": (product.get("description") or "")[:600],
            }

        if name == "search_knowledge":
            return {"knowledge": KnowledgeAdapter.search(args.get("query") or "") or "Nothing on file."}

        if name == "send_whatsapp_shop_now":
            result = await WhatsAppAdapter.send_shop_now(
                args.get("phone") or phone, sku=args.get("sku") or ""
            )
            if result.get("sent"):
                store.add_event(
                    call["id"], "call.whatsapp_sent",
                    body=f"shop_now → {result['product']} to {result['phone']}",
                    meta=result,
                )
            return result

        if name == "request_human":
            return {"requested": True, "reason": args.get("reason") or "customer request"}

        if name == "create_order":
            payload = {
                "name": args.get("name"), "mobile": args.get("mobile") or phone,
                "address": args.get("address"), "city": args.get("city"),
                "state": args.get("state"), "pincode": args.get("pincode"),
                "sku": args.get("sku"), "quantity": int(args.get("quantity") or 1),
            }
            result = ExistingOrderServiceAdapter.create_order(payload, db, phone=phone)
            if result.get("success"):
                store.update_call(call["id"], order_id=result.get("order_id"), outcome="order_placed")
            return result

        return {"error": f"unknown tool {name}"}
    except Exception as exc:
        logger.warning("calling: tool %s failed: %s", name, exc)
        return {
            "error": str(exc)[:300],
            "_instruction": "This lookup failed. Tell the customer you cannot check it right now. Do not guess.",
        }
    finally:
        db.close()


# ── LLM transport (existing OpenRouter wallet) ────────────────────────────────

async def _chat(messages: List[dict], tools: Optional[List[dict]]) -> Tuple[dict, int]:
    """One OpenRouter round trip. Returns (assistant message, latency ms)."""
    cfg = llm_config()
    if not cfg["api_key"]:
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    body: Dict[str, Any] = {
        "model": cfg["model"],
        **reasoning_off(cfg["model"]),
        "messages": messages,
        "max_tokens": 220,
        "temperature": 0.3,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=25) as client:
        resp = await client.post(
            cfg["url"],
            json=body,
            headers={
                "Authorization": f"Bearer {cfg['api_key']}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://mtm-store.com",
                "X-Title": "DaSh Voice Agent",
            },
        )
    latency = int((time.perf_counter() - started) * 1000)
    resp.raise_for_status()
    choices = (resp.json() or {}).get("choices") or []
    if not choices:
        raise RuntimeError("empty response from the model")
    return choices[0].get("message") or {}, latency


async def _system_prompt(call: dict, language_code: str = "") -> str:
    """Aria's real prompt, plus the voice channel's own rules and this caller's context.

    `language_code` reaches ai_service.build_prompt_layers(), so the reply-language
    directive the voice agent obeys is the very block an admin edits in
    Brain Map → Core Rules → Reply language. Nothing about language is decided here."""
    base = await KnowledgeAdapter.system_prompt(language_code)
    cfg = config()
    parts = [base, "", "── VOICE CALL ──", cfg["instructions"]]

    db = SessionLocal()
    try:
        context = CustomerAdapter.context(db, call.get("caller_number") or "")
    finally:
        db.close()
    if context:
        parts += [
            "", "CALLER CONTEXT (background only, from the customer database):", context,
            "",
            # Without this the model answers "where is my order" straight out of the
            # context block, which carries a stored payment/delivery status and NO
            # live courier scan — so the caller is told where their parcel was, not
            # where it is. The order tools exist precisely to avoid that.
            "The caller context above is BACKGROUND and may be out of date. It is never an "
            "answer to a question about an order. For anything about an order's status, "
            "payment, delivery or location you MUST call find_orders_by_customer (or "
            "find_order_by_id), which return live courier tracking. Never quote an order ID, "
            "payment status or delivery status taken from the caller context.",
        ]

    parts += [
        "",
        "CALLER NUMBER: +" + str(call.get("caller_number") or "unknown"),
        (
            "GROUND TRUTH: stock, prices, order state, shipment position and whether a WhatsApp "
            "was actually sent come ONLY from tool results. If a tool fails or returns nothing, "
            "say you cannot check it right now. Never invent an order ID, a price, a discount, a "
            "stock level or a shipment location. Never say a WhatsApp was sent unless the tool "
            "returned sent=true."
        ),
    ]
    return "\n".join(p for p in parts if p is not None)


# ── One turn ──────────────────────────────────────────────────────────────────

def resolve_language(user_text: str, current: Optional[str]) -> str:
    """The caller's language for this turn — sticky once established.

    Detection is services/language.py, shared with chat. The stickiness is the
    voice-specific part and it is load-bearing: on a phone call people answer
    "ok", "haan", "yes" — short, script-less replies that detect as English. Taking
    each turn at face value would flip a Marathi caller back into English the first
    time they said something short, mid-sentence. So English only wins if we have
    not already heard them in something else; any OTHER detected language does
    switch, because that is a real change of language rather than an absence of
    evidence.
    """
    detected = detect_language(user_text, fallback=current or "en")
    if detected == "en" and current:
        return current
    return detected


_ORDER_BLOCK_RE = re.compile(r"```json.*?```", re.DOTALL | re.IGNORECASE)


def _strip_order_block(text: str) -> str:
    """Remove the ```json order block from anything the caller will HEAR.

    Aria's Core Rules tell her to emit a finished order as a ```json block, which
    chat_service parses and hands to place_ai_order. The voice agent inherits those
    rules — deliberately, it is the same brain — so the model does the same thing on
    a call. Without this the caller is read a JSON blob out loud.
    """
    return _ORDER_BLOCK_RE.sub("", text or "").strip()


def _spoken_order_confirmation(result: dict) -> str:
    """A confirmation built ONLY from what the database returned.

    Not ai_order_service.build_order_confirmation_message(): that one is written for
    WhatsApp — emoji, line-item block, a "Powered by" footer — and reading it aloud
    would be nonsense. The FACTS are the same and come from the same result dict;
    only the shaping differs, which is the one thing that legitimately differs
    between a chat and a phone call."""
    if not result.get("success"):
        return (
            "I could not place that order. "
            f"{result.get('message') or 'Let me put you through to someone who can help.'}"
        )
    total = result.get("total")
    amount = f" The total is {int(float(total)):,} rupees." if total else ""
    return (
        f"Your order is placed. The order number is {result.get('order_id')}."
        f"{amount} I can send the details to your WhatsApp if you would like."
    )


def _handle_order_block(call: dict, reply: str, used: List[dict]) -> Tuple[str, str]:
    """Catch an order the model wrote as a ```json block and act on it.

    Returns (text the caller may hear, extra sentence to append).

    The block is stripped WHETHER OR NOT ordering is armed — a caller must never be
    read JSON out loud, and that is true today with `create_order` switched off.
    Placing it is gated on the same toggle as the tool, so one switch governs
    ordering by voice however the model chooses to express it."""
    from services import ai_service

    order_data = ai_service.extract_order_json(reply or "")
    if not order_data:
        return reply, ""

    spoken = _strip_order_block(reply)

    if "create_order" not in config()["enabled_tools"]:
        store.add_event(
            call["id"], "call.order_blocked", body="ordering by voice is disabled",
            meta={"order": order_data},
        )
        return spoken, (
            "I have all your details. Ordering over the phone is not switched on yet, "
            "so let me pass you to a colleague to confirm it."
        )

    started = time.perf_counter()
    db = SessionLocal()
    try:
        result = ExistingOrderServiceAdapter.create_order(
            order_data, db, phone=call.get("caller_number")
        )
    except Exception as exc:
        logger.warning("calling: voice order failed on %s: %s", call["id"], exc)
        result = {"success": False, "message": str(exc)[:200]}
    finally:
        db.close()
    took = int((time.perf_counter() - started) * 1000)

    used.append({"name": "create_order", "args": order_data, "result": result, "ms": took})
    store.add_event(
        call["id"], "call.tool_call", body="create_order", latency_ms=took,
        meta={"args": order_data, "result": result},
    )
    if result.get("success"):
        store.update_call(call["id"], order_id=result.get("order_id"), outcome="order_placed")

    return spoken, _spoken_order_confirmation(result)


async def respond(call: dict, user_text: str, history: List[dict]) -> dict:
    """Run one agent turn: tools if needed, then the spoken reply.

    Everything measured here is measured, not estimated — `ai_response_latency_ms`
    is wall time around the model calls, tool latency is wall time around each
    tool. Both land in call_events for the latency dashboard.
    """
    call_id = call["id"]

    detected = resolve_language(user_text, call.get("language"))
    if detected != call.get("language"):
        store.update_call(call_id, language=detected)
        store.add_event(call_id, "call.language", body=detected,
                        meta={"locale": voice_locale(detected)})
    locale = voice_locale(detected)

    messages: List[dict] = [{"role": "system", "content": await _system_prompt(call, detected)}]
    for turn in history[-16:]:
        messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": user_text})

    tools = enabled_tool_schemas()
    used: List[dict] = []
    escalate = False
    total_ms = 0

    for _round in range(int(config()["max_tool_rounds"])):
        message, latency = await _chat(messages, tools)
        total_ms += latency
        calls = message.get("tool_calls") or []
        if not calls:
            reply = (message.get("content") or "").strip()
            reply, order_note = _handle_order_block(call, reply, used)
            if order_note:
                reply = f"{reply} {order_note}".strip() if reply else order_note
            store.add_event(
                call_id, "call.ai_response", speaker="ai", body=reply,
                latency_ms=total_ms, meta={"tools": [t["name"] for t in used]},
            )
            return {"text": reply, "tools": used, "escalate": escalate,
                    "latency_ms": total_ms, "language": detected, "locale": locale}

        messages.append(message)
        for tool_call in calls:
            fn = (tool_call.get("function") or {})
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except Exception:
                args = {}

            started = time.perf_counter()
            result = await run_tool(name, args, call)
            tool_ms = int((time.perf_counter() - started) * 1000)

            if name == "request_human" and result.get("requested"):
                escalate = True

            used.append({"name": name, "args": args, "result": result, "ms": tool_ms})
            store.add_event(
                call_id, "call.tool_call", body=name, latency_ms=tool_ms,
                meta={"args": args, "result": result},
            )
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.get("id"),
                "name": name,
                "content": json.dumps(result, ensure_ascii=False, default=str)[:4000],
            })

    # Tool budget spent. Ask once more with no tools so the customer still gets a
    # spoken answer built from what the tools already returned, rather than silence.
    message, latency = await _chat(messages, None)
    total_ms += latency
    reply = (message.get("content") or "").strip()
    reply, order_note = _handle_order_block(call, reply, used)
    if order_note:
        reply = f"{reply} {order_note}".strip() if reply else order_note
    store.add_event(
        call_id, "call.ai_response", speaker="ai", body=reply, latency_ms=total_ms,
        meta={"tools": [t["name"] for t in used], "tool_budget_exhausted": True},
    )
    return {"text": reply, "tools": used, "escalate": escalate,
            "latency_ms": total_ms, "language": detected, "locale": locale}


# ── End of call ───────────────────────────────────────────────────────────────

_SUMMARY_PROMPT = (
    "You are summarising a customer phone call for staff. Reply with ONLY a JSON object:\n"
    '{"summary": "2-3 sentences", "intent": "short label", '
    '"outcome": "resolved | escalated | order_placed | information_given | unresolved", '
    '"recommendation": "one sentence for the staff member, or empty"}\n'
    "Use only what is in the transcript. Do not invent facts."
)


async def summarise(call_id: str) -> dict:
    """Transcript → summary, intent, outcome, staff recommendation.

    Best effort: a model failure leaves the call without a summary rather than
    failing the hang-up, because the transcript and recording are already safe."""
    lines = store.transcript(call_id)
    if not lines:
        return {}
    body = "\n".join(f"{line['speaker']}: {line['text']}" for line in lines)[:6000]
    try:
        message, _ = await _chat(
            [{"role": "system", "content": _SUMMARY_PROMPT},
             {"role": "user", "content": body}],
            None,
        )
        raw = (message.get("content") or "").strip()
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if start >= 0 < end else {}
    except Exception as exc:
        logger.warning("calling: summary failed for %s: %s", call_id, exc)
        return {}

    call = store.get_call(call_id) or {}
    store.update_call(
        call_id,
        summary=(data.get("summary") or "")[:2000] or None,
        intent=(data.get("intent") or "")[:80] or None,
        # An outcome already set by a tool (order_placed) is the harder fact.
        outcome=call.get("outcome") or (data.get("outcome") or "")[:40] or None,
    )
    store.add_event(call_id, "call.summary", body=data.get("summary") or "", meta=data)
    return data


# ── Live monitoring: what staff see beside the transcript ─────────────────────

def live_context(call_id: str) -> dict:
    """The takeover panel's contents, folded from the events already recorded.

    Nothing is recomputed and no model is called — a staff member watching a call
    must not be waiting on an LLM."""
    call = store.get_call(call_id) or {}
    tools: List[dict] = []
    product: Optional[str] = None
    order: Optional[str] = None

    for event in store.events(call_id, limit=2000):
        if event["event_type"] != "call.tool_call":
            continue
        meta = event.get("meta") or {}
        result = meta.get("result") or {}
        tools.append({"name": event["text"], "ms": event.get("latency_ms"), "result": result})
        if event["text"] in ("get_product_details", "search_products"):
            product = result.get("name") or (result.get("products") or [{}])[0].get("name") or product
        if event["text"] in ("find_orders_by_customer", "find_order_by_id"):
            found = result.get("orders") or ([result["order"]] if result.get("order") else [])
            if found:
                order = found[0].get("order_id") or order

    return {
        "customer": call.get("customer_name") or "",
        "phone": call.get("caller_number") or "",
        "intent": call.get("intent") or (tools[-1]["name"] if tools else ""),
        "current_product": product,
        "current_order": order,
        "summary": call.get("summary") or "",
        "tools": tools[-12:],
    }
