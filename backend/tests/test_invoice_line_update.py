"""Changing an invoice line's item has to change what the invoice PRINTS.

    python3 backend/tests/test_invoice_line_update.py

Reproduces the production failure of 20 Aug 2026: editing a draft invoice's
product from Payment Recon appeared to work — HTTP 200, no error on screen —
but Zoho kept showing the old product.

Verified against live Zoho that day: PUT /invoices/{id} with a line carrying
line_item_id and a CHANGED item_id, but no `name`, returns

    {"code": 0, "message": "Invoice information has been updated."}

and swaps item_id while KEEPING the previous line name. Zoho only replaces the
printed name when the request carries one, so the payload must include it.

No network, no DB — a fake `requests` records the body that would have gone out.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OLD_ITEM = "657895000002321001"   # Pax D180 Classic Pinpad Device
NEW_ITEM = "657895000007738829"   # Access AST300 L1 Fingerprint Scanner

INVOICE = {
    "invoice_id": "657895000015394002",
    "invoice_number": "mTm/2026-27/1256",
    "status": "draft",
    "total": 2601.0,
    "balance": 2601.0,
    "sub_total": 2204.24,
    "line_items": [{
        "line_item_id": "657895000015394003",
        "item_id": OLD_ITEM,
        "name": "Pax D180 Classic Pinpad Device",
        "description": "Pax D180 C mPOS mini ATM Blank | Serial Numbers: 6Q494693",
        "quantity": 1.0,
        "rate": 2204.24,
        "tax_percentage": 18,
    }],
}


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeRequests:
    """
    Zoho, with a switch for the behaviour that caused the outage.

    obedient=True  — the PUT is reflected back, as a working Zoho would.
    obedient=False — it answers code 0 but keeps the old line, which is what
                     live Zoho really did when no `name` was sent.
    """

    def __init__(self, obedient=True):
        self.obedient = obedient
        self.puts = []

    def get(self, url, headers=None, params=None):
        return FakeResponse({"code": 0, "invoice": INVOICE})

    def put(self, url, headers=None, json=None):
        self.puts.append(json)
        if not self.obedient:
            return FakeResponse({"code": 0, "invoice": INVOICE})
        applied = [dict(INVOICE["line_items"][0], **li) for li in json["line_items"]]
        return FakeResponse({"code": 0, "invoice": dict(INVOICE, line_items=applied)})


def _run(payload_lines, obedient=True):
    """Call the endpoint; returns the fake so the caller can inspect the PUTs."""
    from routes import zoho

    fake = FakeRequests(obedient=obedient)
    real_requests, real_headers = zoho.requests, zoho.zoho_headers
    zoho.requests = fake
    zoho.zoho_headers = lambda: {}
    try:
        zoho.update_invoice_lines(
            "657895000015394002",
            zoho.InvoiceLinesRequest(
                line_items=[zoho.InvoiceLineInput(**p) for p in payload_lines]
            ),
        )
    finally:
        zoho.requests, zoho.zoho_headers = real_requests, real_headers
    return fake


def _sent_line_for(payload_line):
    return _run([payload_line]).puts[0]["line_items"][0]


def test_swapping_the_item_sends_its_name_too():
    line = _sent_line_for({
        "line_item_id": "657895000015394003",
        "item_id": NEW_ITEM,
        "name": "Access AST300 L1 Fingerprint Scanner",
        "quantity": 1,
        "amount": 2601.0,
        "description": "",
    })
    assert line["item_id"] == NEW_ITEM
    # Without this the invoice keeps printing "Pax D180 Classic Pinpad Device".
    assert line["name"] == "Access AST300 L1 Fingerprint Scanner"
    assert line["line_item_id"] == "657895000015394003"


def test_gross_amount_is_converted_back_to_the_net_rate():
    """Staff type the gross; Zoho stores rate net of the line's own tax."""
    line = _sent_line_for({
        "line_item_id": "657895000015394003",
        "item_id": OLD_ITEM,
        "name": "Pax D180 Classic Pinpad Device",
        "quantity": 1,
        "amount": 2601.0,
    })
    assert line["rate"] == 2204.24        # 2601.00 / 1.18


def test_a_line_without_a_name_still_goes_out():
    """An older frontend that sends no name must not 500 the whole save."""
    line = _sent_line_for({
        "line_item_id": "657895000015394003",
        "item_id": OLD_ITEM,
        "quantity": 1,
        "amount": 2601.0,
    })
    assert "name" not in line


def test_a_change_zoho_silently_ignores_is_rolled_back_not_reported_as_saved():
    """The half-change guard: no silent success, and the invoice goes back."""
    from fastapi import HTTPException

    try:
        fake = _run([{
            "line_item_id": "657895000015394003",
            "item_id": NEW_ITEM,
            "name": "Access AST300 L1 Fingerprint Scanner",
            "quantity": 1,
            "amount": 2601.0,
        }], obedient=False)
    except HTTPException as exc:
        assert exc.status_code == 409
        assert exc.detail["rolled_back"] is True
        assert any("item_id" in d for d in exc.detail["differences"])
    else:                                   # pragma: no cover - guard regressed
        raise AssertionError("a silently-ignored edit was reported as saved")


def test_the_rollback_restores_the_original_line():
    from fastapi import HTTPException
    from routes import zoho

    fake = FakeRequests(obedient=False)
    real_requests, real_headers = zoho.requests, zoho.zoho_headers
    zoho.requests, zoho.zoho_headers = fake, lambda: {}
    try:
        zoho.update_invoice_lines(
            "657895000015394002",
            zoho.InvoiceLinesRequest(line_items=[zoho.InvoiceLineInput(
                line_item_id="657895000015394003", item_id=NEW_ITEM,
                name="Access AST300 L1 Fingerprint Scanner",
                quantity=1, amount=2601.0,
            )]),
        )
    except HTTPException:
        pass
    finally:
        zoho.requests, zoho.zoho_headers = real_requests, real_headers

    # Second PUT is the rollback, and it carries the ORIGINAL item and name.
    assert len(fake.puts) == 2, "expected an edit PUT then a rollback PUT"
    restored = fake.puts[1]["line_items"][0]
    assert restored["item_id"] == OLD_ITEM
    assert restored["name"] == "Pax D180 Classic Pinpad Device"
    assert restored["rate"] == 2204.24
    assert restored["description"].endswith("6Q494693")


if __name__ == "__main__":
    test_swapping_the_item_sends_its_name_too()
    test_gross_amount_is_converted_back_to_the_net_rate()
    test_a_line_without_a_name_still_goes_out()
    test_a_change_zoho_silently_ignores_is_rolled_back_not_reported_as_saved()
    test_the_rollback_restores_the_original_line()
    print("✅ invoice line edit: name is sent, and a change Zoho drops is rolled back")
