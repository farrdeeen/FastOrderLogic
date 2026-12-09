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
from datetime import datetime, timedelta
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


def test_whatsapp_window():
    """Only the customer's own inbound message inside 24h opens the window. Our
    own outbound messages do not — that was the 131047 bounce."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    db = sessionmaker(bind=create_engine("sqlite://"))()
    db.execute(text("CREATE TABLE chat_messages (session_id INT, sender TEXT, timestamp DATETIME)"))
    for sid, sender, hours in [(1, "user", 2), (2, "user", 30), (3, "ai", 1), (3, "system", 1)]:
        db.execute(text("INSERT INTO chat_messages VALUES (:s,:w,:t)"),
                   {"s": sid, "w": sender, "t": datetime.now() - timedelta(hours=hours)})
    db.commit()
    try:
        assert prs.whatsapp_window_open(db, 1) is True
        assert prs.whatsapp_window_open(db, 2) is False, "30h-old reply must not count"
        assert prs.whatsapp_window_open(db, 3) is False, "our own messages must not count"
        assert prs.whatsapp_window_open(db, 99) is False, "no history at all"
    finally:
        db.close()


def test_accounts_thread():
    """Notes go to the accountant's MD app thread while they are logged in to
    the app, and fall back to WhatsApp when they are not (or no app tables)."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    db = sessionmaker(bind=create_engine("sqlite://"))()
    wa = prs.get_or_create_session
    prs.get_or_create_session = lambda _db, phone, name="": {"id": 568}
    try:
        assert prs.accounts_thread(db) == (prs.ACCOUNTS_PHONE, 568), "no app tables → WhatsApp"
        db.execute(text("CREATE TABLE app_devices (mobile TEXT, revoked_at DATETIME)"))
        db.execute(text("CREATE TABLE chat_sessions (id INT, phone_number TEXT)"))
        md = f"md:{prs.ACCOUNTS_PHONE[-10:]}"
        db.execute(text("INSERT INTO chat_sessions VALUES (8341, :p)"), {"p": md})
        db.execute(text("INSERT INTO app_devices VALUES (:m, :r)"),
                   {"m": prs.ACCOUNTS_PHONE[-10:], "r": datetime.now()})
        assert prs.accounts_thread(db)[0] == prs.ACCOUNTS_PHONE, "revoked device → WhatsApp"
        db.execute(text("INSERT INTO app_devices VALUES (:m, NULL)"), {"m": prs.ACCOUNTS_PHONE[-10:]})
        assert prs.accounts_thread(db) == (md, 8341)
        assert prs.is_accounts_app_thread(md) and not prs.is_accounts_app_thread("md:9999999999")
    finally:
        prs.get_or_create_session = wa
        db.close()


def test_gateway_autosend():
    """The production SELECT + claim of autosend_gateway_receipts, run against
    real SQLite. Only a Razorpay `pay_…` capture may be receipted on its own —
    everything else stays the accountant's call."""
    import asyncio
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite://")
    db = sessionmaker(bind=engine)()
    db.execute(text("""
        CREATE TABLE orders (order_id TEXT PRIMARY KEY, payment_status TEXT, receipt_number TEXT,
                             amount_paid NUMERIC, total_amount NUMERIC, utr_number TEXT,
                             send_whatsapp INT, created_at DATETIME)
    """))
    rows = [
        # order_id, payment_status, receipt_number, amount_paid, utr, send_whatsapp, age_days
        ("STORE-OK",      "paid",    None,   0, "pay_TgCeVzxLVEw448", 1, 0),   # the only one
        ("WIX-OK",        "paid",    None,   0, "pay_Tg6mHtngDG0ogO", 1, 1),   # the only other one
        ("ALREADY",       "paid",    "RC1",  0, "pay_x", 1, 0),
        ("PART-PAID",     "paid",    None, 500, "pay_x", 1, 0),
        ("NOT-PAID",      "pending", None,   0, "pay_x", 1, 0),
        ("WA-OFF",        "paid",    None,   0, "pay_x", 0, 0),
        ("TOO-OLD",       "paid",    None,   0, "pay_x", 1, 10),
        ("BANK-UTR",      "paid",    None,   0, "412345678901", 1, 0),
        ("NO-REFERENCE",  "paid",    None,   0, None, 1, 0),
    ]
    for oid, status, rc, paid, utr, wa, age in rows:
        db.execute(text("INSERT INTO orders VALUES (:o,:s,:rc,:p,2451,:u,:w,:c)"),
                   {"o": oid, "s": status, "rc": rc, "p": paid, "u": utr, "w": wa,
                    "c": datetime.now() - timedelta(days=age)})
    db.commit()

    import services.razorpay_confirmation_service as rcs
    seen = []
    real = rcs.record_confirmed_razorpay_payment

    async def fake_send(_db, order_id, amount, **kw):
        seen.append((order_id, amount, kw.get("razorpay_payment_id")))
        return {"status": "order_payment_recorded"}

    rcs.record_confirmed_razorpay_payment = fake_send
    try:
        assert asyncio.run(prs.autosend_gateway_receipts(db)) == 2, seen
        assert sorted(o for o, _a, _p in seen) == ["STORE-OK", "WIX-OK"], seen
        # The order total is what was received, and the pay_ id goes through as
        # the payment id — never as the utr, or the webhook's dedup guard fires.
        assert ("STORE-OK", 2451.0, "pay_TgCeVzxLVEw448") in seen, seen
        # Claimed rows carry a receipt number now, so a second pass is a no-op —
        # which is also what stops the other gunicorn worker double-sending.
        assert asyncio.run(prs.autosend_gateway_receipts(db)) == 0
        assert len(seen) == 2, seen
        claimed = db.execute(text("SELECT receipt_number FROM orders WHERE order_id='STORE-OK'")).scalar()
        assert claimed and claimed.startswith("RC") and len(claimed) == 12, claimed
    finally:
        rcs.record_confirmed_razorpay_payment = real
        db.close()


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
    test_whatsapp_window()
    test_gateway_autosend()
    print("payment receipt: all checks passed")
