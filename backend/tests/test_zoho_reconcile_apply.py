"""Reconciliation apply must send account_id, or Zoho rejects it.

    python3 backend/tests/test_zoho_reconcile_apply.py

Reproduces the production failure of 13 Aug 2026: apply_matches switched from
/match to /categorize/customerpayments (to support split payments) but never
carried account_id through, so every live apply came back
code 11086 "Invalid account chosen" for Axis and ICICI.

No DB, no network — a fake requests.Session records the JSON body it was
posted so the payload shape is pinned without hitting Zoho.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import zoho_reconciliation as zr  # noqa: E402

INVOICE = {"customer_id": "cust1", "balance": 2000.0}


class FakeSession:
    def __init__(self):
        self.posts = []

    def get(self, url, headers=None, params=None, timeout=None):
        return _Resp({"code": 0, "invoice": INVOICE})

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append((url, json))
        return _Resp({"code": 0, "message": "The transaction(s) have been categorized."})


class _Resp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def test_apply_sends_the_transactions_own_account_id():
    session = FakeSession()
    result = zr.apply_matches(
        session,
        headers={},
        selections=[{
            "transaction_id": "txn1",
            "invoice_id": "inv1",
            "amount": 2000.0,
            "date": "2026-08-13",
            "reference_number": "UTR123",
            "account_id": "657895000013113547",  # Axis Bank
        }],
    )
    assert result["applied"] == 1
    categorize_calls = [p for u, p in session.posts if "categorize" in u]
    assert len(categorize_calls) == 1
    assert categorize_calls[0]["account_id"] == "657895000013113547"


if __name__ == "__main__":
    test_apply_sends_the_transactions_own_account_id()
    print("✅ zoho reconcile apply: account_id reaches the categorize payload")
