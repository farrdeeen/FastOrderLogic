"""A Zoho invoice number must reach the orders table without a reload.

Writing invoice_number is an order change, but this endpoint used to write it
and say nothing: no event in the change log, and the number buried inside the
raw Zoho response where the caller never looked. The row went on showing an
empty Invoice column until someone refreshed the page.

DB-free: Zoho and the database are both stubbed.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import routes.zoho as zoho  # noqa: E402


class _StubDB:
    def execute(self, *a, **k):
        return None

    def commit(self):
        pass


class _StubResponse:
    def json(self):
        return {"code": 0, "invoice": {"invoice_number": "INV-000123",
                                       "invoice_id": "99887766"}}


def _patch(monkeypatch, announced):
    monkeypatch.setattr(zoho, "_load_order",
                        lambda oid, db: type("O", (), {"invoice_id": None,
                                                       "invoice_number": None})())
    monkeypatch.setattr(zoho, "_build_document_payload", lambda *a, **k: {})
    monkeypatch.setattr(zoho, "zoho_headers", lambda: {})
    monkeypatch.setattr(zoho.requests, "post", lambda *a, **k: _StubResponse())
    monkeypatch.setattr(zoho, "find_estimate_for_order", lambda oid: None)
    monkeypatch.setattr(zoho, "notify_order_change",
                        lambda oid, action="changed": announced.append((oid, action)))


def test_invoice_creation_is_announced(monkeypatch):
    announced = []
    _patch(monkeypatch, announced)
    zoho.create_invoice("12345#00001", db=_StubDB())
    assert announced == [("12345#00001", "updated")], "no event → no live refresh"


def test_pressing_invoice_again_still_announces(monkeypatch):
    # Two staffers pressing Invoice on the same order is routine. The re-press
    # returns the existing number to THAT browser; every other browser learns it
    # only from the event, so the early return has to announce as well.
    announced = []
    _patch(monkeypatch, announced)
    monkeypatch.setattr(zoho, "_load_order",
                        lambda oid, db: type("O", (), {"invoice_id": "99887766",
                                                      "invoice_number": "INV-000123"})())
    res = zoho.create_invoice("12345#00001", db=_StubDB())
    assert res["invoice_number"] == "INV-000123"
    assert announced == [("12345#00001", "updated")], "re-press said nothing"


def test_invoice_number_comes_back_at_the_top_level(monkeypatch):
    # The caller patches its own row from this, so it must not stay nested
    # inside res["invoice"].
    announced = []
    _patch(monkeypatch, announced)
    res = zoho.create_invoice("12345#00001", db=_StubDB())
    assert res["invoice_number"] == "INV-000123"
