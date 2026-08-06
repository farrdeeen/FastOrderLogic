"""
services/razorpay_dropoffs.py
─────────────────────────────
"Payment page dropouts" straight from the Razorpay API — the customers who
reached the payment screen and never completed.

Razorpay creates a `payment` entity the moment a customer submits on the checkout
screen, so its state tells us exactly what happened:

    captured / authorized  money moved (or is blocked on the card) — NOT a dropout
    failed                 attempted and declined / abandoned mid-flow
    created                landed on the screen, started, never finished

So a dropout = an attempt in `failed`/`created` where that same order never went
on to succeed (a retry that worked is not a dropout).

Mapping an attempt back to our order: every link we create carries
reference_id + notes.order_id = our order_id and the description
"Payment for Order <id>" (see services/payment_service.py), so any of those three
resolves it — and with the order_id we can show the items from our own DB.

Read-only: this module only ever GETs from Razorpay. Results are cached in-process
(default 5 min) because the dashboard KPI refreshes on every order/chat event and
must not turn into an API hammer.
"""

from __future__ import annotations

import os
import re
import time
import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

RAZORPAY_API_BASE = os.getenv("RAZORPAY_API_BASE", "https://api.razorpay.com/v1")
_CACHE_TTL = int(os.getenv("RAZORPAY_DROPOFF_CACHE_SECONDS", "300"))
# Razorpay caps `count` at 100 per page; stop after this many pages so a huge
# window can never stall the dashboard.
_PAGE = 100
_MAX_PAGES = 10

# The customer's side of the payment is done in these states — never a dropout.
_SUCCESS = {"captured", "authorized", "refunded"}
# Reached the screen, did not complete.
_DROPPED = {"created", "failed"}

# "Payment for Order 00042#00007" → 00042#00007 (our create_payment_link_details
# description format; order ids are "{ocid:05d}#{suffix:05d}").
_ORDER_RE = re.compile(r"Payment for Order\s+([A-Za-z0-9#_\-/]+)")

_cache: dict[tuple, tuple[float, dict]] = {}


def _snap(ts: int) -> int:
    """Round a unix second down to the start of its cache period, so a window
    that tracks "now" stays put long enough for the cache to be worth having.
    Costs at most _CACHE_TTL seconds of freshness — which a TTL cache spends
    anyway. Already-stable edges (midnight, a month start) are unaffected."""
    step = max(1, _CACHE_TTL)
    return int(ts) // step * step


def _keys() -> tuple[Optional[str], Optional[str]]:
    return os.getenv("RAZORPAY_API_KEY"), os.getenv("RAZORPAY_API_SECRET")


def _order_id_of(payment: dict) -> str:
    notes = payment.get("notes")
    if isinstance(notes, dict):
        oid = str(notes.get("order_id") or "").strip()
        if oid:
            return oid
    match = _ORDER_RE.search(str(payment.get("description") or ""))
    return match.group(1).strip() if match else ""


def _fetch_payments(since_ts: int, until_ts: int) -> list[dict]:
    """Every payment attempt Razorpay recorded in the window (all statuses)."""
    key, secret = _keys()
    items: list[dict] = []
    with httpx.Client(timeout=25) as client:
        for page in range(_MAX_PAGES):
            resp = client.get(
                f"{RAZORPAY_API_BASE.rstrip('/')}/payments",
                auth=(key, secret),
                params={"from": since_ts, "to": until_ts, "count": _PAGE, "skip": page * _PAGE},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            batch = (resp.json() or {}).get("items") or []
            items.extend(batch)
            if len(batch) < _PAGE:
                break
    return items


def fetch_dropouts(since_ts: int, until_ts: int, force: bool = False) -> dict:
    """
    {"available": bool, "rows": [...], "error": str|None}

    `available` is False when the API is unreachable or the keys are missing —
    the caller should render "—" rather than a misleading 0.
    """
    key, secret = _keys()
    if not key or not secret:
        return {"available": False, "rows": [], "error": "Razorpay API key/secret not configured"}

    # Snap both ends of the window down to a whole cache period BEFORE the key is
    # built. Callers pass a window that ends at "now" and (for the N-day periods)
    # starts at "now minus N days", so both edges moved every second and the key
    # below was unique on every single request — the cache could never hit, and
    # every dashboard load paid a fresh multi-page walk of the Razorpay API.
    # Snapping the window itself, not just the key, keeps a cached entry a true
    # answer for the key it is filed under.
    since_ts, until_ts = _snap(since_ts), _snap(until_ts)

    ck = (since_ts, until_ts)
    hit = _cache.get(ck)
    if hit and not force and (time.time() - hit[0]) < _CACHE_TTL:
        return hit[1]

    try:
        payments = _fetch_payments(since_ts, until_ts)
    except Exception as exc:
        logger.warning("razorpay dropouts fetch failed: %s", exc)
        # Serve a stale cache rather than a zero if we have one.
        if hit:
            stale = dict(hit[1])
            stale["error"] = f"Showing cached data — Razorpay unreachable ({exc})"
            return stale
        return {"available": False, "rows": [], "error": str(exc)}

    groups: dict[str, dict] = {}
    converted: set[str] = set()

    for p in payments:
        status = str(p.get("status") or "").lower()
        order_id = _order_id_of(p)
        contact = str(p.get("contact") or "").strip()
        email = str(p.get("email") or "").strip()
        # Unresolved attempts still group per person so one customer's three
        # failed tries read as one dropout, not three.
        gk = order_id or f"rzp:{contact or email or p.get('id')}"

        if status in _SUCCESS:
            converted.add(gk)
            continue
        if status not in _DROPPED:
            continue

        created = int(p.get("created_at") or 0)
        g = groups.setdefault(gk, {
            "order_id": order_id,
            "payment_id": p.get("id"),
            "phone": contact,
            "email": email,
            "amount": 0.0,
            "attempts": 0,
            "last_attempt_ts": 0,
            "method": "",
            "status": status,
            "error": "",
        })
        g["attempts"] += 1
        g["amount"] = max(g["amount"], float(p.get("amount") or 0) / 100.0)
        if created >= g["last_attempt_ts"]:
            g.update({
                "last_attempt_ts": created,
                "payment_id": p.get("id"),
                "method": p.get("method") or "",
                "status": status,
                "error": str(p.get("error_description") or "").strip(),
                "phone": contact or g["phone"],
                "email": email or g["email"],
            })

    rows = [g for gk, g in groups.items() if gk not in converted]
    rows.sort(key=lambda r: r["last_attempt_ts"], reverse=True)

    result = {"available": True, "rows": rows, "error": None}
    _cache[ck] = (time.time(), result)
    return result
