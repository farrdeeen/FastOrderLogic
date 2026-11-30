"""ICICI settlement scan + apply.

    python3 backend/tests/test_icici_settlements.py

No DB, no network. A fake session answers ICICI's summary/details endpoints in
the shapes the live gateway returned on 2026-11-30 (039 = nothing that day,
DD-MM-YYYY dates in details) and records what is posted to Zoho.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import date  # noqa: E402

from services import icici_settlements as ic  # noqa: E402
from services import razorpay_settlements as rs  # noqa: E402

CREDS = {"base_url": "https://pg.test/pg/api", "merchant_id": "M", "aggregator_id": "A",
         "secure_key": "k"}


class _Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code, self.text = body, status, str(body)

    def json(self):
        return self._b


def _detail(txn, mtn, paid, settled):
    return {"merchantTxnNo": mtn, "txnStatus": "SUC", "txnID": txn, "txnAmount": paid,
            "settledAmount": settled, "utr_no": "UTR1", "settlementDate": "29-11-2026"}


class FakeIcici:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, data=None, timeout=None):
        body = json if json is not None else data
        self.calls.append((url.rsplit("/", 1)[-1], "json" if json is not None else "form", body))
        assert body["secureHash"] == ic.secure_hash(
            {k: v for k, v in body.items() if k != "secureHash"}, "k")
        if url.endswith("/command"):
            if body["settlementDate"] != "2026-11-29":
                return _Resp({"error_code": "039", "error_desc": "Internal error"})
            return _Resp({"error_code": "000", "Payouts": [{"settlementID": "S1", "utr_no": "UTR1"}]})
        # settlementDetails: 100 on page one, one more on page two
        if not body.get("lastTxnID"):
            page = [_detail(f"77{i:011d}", f"X{i}", "10.00", "10.00") for i in range(99)]
            page.append(_detail("7700000000999", "MTM1", "1000.00", "980.00"))   # fee kept
            return _Resp({"error_code": "000", "Payouts": page, "lasttxnID": "7700000000999"})
        return _Resp({"error_code": "000", "Payouts": [
            _detail("7700000001000", "MTM2", "500.00", "500.00"),               # no fee
            _detail("7700000001000", "MTM2", "500.00", "500.00"),               # duplicate
            {**_detail("7700000001001", "MTM3", "50.00", "50.00"), "txnStatus": "REJ"},
        ]})


def test_fetch_pages_and_skips_empty_days():
    s = FakeIcici()
    rows, warnings = ic.fetch_settled_rows(s, CREDS, date(2026, 11, 28), date(2026, 11, 30))
    assert warnings == [], warnings                       # 039 is "nothing", not a failure
    assert len(rows) == 103
    kinds = [(c[0], c[1]) for c in s.calls]
    assert kinds.count(("command", "json")) == 3
    assert kinds.count(("settlementDetails", "form")) == 2  # details must be a form post
    details = [c[2] for c in s.calls if c[0] == "settlementDetails"]
    assert details[1]["lastTxnID"] == "7700000000999"


def test_scan_matches_and_books_fee_as_bank_charges():
    o = lambda oid, inv: {"order_id": oid, "invoice_id": inv, "invoice_number": "I" + oid,
                          "order_total": 0.0}
    ic.load_txn_index = lambda db: {"MTM1": o("1", "i1")}
    ic.load_payment_index = lambda db: {"by_utr": {"7700000001000": o("2", "i2")}, "by_pay": {}}
    ic.prefetch_invoices = lambda *a, **k: None
    ic.posted_references_for = lambda h, ids: set()
    inv = {"i1": {"status": "sent", "balance": 1000.0}, "i2": {"status": "sent", "balance": 500.0}}
    rs.fetch_invoice = lambda s, h, i, c: (inv[i], True)

    out = ic.scan(None, FakeIcici(), CREDS, {}, from_date="2026-11-29", to_date="2026-11-29")
    by = {p["payment_id"]: p for p in out["proposals"]}

    fee = by["7700000000999"]
    assert fee["matched_by"] == "merchant_txn_no"
    assert (fee["credited"], fee["gross"], fee["bank_charges"]) == (980.0, 1000.0, 20.0)
    assert fee["settled_on"] == "2026-11-29"
    assert fee["confidence"] == "high"                    # 980 + 20 closes the 1000 invoice

    nofee = by["7700000001000"]
    assert nofee["matched_by"] == "txn_id" and nofee["bank_charges"] == 0
    assert out["summary"]["ready"] == 2
    assert out["summary"]["unmatched"] == 99              # the X* rows; REJ + duplicate dropped


class FakeZoho:
    def __init__(self):
        self.posted = []

    def get(self, url, headers=None, params=None, timeout=None):
        if url.endswith("/customerpayments"):
            return _Resp({"customerpayments": []})
        return _Resp({"code": 0, "invoice": {"customer_id": "c", "balance": 1000.0, "status": "sent"}})

    def post(self, url, headers=None, json=None, timeout=None):
        self.posted.append(json)
        return _Resp({"payment": {"payment_number": "P1"}})


def test_apply_posts_gross_with_bank_charges_to_icici_account():
    z = FakeZoho()
    res = rs.apply_payments(z, {}, [{"payment_id": "7700000000999", "invoice_id": "i1",
                                     "credited": 980.0, "bank_charges": 20.0,
                                     "settled_on": "2026-11-29", "settlement_utr": "UTR1"}],
                            account_id=ic.ICICI_ZOHO_ACCOUNT_ID, label="ICICI PG")
    assert res["posted"] == 1, res
    p = z.posted[0]
    assert p["account_id"] == "657895000018045002"
    assert p["amount"] == 1000.0 and p["bank_charges"] == 20.0
    assert p["reference_number"] == "7700000000999"
    assert p["description"] == "ICICI PG settlement UTR1"


def test_razorpay_apply_unchanged_without_bank_charges():
    z = FakeZoho()
    rs.apply_payments(z, {}, [{"payment_id": "pay_A", "invoice_id": "i1", "credited": 1000.0}])
    p = z.posted[0]
    assert p["account_id"] == rs.RAZORPAY_ZOHO_ACCOUNT_ID and "bank_charges" not in p
    assert p["description"].startswith("Razorpay settlement")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
