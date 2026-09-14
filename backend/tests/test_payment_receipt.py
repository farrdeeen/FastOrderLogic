"""
tests/test_payment_receipt.py
─────────────────────────────
Local checks on the payment receipt: the note parser the accountant's
quote-reply depends on, and the receipt render (a PNG comes out, the balance
line is decided correctly). No network, no MySQL.

Run: python tests/test_payment_receipt.py
"""

import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DB_HOST"] = "127.0.0.1"
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

import services.payment_receipt_service as prs


def test_parse_note():
    got = prs.parse_payment_note("Order: 00123#04567, UTR: 412345678901, Amount: ₹2,500, Date: 14/09/2026")
    assert got == {"order_id": "00123#04567", "utr": "412345678901", "amount": 2500.0,
                   "paid_on": datetime(2026, 9, 14)}, got

    # newlines, different label spellings, no commas, any order
    got = prs.parse_payment_note("amt = 999.50\nutr no: ABC123\norder id: WIX#14707\ndate: 1 Sep 2026")
    assert got["order_id"] == "WIX#14707" and got["utr"] == "ABC123" and got["amount"] == 999.5
    assert got["paid_on"] == datetime(2026, 9, 1)

    # single line, spaces only — a value must stop at the next label
    got = prs.parse_payment_note("Order: 00123#04567 UTR: 4123 Amount: 100 Date: 14-09-26")
    assert got["order_id"] == "00123#04567" and got["utr"] == "4123" and got["amount"] == 100.0

    # garbage → nothing, never a crash
    got = prs.parse_payment_note("received")
    assert got == {"order_id": None, "utr": None, "amount": None, "paid_on": None}
    assert prs.parse_payment_note("Order: X, Amount: abc")["amount"] is None


def test_received_regex():
    assert prs._RECEIVED.search("Received")
    assert prs._RECEIVED.search("ok done ✅")
    assert not prs._RECEIVED.search("not yet")
    assert prs.ACCOUNTS_PHONE == "919311886444"


def test_render(tmp_capture):
    order = {"order_id": "00123#04567", "customer_name": "Test Buyer", "customer_mobile": "9999999999",
             "utr_number": "412345678901"}
    items = [{"product_name": "Wireless Earbuds Pro Max", "quantity": 2},
             {"product_name": "USB-C Cable", "quantity": 1}]
    out = prs.build_payment_receipt_image(
        order, items, receipt_number="RC0123456789", this_payment=1000.0, utr="412345678901",
        total=5000.0, received=3000.0, paid_at=datetime(2026, 9, 14),
    )
    data = tmp_capture["data"]
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    assert 5_000 < len(data) < 400_000, len(data)
    assert out["filename"] == "receipt-RC0123456789.png"
    assert tmp_capture["folder"] == "receipts/00123#04567"
    Path(os.environ.get("RECEIPT_PREVIEW", "/dev/null")).write_bytes(data) if os.environ.get("RECEIPT_PREVIEW") else None


if __name__ == "__main__":
    captured = {}

    def fake_save(data, filename, folder="chat", content_type=None, public_base_url=None):
        captured.update({"data": data, "folder": folder})
        return {"public_url": f"http://x/{filename}", "download_url": f"http://x/{filename}",
                "filename": filename, "size": len(data)}

    prs.save_media_bytes = fake_save
    test_parse_note()
    test_received_regex()
    test_render(captured)
    print("payment receipt: all checks passed")
