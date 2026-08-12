"""Order key allocation must survive a batch, not just a human typing.

    python3 backend/tests/test_order_keys.py

Reproduces the production failure of 12 Aug 2026: a 54-row dispatch sheet
created three orders and then raised

    (1062, "Duplicate entry '1786526605' for key 'orders.order_index'")

51 times. order_index was int(now.timestamp()), so every order created inside
the same second asked for the same value on a UNIQUE column.

No DB — a fake session answers the two aggregate queries from an in-memory list
of rows, which is exactly what the real ones read.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.order_keys import next_order_keys  # noqa: E402


class FakeOrdersTable:
    """Answers MAX(order_index) and the max-suffix query over `self.rows`."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def execute(self, statement, params=None):
        sql = str(statement)
        table = self

        class _R:
            def scalar(self):
                if "MAX(order_index)" in sql:
                    return max((r["order_index"] for r in table.rows), default=None)
                if "SUBSTRING_INDEX" in sql:
                    suffixes = [int(r["order_id"].split("#")[1]) for r in table.rows]
                    return max(suffixes, default=None)
                raise AssertionError(f"unexpected query: {sql[:60]}")

        return _R()

    def insert(self, order_id, order_index):
        """Mimics the UNIQUE constraints that actually bit."""
        if any(r["order_index"] == order_index for r in self.rows):
            raise AssertionError(f"duplicate order_index {order_index}")
        if any(r["order_id"] == order_id for r in self.rows):
            raise AssertionError(f"duplicate order_id {order_id}")
        self.rows.append({"order_id": order_id, "order_index": order_index})


def test_batch_of_54_in_one_second():
    """The real shape of the bug: 54 orders created far faster than 1/second."""
    db = FakeOrdersTable([{"order_id": "05494#05974", "order_index": 1786526604}])
    for i in range(54):
        order_id, order_index = next_order_keys(db, f"{5495 + i:05d}")
        db.insert(order_id, order_index)  # raises on any duplicate

    created = db.rows[1:]
    assert len({r["order_index"] for r in created}) == 54
    assert len({r["order_id"] for r in created}) == 54
    # Strictly increasing, so the column still orders orders.
    indexes = [r["order_index"] for r in db.rows]
    assert indexes == sorted(indexes), indexes
    assert all(b > a for a, b in zip(indexes, indexes[1:]))


def test_stays_on_the_timestamp_scale():
    """max(MAX+1, now) — new rows must not sort below the existing ones, and
    must not leap to some other magnitude that risks the 2^31 ceiling."""
    from datetime import datetime

    now = int(datetime.now().timestamp())

    # Behind the clock: the clock wins, so the scale is preserved.
    behind = FakeOrdersTable([{"order_id": "00001#00001", "order_index": 1000}])
    _, index = next_order_keys(behind, "00002")
    assert index == now, (index, now)

    # Ahead of the clock (a burst already ran this second): MAX+1 wins.
    ahead = FakeOrdersTable([{"order_id": "00001#00001", "order_index": now + 50}])
    _, index = next_order_keys(ahead, "00002")
    assert index == now + 51

    assert index < 2**31 - 1


def test_empty_table():
    db = FakeOrdersTable([])
    order_id, order_index = next_order_keys(db, "05495")
    assert order_id == "05495#00001", order_id
    assert order_index > 0


if __name__ == "__main__":
    test_batch_of_54_in_one_second()
    test_stays_on_the_timestamp_scale()
    test_empty_table()
    print("order key checks OK")
