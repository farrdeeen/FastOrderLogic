"""The order mail sales actually receives — one format, and a safe Subject line.

    python3 backend/tests/test_order_email.py

No SMTP, no DB: a fake session answers the two queries send_order_email makes and
_send is captured instead of dialling out. What matters here is that offline and
AI orders still produce a mail (the store app never sees them) and that a hostile
customer name cannot break the Subject header.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import email_service  # noqa: E402


class FakeResult:
    def __init__(self, row=None, rows=None):
        self._row, self._rows = row, rows or []

    def mappings(self):
        return self

    def first(self):
        return self._row

    def all(self):
        return self._rows


class FakeDB:
    """Answers the order lookup, then the items lookup."""

    def __init__(self, order_row):
        self.order_row = order_row
        self.calls = 0

    def execute(self, statement, params=None):
        self.calls += 1
        if self.calls == 1:
            return FakeResult(row=self.order_row)
        return FakeResult(rows=[{"name": "DaSh Printer", "qty": 1, "total": 3158.0}])


ORDER = {
    "order_id": "00179#06049",
    "total_amount": 13393.0,
    "payment_status": "pending",
    "created_at": "2026-08-13 18:15:13",
    "cust_name": "KHOKAN SK",
    "cust_email": "khokan@example.com",
    "cust_mobile": "9876543210",
    "address_line": "12 Main Road",
    "locality": "Sector 4",
    "landmark": "",
    "city": "Morena",
    "pincode": "476001",
    "state_name": "Madhya Pradesh",
}


def _capture(order_row, monkey_cfg=True):
    sent = []
    original_send, original_cfg = email_service._send, email_service._smtp_config
    email_service._send = lambda cfg, to, subject, body, *a, **k: sent.append((to, subject, body))
    if monkey_cfg:
        email_service._smtp_config = lambda: {"host": "x", "port": 587, "user": "u",
                                              "password": "p", "from": "f", "tls": True}
    try:
        email_service.send_order_email(FakeDB(order_row), order_row["order_id"])
    finally:
        email_service._send, email_service._smtp_config = original_send, original_cfg
    return sent


def test_sales_gets_the_dash_format():
    sent = _capture(dict(ORDER))
    to, subject, body = sent[0]
    assert to == [email_service._ADMIN_EMAIL]
    # Same shape the store app sends for website orders, so sales sees one kind
    # of mail no matter which channel the order came from.
    assert subject == "Unpaid: New DaSh order 00179#06049 — KHOKAN SK"
    paid = _capture(dict(ORDER, payment_status="paid"))[0][1]
    assert paid == "Paid: New DaSh order 00179#06049 — KHOKAN SK"
    # The detail sales acts on still has to be in the body.
    assert "KHOKAN SK" in body and "13,393" in body and "Morena" in body
    assert "PAYMENT PENDING" in body          # status kept where it doesn't shout


def test_offline_and_ai_orders_are_not_silently_dropped():
    # The whole point of keeping this sender: the store app never sees these.
    assert len(_capture(dict(ORDER))) >= 1
    # No customer email → sales mail must still go out.
    no_email = dict(ORDER, cust_email="")
    assert any(to == [email_service._ADMIN_EMAIL] for to, _, _ in _capture(no_email))


def test_a_hostile_name_cannot_forge_headers():
    evil = dict(ORDER, cust_name="Bob\r\nBcc: attacker@evil.com")
    _, subject, _ = _capture(evil)[0]
    assert "\r" not in subject and "\n" not in subject
    assert "Bcc:" not in subject.split("—")[0]


if __name__ == "__main__":
    test_sales_gets_the_dash_format()
    test_offline_and_ai_orders_are_not_silently_dropped()
    test_a_hostile_name_cannot_forge_headers()
    print("✅ order email: one DaSh-format mail per order, Subject header safe")
