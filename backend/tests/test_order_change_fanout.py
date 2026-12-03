"""The orders table must stay live across gunicorn workers.

Production runs `--workers 2`, so the browser's websocket and the request that
changes an order land on different workers about half the time. The fanout goes
through a shared MySQL event log; these cover the two invariants that would fail
silently — a wrong cursor drops changes, and a broken announcement must never
take the mutation down with it.

DB-free: the log is never touched here.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import routes.orders as orders  # noqa: E402


class _StubWS:
    def __init__(self):
        self.sent = []

    async def accept(self):
        pass

    async def send_json(self, payload):
        self.sent.append(payload)


# The log read is stubbed: these tests are about the cursor, not the SQL.
_REPLAY = {}
orders._events_since = lambda since: (_REPLAY.get(since, []), 42)


def _connect(hub, ws, since=None):
    asyncio.run(hub.connect(ws, since))


def test_first_client_reanchors_the_cursor():
    # While nobody was connected the watcher skipped its probes, so the cursor
    # is stale by exactly the backlog the fresh client already has on screen.
    hub = orders.OrderChangeHub()
    hub.last_seen = 100
    _connect(hub, _StubWS())
    assert hub.last_seen is None, "idle → watched must re-anchor"


def test_second_client_leaves_the_cursor_alone():
    # Re-anchoring here would jump the cursor past events the FIRST client has
    # not been sent yet — those orders would never refresh on its screen.
    hub = orders.OrderChangeHub()
    _connect(hub, _StubWS())
    hub.last_seen = 100
    _connect(hub, _StubWS())
    assert hub.last_seen == 100


def test_reanchors_again_only_after_the_last_client_leaves():
    hub = orders.OrderChangeHub()
    first, second = _StubWS(), _StubWS()
    _connect(hub, first)
    _connect(hub, second)
    hub.last_seen = 100

    hub.disconnect(first)
    _connect(hub, _StubWS())
    assert hub.last_seen == 100, "one client still watching — cursor must hold"

    for ws in list(hub.clients):
        hub.disconnect(ws)
    _connect(hub, _StubWS())
    assert hub.last_seen is None


def test_connect_greets_the_client():
    hub = orders.OrderChangeHub()
    ws = _StubWS()
    _connect(hub, ws)
    assert ws.sent == [{"type": "orders_connected", "last_id": 42}]


def test_reconnect_replays_what_moved_while_the_socket_was_down():
    # The re-anchor above skips the gap for the watcher; without this replay a
    # tab whose socket dropped never hears about orders changed meanwhile.
    missed = [{"type": "orders_changed", "id": 8, "order_id": "1#2"}]
    _REPLAY[7] = missed
    ws = _StubWS()
    _connect(orders.OrderChangeHub(), ws, since=7)
    assert ws.sent[:-1] == missed and ws.sent[-1]["type"] == "orders_connected"


def test_notify_never_raises_when_the_log_is_unreachable():
    # An order that cannot be announced is still an order that was changed, so
    # every mutation route calls this expecting it to be inert on failure.
    def boom():
        raise RuntimeError("database is down")

    original = orders.SessionLocal
    orders.SessionLocal = boom
    try:
        orders.notify_order_change("12345#00001", "updated")
    finally:
        orders.SessionLocal = original


if __name__ == "__main__":
    test_first_client_reanchors_the_cursor()
    test_second_client_leaves_the_cursor_alone()
    test_reanchors_again_only_after_the_last_client_leaves()
    test_connect_greets_the_client()
    test_notify_never_raises_when_the_log_is_unreachable()
    print("all ok")
