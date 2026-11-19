"""The bot may cancel only unpaid, unshipped, uninvoiced, live orders."""
from services.chat_service import _not_cancellable_reason


class _Db:
    def __init__(self, row):
        self.row = row

    def execute(self, *_a, **_k):
        return self

    def mappings(self):
        return self

    def first(self):
        return self.row


def _row(**kw):
    base = {"order_status": "PEND", "payment_status": "pending", "awb_number": None, "invoice_number": None}
    base.update(kw)
    return base


def test_cancellable_rule():
    assert _not_cancellable_reason(_Db(_row()), "X") == ""
    assert _not_cancellable_reason(_Db(_row(awb_number="To be assigned", invoice_number="NA")), "X") == ""
    assert _not_cancellable_reason(_Db(_row(payment_status="paid")), "X") == "paid"
    assert _not_cancellable_reason(_Db(_row(awb_number="1234567890")), "X") == "shipped"
    assert _not_cancellable_reason(_Db(_row(invoice_number="mTm/2026-27/1")), "X") == "invoiced"
    assert _not_cancellable_reason(_Db(_row(order_status="REJECTED")), "X") == "already cancelled"
    assert _not_cancellable_reason(_Db(None), "X") == "not found"
