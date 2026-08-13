"""The downloadable format sheet must be one the parser actually reads back.

    python3 backend/tests/test_bulk_template.py

A template that drifts from _HEADERS is worse than none: it is handed out as
"the supported format" and then fails on upload. So this writes the real file
with the real writer, reads it back with the real reader, and checks the parser
finds the header row and both items of the multi-item sample. No DB, no network.
"""

import sys
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.bulk_order_service import (  # noqa: E402
    _HEADERS, _header_map, _norm, TEMPLATE_HEADERS, TEMPLATE_WIDTHS, parse_items, template_row,
)
from services.xlsx_reader import read_rows  # noqa: E402
from services.xlsx_writer import write_sheet  # noqa: E402

PRODUCTS = ["Mantra MFS110 L1", "Morpho MSO 1300 E3"]


def _build():
    return write_sheet(
        TEMPLATE_HEADERS, [template_row(PRODUCTS)],
        sheet_name="Dispatch Sheet", widths=TEMPLATE_WIDTHS,
    )


def test_every_template_header_is_one_the_parser_knows():
    for header in TEMPLATE_HEADERS:
        assert _norm(header) in _HEADERS, f"parser does not recognise {header!r}"
    # A width per column, or Excel silently shifts the sizing across the sheet.
    assert len(TEMPLATE_WIDTHS) == len(TEMPLATE_HEADERS)


def test_the_file_reads_back_through_the_real_reader():
    rows = read_rows(BytesIO(_build()))
    assert len(rows) == 2, "header row + one sample row"

    header_row, columns = _header_map(rows)
    assert header_row == 0
    # Every column lands on a field, and the ones an order cannot be built
    # without are all present.
    fields = set(columns.values())
    for required in ("name", "mobile", "address_line", "pincode", "state", "items", "amount"):
        assert required in fields, f"{required} missing from the template"


def test_the_sample_row_is_genuinely_multi_item():
    rows = read_rows(BytesIO(_build()))
    _, columns = _header_map(rows)
    record = {field: rows[1][i] for i, field in columns.items()}

    items = parse_items(record["items"])
    assert len(items) == 2, "the example must show more than one product on one consignee"
    assert items[0]["raw_name"] == PRODUCTS[0] and items[0]["qty"] == 2
    assert items[1]["raw_name"] == PRODUCTS[1] and items[1]["qty"] == 1

    # The fields that make a row committable, as the parser sees them.
    assert record["name"] and record["address_line"]
    assert len(str(record["mobile"])) == 10
    assert len(str(record["pincode"])) == 6
    assert float(record["amount"]) > 0


def test_it_still_works_with_an_empty_catalogue():
    # No products in the DB must not produce a row with a blank item cell.
    assert parse_items(template_row([])[TEMPLATE_HEADERS.index("Item Name * Quantity")])


if __name__ == "__main__":
    test_every_template_header_is_one_the_parser_knows()
    test_the_file_reads_back_through_the_real_reader()
    test_the_sample_row_is_genuinely_multi_item()
    test_it_still_works_with_an_empty_catalogue()
    print("✅ bulk template: headers match the parser, file round-trips, sample is multi-item")
