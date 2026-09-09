"""The cross-batch report, and who is allowed to write a dispatch remark.

    python3 backend/tests/test_bulk_report.py

Two things here can break quietly. A report row that is one cell short of its
header list does not fail — it silently shifts every column after the gap, and
the sheet is only wrong once somebody reads it. And the remark endpoint takes an
order_id from the browser, so a batch that does not contain that order must not
be able to write to it.

No DB and no network: a stub session hands back the mappings the real SQL would,
so the row assembly and the batch check run exactly as they do in production.
"""

import sys
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

import routes.bulk_orders as bo  # noqa: E402
from services.xlsx_reader import read_rows  # noqa: E402

bo._SCHEMA_READY = True  # the ALTERs are the live server's job, not this test's


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def fetchall(self):
        return self._rows


class StubSession:
    """Answers every execute() with the rows queued for it, and records writes."""

    def __init__(self, *results):
        self._queue = list(results)
        self.writes = []

    def execute(self, statement, params=None):
        sql = str(statement)
        if sql.strip().upper().startswith("UPDATE"):
            self.writes.append((sql, params))
            return _Result([])
        return _Result(self._queue.pop(0) if self._queue else [])

    def commit(self):
        pass


ROW = {
    "order_id": "05797#06828",
    "bulk_po": "PO094",
    "bulk_party": "Vakrangee CSP",
    "remarks": "PO PO094 | 26.08.2026 | KO: BOB",
    "bulk_remark": "reattempt asked by party",
    "total_amount": 40000,
    "awb_number": "12975410139683",
    "courier_partner": "delhivery",
    "invoice_number": "mTm/2026-27/1609",
    "payment_status": "cod",
    "delivery_status": "SHIPPED",
    "customer_name": "Pravash Manna",
    "customer_mobile": "9876543210",
    "city": "South 24 Parganas",
    "pincode": "700001",
    "state_name": "West Bengal",
    "items": "Morpho MSO 1300 E3 * 2",
}


def _report(rows):
    response = bo.batch_report(party=None, db=StubSession(rows))
    return read_rows(BytesIO(response.body))


def test_every_report_row_is_as_wide_as_the_header_row():
    assert len(bo._REPORT_HEADERS) == len(bo._REPORT_WIDTHS), "one width per column"
    sheet = _report([ROW, {**ROW, "order_id": "05797#06829", "awb_number": None}])
    assert sheet[0] == bo._REPORT_HEADERS
    for row in sheet[1:]:
        assert len(row) == len(bo._REPORT_HEADERS), row


def test_the_report_carries_the_po_the_remark_and_a_real_awb_only():
    header, shipped, unshipped = _report([ROW, {**ROW, "awb_number": "To be assigned"}])
    at = header.index

    assert shipped[at("PO Number")] == "PO094"
    assert shipped[at("PO Date")] == "26.08.2026"          # pulled back out of remarks
    assert shipped[at("Remark")] == "reattempt asked by party"
    assert shipped[at("AWB")] == "12975410139683"
    assert shipped[at("Items")] == "Morpho MSO 1300 E3 * 2"

    # The placeholder an unpushed order carries is not an AWB and must not print
    # as one — the sheet is what the party is sent to track against.
    # An empty cell reads back as None through the writer/reader pair, so this
    # asserts "nothing there" rather than a particular flavour of blank.
    assert not unshipped[at("AWB")]
    assert not unshipped[at("Courier")]


def test_a_dateless_remarks_line_does_not_report_its_bank_code_as_a_date():
    """remarks_for() writes "PO 094 | KO: BOB" when the sheet had no PO date —
    two segments, not three. The parser has to see that for what it is."""
    assert bo._split_remarks("PO PO094 | KO: BOB") == {"po": "PO094", "date": "", "ko": "BOB"}
    assert bo._split_remarks("PO 079 | 24.08.2026 | KO: BOB") == {
        "po": "079", "date": "24.08.2026", "ko": "BOB",
    }
    assert bo._split_remarks("PO 074 | 11.08.2026")["date"] == "11.08.2026"


def test_a_remark_can_only_be_written_to_an_order_in_that_batch(monkeypatch):
    monkeypatch.setattr(bo, "notify_order_change", lambda *a, **k: None)

    mine = StubSession([("05797#06828",)])
    ok = bo.set_order_remark(
        "PO094", bo.RemarkPayload(order_id="05797#06828", remark="  held at hub  "), mine
    )
    assert ok["bulk_remark"] == "held at hub"               # trimmed, one line
    assert mine.writes and mine.writes[0][1]["oid"] == "05797#06828"

    stranger = StubSession([("05797#06828",)])
    try:
        bo.set_order_remark(
            "PO094", bo.RemarkPayload(order_id="05797#09999", remark="x"), stranger
        )
        raise AssertionError("an order outside the batch was allowed to be written")
    except HTTPException as exc:
        assert exc.status_code == 404
    assert not stranger.writes


if __name__ == "__main__":
    class _Monkey:
        def setattr(self, obj, name, value):
            setattr(obj, name, value)

    test_every_report_row_is_as_wide_as_the_header_row()
    test_the_report_carries_the_po_the_remark_and_a_real_awb_only()
    test_a_dateless_remarks_line_does_not_report_its_bank_code_as_a_date()
    test_a_remark_can_only_be_written_to_an_order_in_that_batch(_Monkey())
    print("bulk report + remark checks passed")
