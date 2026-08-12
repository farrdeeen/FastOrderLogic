"""Allocation of the two unique keys on an order row.

Lives here rather than in routes/orders.py so it can be tested without a
database: that module autoloads table metadata at import time, so importing it
needs a live connection.

`orders.order_index` is UNIQUE and used to be `int(now.timestamp())` — the same
integer for every order created within one second. A human keying orders one at
a time never hits that; anything creating orders in a loop hits it on the second
row and every row after, which is how a 54-row dispatch sheet produced three
orders and 51 duplicate-key errors.
"""

from datetime import datetime

from sqlalchemy import text

# How many times a caller should re-derive keys when another insert wins the race.
ORDER_KEY_RETRIES = 6

_MAX_SUFFIX_SQL = """
    SELECT CAST(SUBSTRING_INDEX(order_id, '#', -1) AS UNSIGNED) AS suffix
    FROM orders WHERE order_id REGEXP '^[0-9]{5}#[0-9]{5}$'
    ORDER BY suffix DESC LIMIT 1
"""


def next_order_keys(db, prefix: str) -> tuple:
    """(order_id, order_index) for a new order.

    order_index comes from the current maximum, so it is strictly increasing
    however fast orders are created. `max(MAX + 1, now)` keeps it on the
    timestamp scale the existing rows use, so old and new rows still sort
    together and the column stays far short of the 2^31 signed-int ceiling.

    Both keys are read-then-write, so two workers can still pick the same value —
    callers retry on IntegrityError, which is a far narrower window than the
    "collides every time" this replaced.
    """
    last_suffix = db.execute(text(_MAX_SUFFIX_SQL)).scalar()
    next_suffix = (last_suffix + 1) if last_suffix else 1

    max_index = db.execute(text("SELECT MAX(order_index) FROM orders")).scalar()
    next_index = max(int(max_index or 0) + 1, int(datetime.now().timestamp()))

    return f"{prefix}#{next_suffix:05d}", next_index
