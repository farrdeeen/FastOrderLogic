"""
services/marketing/channels/whatsapp_marketing.py
─────────────────────────────────────────────────
Sending an approved marketing template to opted-in customers.

This is the one channel where getting it wrong has consequences beyond a bad
post, so it is deliberately the most constrained adapter in the package:

  • TEMPLATES ONLY. The agent cannot compose WhatsApp marketing copy. It names a
    template that a human already created and Meta already approved. Free-form
    marketing messages outside the 24-hour service window are a policy violation
    and get numbers rate-limited or blocked, so there is no code path for one.

  • OPT-IN IS CHECKED IN SQL, NOT ASSUMED. The audience is built only from phone
    numbers that have sent US a message (chat_messages.sender = 'user') inside
    the recency window. Someone who chose to message the business is the only
    opt-in signal this system actually holds; a row in `customer` is not one.

  • THE AUDIENCE IS CAPPED. A bug or a confused agent should cost a handful of
    messages, not the whole customer list.

The send token is the existing WHATSAPP_ACCESS_TOKEN from .env — the same
credential services/whatsapp_service.py already uses. The connection row only
records which WABA the templates belong to, which is why its secret_fields list
is empty in connections.py.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from database import SessionLocal

from . import meta_graph
from .meta_graph import GraphError

logger = logging.getLogger(__name__)

WA_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
WA_PHONE_ID = os.getenv("WHATSAPP_PHONE_ID", "")

# How far back a customer must have contacted us to count as opted in.
OPTIN_WINDOW_DAYS = int(os.getenv("MKT_WHATSAPP_OPTIN_DAYS", "90"))
# Hard ceiling on one send, whatever the agent asks for.
MAX_AUDIENCE = int(os.getenv("MKT_WHATSAPP_MAX_AUDIENCE", "200"))


def list_templates(connection: dict) -> List[Dict[str, Any]]:
    """The approved templates on this WABA, for the UI to offer as a choice."""
    waba_id = str(connection.get("account_ref") or "").strip()
    if not waba_id:
        raise GraphError("This WhatsApp connection has no WhatsApp Business Account ID.")
    body = meta_graph.get(
        f"/{waba_id}/message_templates",
        token=WA_TOKEN,
        params={"limit": 100, "fields": "name,status,category,language,components"},
        context="whatsapp templates",
    )
    return [
        t for t in (body.get("data") or [])
        if str(t.get("status") or "").upper() == "APPROVED"
    ]


def opted_in_numbers(limit: int) -> List[str]:
    """Phone numbers that have messaged us inside the opt-in window.

    Deliberately narrow. `chat_messages.sender = 'user'` means the person sent an
    inbound WhatsApp message to the business — an affirmative act, on the channel
    in question, that we hold a record of. Customers who only ever appear in an
    order row have not opted in to marketing and are not included.
    """
    capped = max(1, min(int(limit or 0) or MAX_AUDIENCE, MAX_AUDIENCE))
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT DISTINCT s.phone_number "
                "FROM chat_sessions s "
                "JOIN chat_messages m ON m.session_id = s.id "
                "WHERE m.sender = 'user' "
                "  AND m.timestamp >= DATE_SUB(NOW(), INTERVAL :days DAY) "
                "  AND s.phone_number IS NOT NULL AND s.phone_number <> '' "
                "  AND s.phone_number NOT LIKE 'md:%' AND s.phone_number NOT LIKE 'st:%' "
                "ORDER BY s.phone_number "
                "LIMIT :limit"
            ),
            {"days": OPTIN_WINDOW_DAYS, "limit": capped},
        ).fetchall()
    finally:
        db.close()
    return [str(r[0]) for r in rows if r[0]]


def _send_template(
    phone: str, template_name: str, language: str, variables: List[str]
) -> str:
    components = []
    if variables:
        components.append({
            "type": "body",
            "parameters": [{"type": "text", "text": str(v)[:200]} for v in variables],
        })
    payload: Dict[str, Any] = {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": language},
        },
    }
    if components:
        payload["template"]["components"] = components

    import json as _json

    import requests

    try:
        resp = requests.post(
            f"{meta_graph.GRAPH_BASE}/{WA_PHONE_ID}/messages",
            headers={
                "Authorization": f"Bearer {WA_TOKEN}",
                "Content-Type": "application/json",
            },
            data=_json.dumps(payload),
            timeout=meta_graph.TIMEOUT,
        )
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise GraphError(f"whatsapp send to {phone}: {exc}") from exc

    meta_graph.raise_for_graph_error(body, f"whatsapp send to {phone}")
    messages = body.get("messages") or []
    return str(messages[0].get("id")) if messages else ""


def publish(
    *,
    connection: dict,
    secret: dict,
    caption: str,
    media_url: Optional[str] = None,
    media_kind: str = "none",
    payload: Optional[dict] = None,
) -> Dict[str, Any]:
    """Send one approved template to the opted-in audience.

    `caption` is ignored on purpose — see the module docstring. The template name
    comes from the post's payload and must already be approved.
    """
    payload = payload or {}
    if not WA_TOKEN or not WA_PHONE_ID:
        raise GraphError(
            "WHATSAPP_ACCESS_TOKEN / WHATSAPP_PHONE_ID are not set on the server."
        )

    template_name = str(payload.get("template_name") or "").strip()
    if not template_name:
        raise GraphError(
            "WhatsApp marketing needs the name of a template that Meta has already "
            "approved. Free-form marketing messages are not permitted, so there is "
            "no fallback — pick a template in the Social tab."
        )

    approved = {t.get("name") for t in list_templates(connection)}
    if template_name not in approved:
        raise GraphError(
            f"'{template_name}' is not an approved template on this WhatsApp "
            f"Business Account. Approved: {', '.join(sorted(n for n in approved if n)) or 'none'}"
        )

    language = str(payload.get("template_language") or "en")
    variables = payload.get("template_variables") or []
    audience = payload.get("audience")
    if isinstance(audience, list) and audience:
        # An explicitly supplied list is still filtered against the opt-in set —
        # a caller cannot widen the audience by passing numbers in directly.
        allowed = set(opted_in_numbers(MAX_AUDIENCE))
        recipients = [p for p in (str(x) for x in audience) if p in allowed][:MAX_AUDIENCE]
        rejected = len(audience) - len(recipients)
    else:
        recipients = opted_in_numbers(int(payload.get("audience_limit") or MAX_AUDIENCE))
        rejected = 0

    if not recipients:
        raise GraphError(
            f"No opted-in recipients: nobody has messaged the business in the last "
            f"{OPTIN_WINDOW_DAYS} days. Nothing was sent."
        )

    sent, failures = [], []
    for phone in recipients:
        try:
            sent.append({"phone": phone, "message_id": _send_template(
                phone, template_name, language, variables)})
        except GraphError as exc:
            # One bad number must not abort the run; record and continue.
            failures.append({"phone": phone, "error": str(exc)[:200]})

    logger.info(
        "marketing: whatsapp template '%s' sent to %s/%s recipients",
        template_name, len(sent), len(recipients),
    )
    if not sent:
        raise GraphError(
            f"All {len(failures)} sends failed. First error: "
            f"{failures[0]['error'] if failures else 'unknown'}"
        )

    return {
        "external_ref": template_name,
        "permalink": "",
        "platform": "whatsapp",
        "sent_count": len(sent),
        "failed_count": len(failures),
        "skipped_not_opted_in": rejected,
        "failures": failures[:20],
    }
