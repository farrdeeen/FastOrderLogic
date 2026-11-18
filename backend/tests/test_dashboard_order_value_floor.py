"""Sales Overview counts only orders worth more than _MIN_ORDER_VALUE.

    python3 backend/tests/test_dashboard_order_value_floor.py

The floor has to hold across FIVE separate queries (KPI/timeseries CTE, channel
totals, channel KPI split, items ordered, channel series). Miss one and the page
contradicts itself — the Total Orders card says 40 while the graph under it draws
52. So the real check is not "does query X have the filter" but "does EVERY order
query have it", which is what a sixth query added later would break.

No DB: a fake session records the SQL and answers with empty result sets.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import routes.dashboard as dash  # noqa: E402

# `FROM orders` / `JOIN orders`, but not the abandoned-cart NOT EXISTS probe —
# that one asks "did this cart ever become an order", where a ₹50 order still
# means the cart converted and was never abandoned.
ORDER_QUERY = re.compile(r"\b(from|join)\s+orders\b", re.I)


class FakeSession:
    """Records every statement; returns empty results for all of them."""

    def __init__(self):
        self.sql = []

    def execute(self, statement, params=None):
        self.sql.append(str(statement))

        class _R:
            def mappings(self):
                return self

            def first(self):
                return {}

            def all(self):
                return []

            def scalar(self):
                return 0

            def fetchall(self):
                return []

        return _R()

    def close(self):
        pass


def _run(period="15d"):
    """Call the real endpoint with the DB and the two network calls stubbed."""
    captured = FakeSession()
    orig = (dash.SessionLocal, dash._usd_inr, dash._openrouter_balance)
    dash.SessionLocal = lambda: captured
    dash._usd_inr = lambda: 84.0
    dash._openrouter_balance = lambda: {"available": False}
    try:
        out = dash.sales_overview(period=period, user={"fol_is_super_admin": True})
    finally:
        dash.SessionLocal, dash._usd_inr, dash._openrouter_balance = orig
    # The endpoint swallows exceptions into {"error": ...}; without this a broken
    # fake would "pass" by never running a single query.
    assert "error" not in out, out.get("error")
    return captured.sql, out


def test_every_order_query_carries_the_floor():
    sql, _ = _run()
    floor = f"total_amount > {dash._MIN_ORDER_VALUE}"
    order_queries = [
        s for s in sql if ORDER_QUERY.search(s) and "NOT EXISTS" not in s
    ]
    assert len(order_queries) >= 5, f"expected 5 order queries, saw {len(order_queries)}"
    for s in order_queries:
        assert floor in s, f"order query missing the value floor:\n{s[:400]}"


def test_non_order_queries_are_left_alone():
    """Chats, carts and the customer base are not orders — filtering them by
    order value would quietly break the Leads and Drop-off cards."""
    sql, _ = _run()
    for s in sql:
        if "chat_sessions" in s or "chat_messages" in s or "FROM carts" in s:
            assert "total_amount" not in s, f"value floor leaked into:\n{s[:200]}"


def test_closed_period_keeps_both_date_bounds():
    """The floor is ANDed on, never in place of the upper bound — drop it and
    "Last Month" silently spills into today."""
    clause = dash._orders_period("last_month")
    assert "created_at >=" in clause and "created_at <" in clause
    assert f"total_amount > {dash._MIN_ORDER_VALUE}" in clause


def test_ui_is_told_what_was_filtered():
    """The page prints this; a count that drops rows without saying so is a bug
    report waiting to happen."""
    _, out = _run()
    assert out["min_order_value"] == dash._MIN_ORDER_VALUE


def test_conversion_no_longer_gates_on_the_invoice_number():
    """Invoicing happens AFTER shipping here, so an invoice number cannot be the
    test for "did this sale complete" — it marked paid, serialised, collected
    counter sales as unconverted. Nothing may gate conversion on it again."""
    sql, _ = _run()
    for s in sql:
        if "payment_status" in s and "CASE WHEN" in s:
            low = s.lower()
            # invoice_number may still appear (the replacement exclusion uses it),
            # but never as part of a paid/converted test via a series prefix.
            assert "'mtm'" not in low and "'pes'" not in low, (
                f"conversion still keyed on an invoice series:\n{s[:300]}"
            )


def test_converted_is_paid_shipped_and_not_rejected():
    """Three legs, and no fourth. The serial requirement was measured and cut:
    it moved the 12-month count by 9 orders while costing two pre-aggregated
    joins on every order query."""
    clause = dash._converted("o")
    assert "payment_status" in clause
    assert "awb_number IS NOT NULL" in clause and "to be assigned" not in clause
    assert "'REJ'" in clause
    assert "total_serials" not in clause and "device_transaction" not in clause


def test_no_query_carries_the_dropped_serial_joins():
    """Leaving a join behind is not a wrong number, it is dead weight on a 163k
    row table — and a half-removed one is a hard SQL error."""
    sql, _ = _run()
    for s in sql:
        assert "total_serials" not in s, f"stale serial aggregate:\n{s[:300]}"
        assert "qa.total_qty" not in s, f"stale quantity aggregate:\n{s[:300]}"


def test_the_floor_has_no_exemptions():
    """The total counts orders above the floor and nothing else. Rejected orders
    were briefly exempt so zeroed offline rejects stayed visible; that is gone,
    and a bare `> N` is the whole test."""
    clause = dash._orders_period("15d")
    assert f"total_amount > {dash._MIN_ORDER_VALUE}" in clause
    assert "REJ" not in clause.upper(), (
        f"the value floor grew an exemption again:\n{clause}"
    )


def test_no_order_query_exempts_anything_from_the_floor():
    sql, _ = _run()
    order_queries = [
        s for s in sql if ORDER_QUERY.search(s) and "NOT EXISTS" not in s
    ]
    for s in order_queries:
        # The floor must never be ORed with an escape hatch. `_converted()` and
        # the KPI breakdown legitimately mention REJ, so this checks the shape of
        # the floor clause itself rather than the whole statement.
        i = s.find(f"total_amount > {dash._MIN_ORDER_VALUE}")
        if i == -1:
            i = s.find(f"o.total_amount > {dash._MIN_ORDER_VALUE}")
        assert i != -1, f"order query missing the value floor:\n{s[:300]}"
        tail = s[i : i + 90].upper()
        assert " OR " not in tail, f"floor ORed with an exemption:\n{s[i:i+200]}"


if __name__ == "__main__":
    test_every_order_query_carries_the_floor()
    test_conversion_no_longer_gates_on_the_invoice_number()
    test_converted_is_paid_shipped_and_not_rejected()
    test_no_query_carries_the_dropped_serial_joins()
    test_the_floor_has_no_exemptions()
    test_no_order_query_exempts_anything_from_the_floor()
    test_non_order_queries_are_left_alone()
    test_closed_period_keeps_both_date_bounds()
    test_ui_is_told_what_was_filtered()
    print("ok — a bare >Rs100 floor, and paid+shipped conversion, hold across every query")
