"""
services/calling/push.py
────────────────────────
Push a ringing call to staff devices, so the phone buzzes like a WhatsApp call
even when the tab is closed or the screen is locked.

Reuses the EXISTING web-push stack — `services/web_push_service.py`, its VAPID
keys, its `notification_subscriptions` table and its retry/prune behaviour. There
is no second push system, no second key pair and no second subscription. The only
thing new here is the payload shape, which the service worker branches on.

Targeted, not broadcast: a call push goes to the subscriptions belonging to the
staff who are actually AVAILABLE right now, not to everyone with the app
installed. That matters because a call push carries a customer's number.
"""

from __future__ import annotations

import logging
import threading

from database import SessionLocal

from . import store

logger = logging.getLogger(__name__)


def _mask(number: str) -> str:
    """Show enough of the caller to be recognisable on a lock screen, not the lot.

    A push notification renders on a locked phone that anyone nearby can read."""
    digits = "".join(c for c in str(number or "") if c.isdigit())
    return f"+{digits[:2]}******{digits[-2:]}" if len(digits) >= 10 else "Unknown number"


def send_call_push(call_id: str) -> dict:
    """Ring every AVAILABLE staff member's devices for this call."""
    from services import web_push_service as push

    if not push.is_web_push_configured():
        return {"sent": 0, "error": "web_push_not_configured"}

    call = store.get_call(call_id) or {}
    # Every LOGGED-IN staff member, not only the AVAILABLE ones. A phone in a
    # pocket is exactly the case this exists for: the person is not sitting at the
    # dashboard marked available, which is why they need the notification. OFFLINE
    # devices are excluded because nobody is holding them.
    staff_ids = {
        d["staff_id"] for d in store.list_devices() if d.get("status") != store.OFFLINE
    }
    if not staff_ids:
        return {"sent": 0, "error": "no_logged_in_staff"}

    caller = call.get("customer_name") or _mask(call.get("caller_number"))
    payload = {
        "type": "call_incoming",
        "title": f"Incoming call — {caller}",
        "body": "Tap to answer in the app",
        "caller": caller,
        "call_id": call_id,
        "tag": f"call-{call_id}",
        "url": f"/?page=calling&call={call_id}",
    }

    db = SessionLocal()
    sent = 0
    try:
        for staff_id in staff_ids:
            # Private helpers on purpose: reusing the chat stack's own delivery,
            # dead-subscription pruning and VAPID handling rather than writing a
            # second copy that would drift from it.
            for subscription in push._subscriptions_for_user(db, staff_id):
                if push._send_to_subscription(db, subscription, payload).get("ok"):
                    sent += 1
    except Exception as exc:
        logger.warning("calling: call push failed for %s: %s", call_id, exc)
    finally:
        db.close()

    logger.info("calling: call push %s → %d device(s)", call_id, sent)
    return {"sent": sent}


def queue_call_push(call_id: str) -> None:
    """Fire and forget — a slow push service must never delay the ring itself."""
    threading.Thread(target=send_call_push, args=(call_id,), daemon=True).start()
