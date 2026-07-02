"""
routes/affiliate_webhook.py
────────────────────────────
Push endpoint mtm-store calls immediately after inserting a new affiliate_leads
row, so the 'shop_now' WhatsApp template goes out right away instead of
waiting on the backstop poller (services/affiliate_lead_poller.py).
"""

import logging
import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["Affiliate Leads"])

_WEBHOOK_SECRET = os.getenv("AFFILIATE_LEAD_WEBHOOK_SECRET", "")


class AffiliateLeadCreatedPayload(BaseModel):
    lead_id: int


@router.post("/affiliate-lead-created")
async def affiliate_lead_created(
    payload: AffiliateLeadCreatedPayload,
    background: BackgroundTasks,
    x_webhook_secret: Optional[str] = Header(None),
):
    """
    mtm-store calls this right after `INSERT INTO affiliate_leads` commits.
    Returns immediately; the actual send + chat-tagging runs in the background
    so mtm-store's request never blocks on a WhatsApp API round-trip.
    """
    if _WEBHOOK_SECRET and x_webhook_secret != _WEBHOOK_SECRET:
        logger.warning("Affiliate lead webhook: bad/missing secret for lead_id=%s", payload.lead_id)
        raise HTTPException(status_code=401, detail="Invalid webhook secret")

    from services.affiliate_lead_poller import notify_lead_created_and_mark

    background.add_task(notify_lead_created_and_mark, payload.lead_id, "webhook")
    return {"status": "accepted", "lead_id": payload.lead_id}
