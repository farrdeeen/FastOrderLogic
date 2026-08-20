"""An invoice never stays "sent" for a payment that never landed.

    python3 backend/tests/test_apply_rollback.py

"Mark draft invoices as sent first" is only ever a step towards attaching a
payment — Zoho refuses to pay a draft. So when the payment then fails, an
invoice left sent is a half-change: issued in the books, no money against it.

That is not hypothetical. Error 11086 ("Invalid account chosen") failed every
Axis/ICICI apply for a week while the mark-sent ahead of it succeeded.

No network — a fake session records the calls and can fail the payment on cue.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import zoho_reconciliation as zr  # noqa: E402

INVOICE = {"customer_id": "cust1", "balance": 2000.0}


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    """`pay_ok` decides whether the categorize call succeeds."""

    def __init__(self, pay_ok=True, already_sent=False):
        self.pay_ok = pay_ok
        self.already_sent = already_sent
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        return FakeResponse({"code": 0, "invoice": INVOICE})

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(url)
        if url.endswith("/status/sent"):
            # An invoice that was ALREADY sent errors here — nothing changed,
            # so nothing is ours to roll back.
            if self.already_sent:
                return FakeResponse({"code": 4000, "message": "Invoice already sent"})
            return FakeResponse({"code": 0, "message": "Invoice status changed"})
        if url.endswith("/status/draft"):
            return FakeResponse({"code": 0, "message": "Invoice status changed"})
        if "categorize" in url:
            if self.pay_ok:
                return FakeResponse({"code": 0, "message": "categorized"})
            return FakeResponse({"code": 11086, "message": "Invalid account chosen."})
        raise AssertionError(f"unexpected POST {url}")


SELECTION = [{
    "transaction_id": "txn1", "invoice_id": "inv1", "amount": 2000.0,
    "date": "2026-08-20", "reference_number": "UTR1", "account_id": "acct1",
}]


def _drafted(session):
    return [c for c in session.calls if c.endswith("/status/draft")]


def test_a_failed_payment_puts_the_invoice_back_to_draft():
    session = FakeSession(pay_ok=False)
    out = zr.apply_matches(session, {}, SELECTION, mark_sent=True)

    assert out["applied"] == 0 and out["failed"] == 1
    assert len(_drafted(session)) == 1, "invoice was left sent with no payment"
    assert out["reverted_to_draft"][0] == {
        "invoice_id": "inv1", "ok": True, "message": "Invoice status changed",
    }


def test_a_successful_payment_leaves_the_invoice_sent():
    session = FakeSession(pay_ok=True)
    out = zr.apply_matches(session, {}, SELECTION, mark_sent=True)

    assert out["applied"] == 1
    assert _drafted(session) == [], "a paid invoice must not be pushed back to draft"


def test_an_already_sent_invoice_is_never_reverted():
    """We only undo a transition we made — someone else's `sent` stays sent."""
    session = FakeSession(pay_ok=False, already_sent=True)
    out = zr.apply_matches(session, {}, SELECTION, mark_sent=True)

    assert out["failed"] == 1
    assert _drafted(session) == []


def test_one_failed_instalment_does_not_undraft_a_part_paid_invoice():
    """Split payments: if any instalment landed, the invoice keeps its status."""
    class HalfFailing(FakeSession):
        def __init__(self):
            super().__init__()
            self.seen = 0

        def post(self, url, headers=None, json=None, timeout=None):
            if "categorize" in url:
                self.seen += 1
                self.calls.append(url)
                # First instalment succeeds, second fails.
                return FakeResponse(
                    {"code": 0, "message": "categorized"} if self.seen == 1
                    else {"code": 11086, "message": "Invalid account chosen."}
                )
            return super().post(url, headers=headers, json=json, timeout=timeout)

    session = HalfFailing()
    two = [dict(SELECTION[0]), dict(SELECTION[0], transaction_id="txn2")]
    out = zr.apply_matches(session, {}, two, mark_sent=True)

    assert out["applied"] == 1 and out["failed"] == 1
    assert _drafted(session) == [], "an invoice with a real payment must stay sent"


if __name__ == "__main__":
    test_a_failed_payment_puts_the_invoice_back_to_draft()
    test_a_successful_payment_leaves_the_invoice_sent()
    test_an_already_sent_invoice_is_never_reverted()
    test_one_failed_instalment_does_not_undraft_a_part_paid_invoice()
    print("✅ apply rollback: no invoice is left sent for a payment that failed")
