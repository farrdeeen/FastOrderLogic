"""
services/calling/provider.py
────────────────────────────
The telephony seam. Everything above this file — state machine, ringing,
monitoring, takeover, recording, transcripts, tools — is unaware of how the call
physically arrived.

`CallProvider` is deliberately tiny. A provider's whole job is: put a call into
the module, and take it back out again. Audio does not appear in this interface
because in Phase 1 the browser carries it and in Phase 2 Asterisk will; neither
routes media through Python.

    TestCallProvider      Phase 1. Fabricates an inbound call from a scenario.
                          No SIM, no Asterisk, no SIP, no external provider.
    AsteriskCallProvider  Phase 2. Not written yet, and nothing here is shaped
                          around it beyond this ABC — see ARCHITECTURE.md §3 for
                          the contract it will satisfy.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from typing import Optional

from . import store


class CallProvider(ABC):
    """How a call gets in and out. Two methods and a capability report."""

    name: str = "abstract"
    mode: str = "test"

    @abstractmethod
    def start_inbound_call(self, **kwargs) -> dict:
        """Register a new inbound call and return its `calls` row."""

    @abstractmethod
    def hangup(self, call_id: str, reason: str = "") -> None:
        """Release the underlying channel. Idempotent."""

    def capabilities(self) -> dict:
        """What the UI may promise the operator.

        `server_audio` False means the audio path lives in the browser, so the
        connection panel must say TEST MODE rather than render a signal strength
        nobody measured."""
        return {
            "provider": self.name,
            "mode": self.mode,
            "server_audio": False,
            "recording": "client",
            "real_signal": False,
        }


# ── Test scenarios ────────────────────────────────────────────────────────────
#
# The caller number is what makes a scenario real rather than staged: the AI is
# given nothing but the number, and every fact it then states has to come back
# from the existing services. "Order Status Customer" therefore does not carry a
# canned order — it carries a number that the live order service is expected to
# find something for.

SCENARIOS: dict[str, dict] = {
    "test_customer": {
        "label": "Test Customer",
        "hint": "Known number, generic enquiry. Exercises customer lookup + knowledge.",
        "number": None,          # filled from the most recent real customer
        "opening": "Hello?",
    },
    "unknown_customer": {
        "label": "Unknown Customer",
        "hint": "A number with no history. The AI must not invent one.",
        "number": "random",
        "opening": "Hi, is this mTm DaSh?",
    },
    "order_status": {
        "label": "Order Status Customer",
        "hint": "Number that has orders. Exercises the existing order service + courier tracking.",
        "number": None,
        "opening": "Where is my order?",
    },
    "order_by_id": {
        "label": "Order Status via Order ID",
        "hint": "Number with no orders, so the AI has to ask for an Order ID.",
        "number": "random",
        "opening": "I want to track my order",
    },
    "product_inquiry": {
        "label": "Product Inquiry Customer",
        "hint": "Exercises catalogue search and the product knowledge in the brain.",
        "number": None,
        "opening": "What fingerprint scanners do you have?",
    },
    "whatsapp": {
        "label": "WhatsApp Customer",
        "hint": "Asks for a link. Exercises number confirmation + the existing shop_now template.",
        "number": None,
        "opening": "Can you send me the details on WhatsApp?",
    },
}


def _random_indian_mobile() -> str:
    """A +91 98XXXXXXXX-shaped number for a caller with no history.

    Deliberately in the 98 series and deliberately random: a fixed number would
    accumulate a history over repeated tests and stop being an unknown caller."""
    return "91" + "98" + "".join(str(random.randint(0, 9)) for _ in range(8))


class TestCallProvider(CallProvider):
    """Phase 1 provider. Fabricates the cellular leg and nothing else.

    Everything downstream of the number — customer lookup, the AI, the tools, the
    ringing, the takeover, the recording — is the real code path. The only thing
    simulated here is the SIM."""

    name = "test"
    mode = "test"

    def start_inbound_call(self, *, scenario: str = "test_customer", caller_number: str = "", **_) -> dict:
        spec = SCENARIOS.get(scenario) or SCENARIOS["test_customer"]
        number = (caller_number or "").strip()
        if not number:
            number = _random_indian_mobile() if spec["number"] == "random" else (
                _pick_real_number(scenario) or _random_indian_mobile()
            )
        return store.create_call(
            caller_number=number,
            provider=self.name,
            mode=self.mode,
            scenario=scenario,
        )

    def hangup(self, call_id: str, reason: str = "") -> None:
        # No channel to release — the browser owns the audio. The state machine
        # move is done by the caller, so this stays a no-op rather than a second
        # place that can end a call.
        return None


def _pick_real_number(scenario: str) -> Optional[str]:
    """A real customer number, so the test call exercises real lookups.

    `order_status` wants a number that actually has an order; the rest just want
    a number the customer tables know. Returns None on any failure — the caller
    falls back to a random number, which is still a valid test."""
    from sqlalchemy import text

    from database import SessionLocal

    if scenario == "order_status":
        sql = """
            SELECT COALESCE(c.mobile, oc.mobile) AS mobile
            FROM orders o
            LEFT JOIN customer c ON c.customer_id = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            WHERE COALESCE(c.mobile, oc.mobile) IS NOT NULL
            ORDER BY o.created_at DESC
            LIMIT 1
        """
    else:
        sql = """
            SELECT mobile FROM customer
            WHERE mobile IS NOT NULL AND mobile <> ''
            ORDER BY customer_id DESC LIMIT 1
        """
    try:
        db = SessionLocal()
        try:
            row = db.execute(text(sql)).first()
        finally:
            db.close()
    except Exception:
        return None
    if not row or not row[0]:
        return None
    digits = "".join(ch for ch in str(row[0]) if ch.isdigit())[-10:]
    return f"91{digits}" if len(digits) == 10 else None


#: The active provider. Phase 2 swaps this for AsteriskCallProvider once an
#: enabled asterisk integration exists — one line, and nothing above it changes.
_PROVIDER: CallProvider = TestCallProvider()


def current() -> CallProvider:
    return _PROVIDER
