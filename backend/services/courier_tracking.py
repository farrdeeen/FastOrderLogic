"""
services/courier_tracking.py
────────────────────────────
Where a shipment is tracked, per courier — the ONE place the customer-facing
tracking URL is built.

Why it is its own module (no imports beyond stdlib): the dispatch slip, the
WhatsApp dispatch message and the AI's ORDER FACTS all need this, and those three
modules already import each other. Anything heavier here (PIL, chat_service) would
close an import cycle. It also means the URL can't drift between them — the
original bug was `https://www.delhivery.com/track-v2/package/{awb}` hardcoded in
two places, so every Ekart shipment sent the customer a Delhivery link for an AWB
Delhivery has never heard of (an Ekart AWB is its aggregator tracking_id).

`orders.courier_partner` is NULL for orders shipped before Ekart existed → those
are Delhivery.
"""

from __future__ import annotations

DEFAULT_COURIER = "delhivery"

COURIERS: dict[str, dict] = {
    "delhivery": {
        "label": "Delhivery",
        "track": "https://www.delhivery.com/track-v2/package/{awb}",
        "domain": "delhivery.com",
    },
    "ekart": {
        "label": "Ekart",
        "track": "https://app.elite.ekartlogistics.in/track/{awb}",
        "domain": "app.elite.ekartlogistics.in",
    },
}

# Domains Aria is allowed to send a tracking link on. Fed into the system prompt's
# generated link allowlist, because STRICT RULE 6 ("only mtm-store.com links plus
# our official ones") would otherwise make the model drop a carrier link we handed
# it in ORDER FACTS.
TRACKING_DOMAINS = [spec["domain"] for spec in COURIERS.values()]


def resolve(courier_partner) -> str:
    """Normalise a stored courier_partner to a key of COURIERS."""
    courier = str(courier_partner or "").strip().lower()
    return courier if courier in COURIERS else DEFAULT_COURIER


def tracking_for(order) -> dict:
    """`{courier, label, awb, link}` for an order row (dict or ORM object).

    `link` is "" when there is no usable AWB yet, so callers can just test it
    instead of re-deriving the "To be assigned" rule."""
    get = order.get if hasattr(order, "get") else (lambda k, d=None: getattr(order, k, d))
    courier = resolve(get("courier_partner"))
    spec = COURIERS[courier]
    awb = str(get("awb_number") or "").strip()
    usable = bool(awb) and awb.lower() != "to be assigned"
    return {
        "courier": courier,
        "label": spec["label"],
        "awb": awb,
        "link": spec["track"].format(awb=awb) if usable else "",
    }


# ── Zoho invoice "Dispatched Through" ────────────────────────────────────────
# Real waybills are recognised by shape (same rule as
# services/shipment_tracker._COURIER_FROM_AWB_SQL): courier_partner can't be
# trusted on its own, live rows carry 'delhivery' under "Self Collect". Anything
# else is a staffer's typed note: a known spelling ("slf", "PORTER") is
# normalised to the Zoho dropdown option, and anything unrecognised ("By Hand
# Pankaj Roy") is sent as typed, so the field is never left empty. The field is
# a dropdown in Zoho; if it refuses a value, create_invoice drops the field
# rather than fail the invoice.
ZOHO_DISPATCH_FIELD_ID = "657895000017900788"

_DISPATCH_KEYWORDS = (
    (("self", "slf", "salf", "slef", "pick"), "Self Pickup"),
    (("porter",), "Porter"),
    (("dtdc",), "DTDC"),
    (("anjani",), "Anjani"),
    (("kia",), "Kia Logistics"),
    (("trackon",), "TrackOn"),
    (("delhivery",), "Delhivery"),
    (("ekart",), "Ekart"),
)


def dispatched_via(awb_number, courier_partner=None):
    """Courier / dropdown option for an order's dispatch, else the AWB text as
    typed. None only when there is no AWB at all."""
    import re

    awb = str(awb_number or "").strip()
    if not awb or awb.lower() in ("to be assigned", "na"):
        return None
    if re.fullmatch(r"[A-Za-z]{4}[0-9]{10}", awb) or (
        str(courier_partner or "").lower() == "ekart" and re.fullmatch(r"[A-Za-z0-9]{8,}", awb)
    ):
        return "Ekart"
    if re.fullmatch(r"[0-9]{11,14}", awb):
        return "Delhivery"
    low = awb.lower()
    for keys, option in _DISPATCH_KEYWORDS:
        if any(k in low for k in keys):
            return option
    return awb
