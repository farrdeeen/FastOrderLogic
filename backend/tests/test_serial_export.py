"""The order-serials Excel export.

    python3 backend/tests/test_serial_export.py

One row per serial, and every row the same width as the header — a short row
does not fail, it silently shifts the columns after the gap. No DB: the order
payload is stubbed, so only the flattening and the sheet build run here.
"""

import sys
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402

import routes.serial_search as ss  # noqa: E402
from services.xlsx_reader import read_rows  # noqa: E402

PAYLOAD = {
    "order": {"order_id": "ORD-1"},
    "items": [
        {
            "product_name": "Router X",
            "sku_id": "RX-1",
            "serials": [
                {
                    "device_srno": "SN1",
                    "create_date": "2026-01-02 15:47:30",
                    "remarks": None,
                },
                {"device_srno": "SN2", "create_date": None, "remarks": "swapped"},
            ],
        },
        {"product_name": "Cable", "sku_id": None, "serials": []},
    ],
}


def _run(payload):
    ss._order_with_serials = lambda order_id, db: payload
    return ss.export_order_serials(order_id="ORD-1", db=None)


def test_one_row_per_serial():
    rows = read_rows(BytesIO(_run(PAYLOAD).body))
    assert rows[0] == ss._EXPORT_HEADERS, rows[0]
    assert len(rows) == 3, rows  # header + two serials, the empty item skipped
    assert [r[3] for r in rows[1:]] == ["SN1", "SN2"], rows
    assert rows[1][:3] == ["ORD-1", "Router X", "RX-1"], rows[1]
    # A real date cell, rendered dd.mm.yyyy — not the raw ISO timestamp, which
    # Excel would treat as text and refuse to sort chronologically.
    assert rows[1][4] == "02.01.2026", rows[1]
    # A blank cell must still hold its place, or "swapped" lands under a date.
    assert not rows[2][4] and rows[2][5] == "swapped", rows[2]


def test_no_serials_is_404():
    empty = {"order": {"order_id": "ORD-1"}, "items": [{"serials": []}]}
    try:
        _run(empty)
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("expected a 404 when nothing is assigned")


if __name__ == "__main__":
    test_one_row_per_serial()
    test_no_serials_is_404()
    print("ok")
