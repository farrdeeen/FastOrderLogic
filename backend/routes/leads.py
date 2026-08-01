"""
routes/leads.py
───────────────
The "Book a call" form on the public /ai-agents page.

This is the only unauthenticated endpoint in the app that sends mail, which makes
it the only one a spam bot can turn into an outbound relay. Three cheap defences,
in the order they actually catch things:

  1. Honeypot — `company_website` is rendered off-screen and left empty by humans.
     Bots fill every input they find. Filled means silently accepted-and-dropped,
     so the bot never learns it was caught.
  2. Per-IP rate limit — a small in-process window. Deliberately in-memory rather
     than in MySQL: this runs across a handful of gunicorn workers, a bot that
     gets 3× the limit because it hit 3 workers is still rate-limited by any
     meaningful measure, and a table write per bot request is the thing we are
     trying to avoid in the first place.
  3. Field caps — every string is length-bounded before it reaches the mailer,
     and the mailer strips CR/LF from anything bound for a header.

The response is deliberately the same whether the mail actually went out or SMTP
is unconfigured. A public form that reports mail-server state is telling an
attacker about your infrastructure, and the visitor can do nothing with it either.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from threading import Lock

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from services import email_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/leads", tags=["leads"])

# Per-IP: at most this many submissions per window.
_MAX_PER_WINDOW = 3
_WINDOW_SECONDS = 600

_hits: dict[str, list[float]] = {}
_hits_lock = Lock()

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


class LeadIn(BaseModel):
    name: str = Field("", max_length=120)
    company: str = Field("", max_length=120)
    email: str = Field("", max_length=160)
    phone: str = Field("", max_length=40)
    business_type: str = Field("", max_length=60)
    monthly_orders: str = Field("", max_length=60)
    message: str = Field("", max_length=2000)
    source: str = Field("ai-agents page", max_length=80)
    # Honeypot. Must stay empty.
    company_website: str = Field("", max_length=200)


def _client_ip(request: Request) -> str:
    """Best-effort client IP. Apache fronts this, so trust the first XFF hop."""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _rate_limited(ip: str) -> bool:
    now = time.time()
    cutoff = now - _WINDOW_SECONDS
    with _hits_lock:
        seen = [t for t in _hits.get(ip, []) if t > cutoff]
        # Opportunistic sweep so the dict cannot grow without bound.
        if len(_hits) > 2000:
            for key in [k for k, v in _hits.items() if not any(t > cutoff for t in v)]:
                _hits.pop(key, None)
        if len(seen) >= _MAX_PER_WINDOW:
            _hits[ip] = seen
            return True
        seen.append(now)
        _hits[ip] = seen
    return False


@router.post("/book-call")
async def book_call(payload: LeadIn, request: Request):
    ip = _client_ip(request)

    # 1 — honeypot. Look successful; do nothing.
    if payload.company_website.strip():
        logger.info("leads.book_call: honeypot tripped from %s", ip)
        return {"ok": True}

    # 2 — required fields. Name plus one way to reach them back.
    name = " ".join(payload.name.split())
    email = payload.email.strip()
    phone = " ".join(payload.phone.split())
    if not name:
        return {"ok": False, "error": "Please tell us your name."}
    if not email and not phone:
        return {"ok": False, "error": "Please leave an email address or a phone number."}
    if email and not _EMAIL_RE.match(email):
        return {"ok": False, "error": "That email address does not look right."}

    # 3 — rate limit, checked after validation so a typo does not burn a slot.
    if _rate_limited(ip):
        logger.info("leads.book_call: rate limited %s", ip)
        return {"ok": False, "error": "Too many requests. Please try again in a few minutes."}

    lead = {
        "name": name,
        "company": payload.company,
        "email": email,
        "phone": phone,
        "business_type": payload.business_type,
        "monthly_orders": payload.monthly_orders,
        "message": payload.message,
        "source": payload.source,
        # IST: the sales desk reads these, and a UTC stamp costs them a mental
        # conversion on every single lead.
        "received_at": datetime.now(timezone(timedelta(hours=5, minutes=30)))
                               .strftime("%d %b %Y, %I:%M %p IST"),
    }

    try:
        sent = email_service.send_lead_email(lead)
        # Always log the lead, so an SMTP outage never means a lost enquiry —
        # the record is recoverable from the application log.
        logger.info(
            "leads.book_call: lead received (emailed=%s) name=%r company=%r email=%r phone=%r",
            sent, name, payload.company, email, phone,
        )
    except Exception as exc:
        logger.exception("leads.book_call: unexpected failure: %s", exc)
        return {"ok": False, "error": "Something went wrong. Please try again."}

    return {"ok": True}
