from datetime import datetime, timedelta

from services.customer_rag import _is_fresh_paid_order

NOW = datetime(2026, 11, 4, 16, 24)


def test_fresh_unshipped_order_is_fresh():
    assert _is_fresh_paid_order({"created_at": NOW - timedelta(hours=5), "delivery_status": "processing"}, NOW)


def test_shipped_or_old_order_is_not():
    # The live case: 00224#06620, paid 3 Sep, SHIPPED — blocked a 4 Nov re-order.
    assert not _is_fresh_paid_order({"created_at": datetime(2026, 9, 3), "delivery_status": "SHIPPED"}, NOW)
    assert not _is_fresh_paid_order({"created_at": NOW - timedelta(hours=1), "delivery_status": "SHIPPED"}, NOW)
    assert not _is_fresh_paid_order({"created_at": NOW - timedelta(days=10), "delivery_status": "pending"}, NOW)
    assert not _is_fresh_paid_order({"created_at": None, "delivery_status": "pending"}, NOW)
