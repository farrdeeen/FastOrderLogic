"""The sidebar search must match what the sidebar SHOWS.

DB-free: a stub Session records the SQL instead of running it, so this checks
the predicate the endpoint builds (the live MySQL is not reachable from a dev
box). See memory: FOL DB unreachable locally.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class _Result:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _StubDB:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params or {}))
        return _Result()

    def commit(self):
        pass


def _list_query(search):
    from routes.chat import list_conversations

    db = _StubDB()
    list_conversations(user=None, search=search, status=None, limit=50, offset=0, db=db)
    sql, params = next(
        c for c in reversed(db.calls) if "FROM chat_sessions cs" in c[0]
    )
    return sql, params


def test_search_covers_name_number_and_messages():
    sql, params = _list_query("Ramesh")
    assert "c3.name LIKE :search" in sql, "saved customer name not searched"
    assert "o3.name LIKE :search" in sql, "offline customer name not searched"
    assert "cs.wa_contact_name LIKE :search" in sql
    assert "cm3.message LIKE :search" in sql, "message history not searched"
    assert params["search"] == "%Ramesh%"
    # Text-only term: no phone clause, no digits param.
    assert "digits" not in params


def test_phone_search_is_digits_only():
    sql, params = _list_query("+91 98765-43210")
    assert params["digits"] == "%919876543210%"
    assert "REGEXP_REPLACE(cs.phone_number" in sql


def test_like_wildcards_are_escaped():
    _, params = _list_query("50% off_now")
    assert params["search"] == r"%50\% off\_now%"


def test_blank_search_adds_no_predicate():
    sql, params = _list_query("   ")
    assert "search" not in params
    assert "match_message" not in sql


def test_customer_name_match_is_not_a_correlated_scan():
    # A per-row EXISTS against customer/offline_customer re-scans that whole
    # table once per chat_sessions row (O(sessions x customers)) and was the
    # main cause of slow search. It must stay a single joined lookup.
    sql, _ = _list_query("Ramesh")
    assert "EXISTS (SELECT 1 FROM customer" not in sql
    assert "EXISTS (SELECT 1 FROM offline_customer" not in sql
    assert "LEFT JOIN (" in sql and "name_match" in sql


if __name__ == "__main__":
    test_search_covers_name_number_and_messages()
    test_phone_search_is_digits_only()
    test_like_wildcards_are_escaped()
    test_blank_search_adds_no_predicate()
    test_customer_name_match_is_not_a_correlated_scan()
    print("all ok")
