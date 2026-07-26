"""
services/pincode_lookup.py
──────────────────────────
Fill in the city and state from a 6-digit pincode.

Why: customers type an address the way they'd say it out loud — "Noida sector 63,
CHHIJARSI colony, Aasram wali gali" then just "201301", or "Village.garojan /
District.golpaea / State.Assam / Pin code.783330". The LLM then had to invent the
`city`/`state` JSON fields, and when it left one blank the order was REJECTED with
"Missing required order fields: city" — after the customer had already confirmed.
The pincode determines both, so the server should never have to ask.

Two tiers, cheapest first:
  1. Our OWN order history (`address` table) — instant, offline, no API key, and
     already covers ~3,100 pincodes we've shipped to.
  2. Delhivery's pin-codes API — covers everything else (returns `district` +
     `state_code`). Only called when tier 1 misses, and the result is cached for
     the process lifetime, so a given pincode costs at most one lookup.

Everything degrades to None. A lookup failure must leave the order flow exactly
where it was (asking the customer), never break it.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from sqlalchemy import text

logger = logging.getLogger(__name__)

# pincode -> {"city": str, "state": str} | None (None = looked up, not found)
_CACHE: dict[str, Optional[dict]] = {}

_PIN_RE = re.compile(r"^[1-9][0-9]{5}$")


def normalise(pincode) -> str:
    """A bare 6-digit Indian pincode, or "" if it isn't one."""
    digits = re.sub(r"\D", "", str(pincode or ""))
    return digits if _PIN_RE.match(digits) else ""


def resolve_local(db, pincode) -> Optional[dict]:
    """City/state from addresses we have already shipped to. Sync and cheap — safe
    on the order-placement path. Picks the most frequent spelling for the pincode
    so one typo'd historical row can't win."""
    pin = normalise(pincode)
    if not pin:
        return None
    if pin in _CACHE:
        return _CACHE[pin]
    try:
        row = db.execute(
            text("""
                SELECT a.city AS city, s.name AS state, COUNT(*) AS n
                FROM address a
                LEFT JOIN state s ON s.state_id = a.state_id
                WHERE a.pincode = :pin
                  AND COALESCE(a.city, '') <> ''
                  AND s.name IS NOT NULL
                GROUP BY a.city, s.name
                ORDER BY n DESC
                LIMIT 1
            """),
            {"pin": pin},
        ).mappings().first()
    except Exception as exc:
        logger.debug("pincode local lookup failed for %s: %s", pin, exc)
        return None

    if not row:
        return None                     # not cached as a miss: tier 2 may still find it
    hit = {"city": str(row["city"]).strip(), "state": str(row["state"]).strip(), "source": "history"}
    _CACHE[pin] = hit
    return hit


async def resolve(db, pincode) -> Optional[dict]:
    """City/state for a pincode: our own history first, then Delhivery. Async
    because tier 2 is a network call — never call this from inside a sync DB
    transaction on the request path."""
    pin = normalise(pincode)
    if not pin:
        return None

    local = resolve_local(db, pin)
    if local:
        return local
    if pin in _CACHE:
        return _CACHE[pin]              # already looked up remotely and missed

    try:
        from routes.delhivery import check_serviceability
        data = await check_serviceability(pin)
        city = str((data or {}).get("city") or "").strip()
        state = str((data or {}).get("state") or "").strip()
        if city and state:
            hit = {"city": city, "state": state, "source": "delhivery"}
            _CACHE[pin] = hit
            return hit
    except Exception as exc:
        logger.debug("pincode courier lookup failed for %s: %s", pin, exc)
        return None                     # transient — don't cache a network failure

    _CACHE[pin] = None
    return None


def _pin_in(*values) -> str:
    """First 6-digit pincode found in any of `values` (e.g. a free-text address)."""
    for value in values:
        for candidate in re.findall(r"\b[1-9][0-9]{5}\b", str(value or "")):
            return candidate
    return ""


async def backfill_location(db, order_data: dict) -> list[str]:
    """Fill blank city/state on an AI order from its pincode, in place.

    Also recovers the pincode itself from the free-text address when the LLM left
    the field empty but wrote it into the address line. Returns the names of the
    fields it filled, for logging."""
    filled: list[str] = []

    pin = normalise(order_data.get("pincode"))
    if not pin:
        pin = _pin_in(order_data.get("address"), order_data.get("city"), order_data.get("state"))
        if pin:
            order_data["pincode"] = pin
            filled.append("pincode")
    if not pin:
        return filled

    needs_city = not str(order_data.get("city") or "").strip()
    needs_state = not str(order_data.get("state") or "").strip()
    if not (needs_city or needs_state):
        return filled

    hit = await resolve(db, pin)
    if not hit:
        return filled
    if needs_city and hit["city"]:
        order_data["city"] = hit["city"]
        filled.append("city")
    if needs_state and hit["state"]:
        order_data["state"] = hit["state"]
        filled.append("state")
    return filled
