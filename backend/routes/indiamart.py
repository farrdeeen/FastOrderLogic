"""
routes/indiamart.py
───────────────────
The IndiaMART Leads tab's API, plus the webhook IndiaMART itself POSTs to.

Two routers, because they answer to different callers:

  router      everything the dashboard does — list, work, call, message. Gated at
              the router level by require_admin: admin tier and above, not every
              signed-in dashboard user. It lives on the main dashboard (as its own
              tab) rather than inside the marketing suite, but sending a WhatsApp
              template is a real outbound message on the business's number, so it
              keeps its own admin-and-above bar rather than inheriting the
              dashboard page's wider one.

  push_router the endpoint IndiaMART posts each new lead to. It CANNOT be
              authenticated the way the others are: IndiaMART sends no bearer
              token, no signature and no shared header — their integration guide
              makes the URL itself the secret. So the secret is a random segment
              in the path (services/indiamart_leads.push_identifier), compared in
              constant time, and a mismatch is a 404 rather than a 401 so a
              prober cannot tell a wrong key from a wrong path.

Endpoints
    GET  /indiamart/status              — connected? last sync, next allowed call
    GET  /indiamart/leads               — the worklist, filtered and counted
    GET  /indiamart/leads/{id}          — one lead, including the raw payload
    PUT  /indiamart/leads/{id}          — status / notes
    POST /indiamart/leads/{id}/call     — log a click-to-call
    GET  /indiamart/products            — catalogue for the WhatsApp picker
    POST /indiamart/leads/{id}/whatsapp — send shop_now for a chosen product
    POST /indiamart/sync                — pull now instead of waiting
    POST /indiamart/push/{identifier}   — IndiaMART's real-time lead push
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from auth.clerk_auth import get_current_user as require_user, require_admin
from services import indiamart_leads
from services.marketing import products

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/indiamart",
    tags=["IndiaMART"],
    dependencies=[Depends(require_admin)],
)

# No auth dependency — see the module docstring. Registered on a separate router
# so the page permission on `router` above cannot be lost by accident here.
push_router = APIRouter(prefix="/indiamart", tags=["IndiaMART"])


def _actor(user: dict) -> str:
    return str((user or {}).get("sub") or (user or {}).get("user_id") or "")[:64]


# ── status ────────────────────────────────────────────────────────────────────


@router.get("/status")
def indiamart_status(request: Request, _=Depends(require_user)):
    """Is IndiaMART connected, and what has the sync been doing?

    Also returns the push URL to paste into Lead Manager. The request is only the
    last-resort fallback for deriving it — behind this app's Apache proxy it is
    the wrong URL. See indiamart_leads.push_url for why.
    """
    url = indiamart_leads.push_url(str(request.base_url))
    return {
        "configured": indiamart_leads.configured(),
        "sync": indiamart_leads.sync_state(),
        "statuses": list(indiamart_leads.LEAD_STATUSES),
        "query_types": indiamart_leads.QUERY_TYPE_LABELS,
        "push_url": url,
        # IndiaMART refuses a non-HTTPS webhook, and a localhost URL means the
        # server could not work out its own public address. Both are the admin's
        # problem to see rather than something to discover from missing leads.
        "push_url_usable": url.startswith("https://")
        and "localhost" not in url
        and "127.0.0.1" not in url,
        "min_interval_seconds": indiamart_leads.MIN_INTERVAL_SECONDS,
        "max_window_days": indiamart_leads.MAX_WINDOW_DAYS,
    }


# ── the worklist ──────────────────────────────────────────────────────────────


@router.get("/leads")
def list_leads(
    status: Optional[str] = None,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
    _=Depends(require_user),
):
    if status and status not in indiamart_leads.LEAD_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status '{status}'")
    return indiamart_leads.list_leads(
        status=status, query=query, limit=limit, offset=offset
    )


@router.get("/leads/{lead_id}")
def get_lead(lead_id: int, _=Depends(require_user)):
    lead = indiamart_leads.get_lead(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="No such lead")
    return {"lead": lead}


class LeadUpdate(BaseModel):
    status: Optional[str] = None
    notes: Optional[str] = None


@router.put("/leads/{lead_id}")
def update_lead(lead_id: int, body: LeadUpdate, _=Depends(require_user)):
    if body.status is None and body.notes is None:
        raise HTTPException(status_code=400, detail="Nothing to update")
    try:
        lead = indiamart_leads.update_lead(
            lead_id, status=body.status, notes=body.notes
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not lead:
        raise HTTPException(status_code=404, detail="No such lead")
    return {"lead": lead}


@router.post("/leads/{lead_id}/call")
def log_call(lead_id: int, user=Depends(require_user)):
    """Record that the admin pressed Call.

    The dial happens in their own phone or softphone through a tel: link — the
    browser cannot place a call and the server has no telephony. What this gives
    the table is the part that matters afterwards: which leads have actually been
    worked, and when.
    """
    lead = indiamart_leads.record_call(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="No such lead")
    logger.info("indiamart: call logged for lead %s by %s", lead_id, _actor(user))
    return {"lead": lead}


@router.get("/products")
def list_products(query: str = "", limit: int = 24, _=Depends(require_admin)):
    """The catalogue the WhatsApp dialog picks one product from.

    Same module and shape as GET /marketing/products — mirrored here rather than
    reused because that router is gated on the `marketing` page, which admin does
    not hold. Sending a lead a product is an admin action; briefing an agent is a
    manager one, so the two need different doors onto the same read-only list.
    """
    return {"products": products.search(query, limit=limit)}


class WhatsappSend(BaseModel):
    product_id: int


@router.post("/leads/{lead_id}/whatsapp")
async def send_whatsapp(
    lead_id: int, body: WhatsappSend, user=Depends(require_user)
):
    """Send the approved shop_now template for the product the admin picked."""
    result = await indiamart_leads.send_product_template(
        lead_id, body.product_id, actor=_actor(user)
    )
    if not result.get("ok"):
        # 502, not 400: the request was fine and the failure is downstream at
        # Meta or in the catalogue, and the message says which.
        raise HTTPException(status_code=502, detail=result.get("message"))
    return result


@router.post("/sync")
async def sync_now(days: Optional[int] = None, _=Depends(require_user)):
    """Pull from IndiaMART now rather than waiting for the backstop poller.

    Threaded because the cycle is a blocking HTTP call plus MySQL, and this
    worker's event loop is also serving live WhatsApp webhooks.
    """
    result = await asyncio.to_thread(indiamart_leads.run_pull_once, days=days)
    if result.get("throttled"):
        raise HTTPException(status_code=429, detail=result.get("message"))
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("message"))
    return result


# ── the push webhook ──────────────────────────────────────────────────────────


@push_router.post("/push/{identifier}")
async def indiamart_push(identifier: str, request: Request) -> Dict[str, Any]:
    """IndiaMART's real-time lead push.

    Answers 200 for anything it accepts, because IndiaMART's only success signal
    is the status code and a non-200 makes it retry — including for a lead we
    have already stored, which dedupe makes harmless but retries make noisy.

    Ingest is inline rather than backgrounded: it is a single indexed upsert, and
    returning 200 before the write would mean a lost lead is invisible to both
    sides. Contrast routes/affiliate_webhook.py, which backgrounds because its
    work includes a WhatsApp round trip.
    """
    expected = indiamart_leads.push_identifier()
    # Bytes, because compare_digest rejects a str carrying anything non-ASCII —
    # and the identifier here is whatever arrived in the URL, not our own value.
    if not expected or not hmac.compare_digest(
        identifier.encode("utf-8", "ignore"), expected.encode("utf-8")
    ):
        logger.warning("indiamart: push rejected — identifier mismatch")
        raise HTTPException(status_code=404, detail="Not found")

    try:
        payload = await request.json()
    except Exception:
        # Some integrations post form-encoded; take the body either way rather
        # than dropping a real lead over its content type.
        raw = (await request.body()).decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except Exception:
            logger.warning("indiamart: push body was not JSON: %s", raw[:300])
            raise HTTPException(status_code=400, detail="Expected a JSON body")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")

    result = await asyncio.to_thread(
        indiamart_leads.ingest_lead, payload, source="push"
    )
    logger.info("indiamart: push received %s", result)
    return {"CODE": 200, "STATUS": "SUCCESS", **result}
