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
    def __init__(self):
        self.put_body = None

    def get(self, url, headers=None, params=None):
        return FakeResponse({"code": 0, "invoice": INVOICE})

    def put(self, url, headers=None, json=None):
        self.put_body = json
        # Zoho reports success whether or not a name was sent — that is exactly
        # why the old bug was silent.
        return FakeResponse({"code": 0, "invoice": INVOICE})


def _sent_line_for(payload_line):
    from routes import zoho

    fake = FakeRequests()
    real_requests, real_headers = zoho.requests, zoho.zoho_headers
    zoho.requests = fake
    zoho.zoho_headers = lambda: {}
    try:
        zoho.update_invoice_lines(
            "657895000015394002",
            zoho.InvoiceLinesRequest(line_items=[zoho.InvoiceLineInput(**payload_line)]),
        )
    finally:
        zoho.requests, zoho.zoho_headers = real_requests, real_headers
    return fake.put_body["line_items"][0]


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


if __name__ == "__main__":
    test_swapping_the_item_sends_its_name_too()
    test_gross_amount_is_converted_back_to_the_net_rate()
    test_a_line_without_a_name_still_goes_out()
    print("✅ invoice line edit: a swapped item carries its name to Zoho")
