"""
tests/test_sql_console.py — the SQL Query tab's statement filter.

The filter is the only thing between a dashboard text box and the live DB, so
every case here is one that must be refused (or must still run).
Run: venv/bin/python -m pytest tests/test_sql_console.py
"""
import pytest

from routes.sql_console import check_sql

REFUSED = [
    "",
    "DELETE FROM orders WHERE id = 1",
    "DROP TABLE orders",
    "INSERT INTO orders (id) VALUES (1)",
    "SELECT 1; DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "UPDATE orders SET status = 'x'",                      # no WHERE
    "UPDATE orders SET note = 'WHERE' ",                   # WHERE only inside a string
    "SELECT 1 /*! ; DROP TABLE orders */",                 # MySQL-executed comment
    "SELECT * FROM orders INTO OUTFILE '/tmp/x'",
    "SELECT * FROM orders FOR UPDATE",
    "SELECT 'unterminated",
    "-- just a comment",
]


@pytest.mark.parametrize("sql", REFUSED)
def test_refused(sql):
    with pytest.raises(ValueError):
        check_sql(sql)


def test_select_gets_cap_and_timeout():
    kind, sql = check_sql("select * from orders;")
    assert kind == "select"
    assert sql.startswith("SELECT /*+ MAX_EXECUTION_TIME(")
    assert sql.endswith("LIMIT 501")


def test_select_keeps_own_limit_and_strings():
    kind, sql = check_sql("SELECT ';' AS s, 'it''s' -- trailing note\nFROM dual LIMIT 5")
    assert kind == "select"
    assert "';'" in sql and "'it''s'" in sql and "trailing note" not in sql
    assert sql.endswith("LIMIT 5")


def test_update_with_where_passes():
    assert check_sql("UPDATE orders SET status='paid' WHERE id = 7;")[0] == "update"
