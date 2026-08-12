"""Self-check for the dispatch-sheet parser. No DB, no framework.

    python3 backend/tests/test_bulk_order_parse.py [sheet.xlsx]

The store's MySQL refuses connections from a workstation, so the product /
state / price lookups are stubbed with a fake session that answers by matching
on the SQL text. What is actually under test is the parsing: header discovery,
the multi-line "name * qty" item cell, split mobile numbers, and the pincode /
state / product validations that decide what the reviewer is shown.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.bulk_order_service import (  # noqa: E402
    _load_products,
    _match_product,
    _mobile,
    _sheet_date,
    _suggest,
    customer_name_for,
    parse_items,
    parse_sheet,
    remarks_for,
)
from services.xlsx_reader import read_rows  # noqa: E402

PRODUCTS = [
    (1, "Pax D180 Classic Pinpad Device", "PAXD180", 18),
    (2, "Mantra MFS110-L1", "MFS110L1", 18),
    (3, "Idemia Morpho MSO1300E3RD-L1", "MSO1300E3", 18),
    (4, "TATVIK POS-5805DD Thermal Receipt Printer", "TATVIK5805", 18),
    (5, "Raivens GPS", "RAIGPS", 18),
    (6, "Raivens GPS Antenna", "RAIANT", 18),
    (7, "Banner", "BANNER", 5),
    (8, 'DaSh Mini 58BT 2" Mobile Thermal Receipt Printer', "DASHMINI", 18),
    (9, "Dash 58mm Bluetooth Usb Thermal Receipt Printer", "DASH58", 18),
    (10, "Fake Currency Detector", "FCD", 18),
    (11, "MIS100V2 IRIS", "MIS100V2", 18),
]

STATES = [
    (1, "Odisha"), (2, "Delhi"), (3, "Andhra Pradesh"), (4, "Punjab"),
    (5, "Himachal Pradesh"), (6, "West Bengal"), (7, "Rajasthan"),
    (8, "Madhya Pradesh"), (9, "Haryana"), (10, "Uttar Pradesh"),
    (11, "Uttarakhand"), (12, "Maharashtra"), (13, "Chhattisgarh"),
    (14, "Bihar"), (15, "Jharkhand"),
]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class FakeSession:
    """Answers the three queries parse_sheet makes, by SQL keyword."""

    def execute(self, statement, params=None):
        sql = str(statement)
        if "FROM products" in sql:
            return _Result([
                {"product_id": p, "name": n, "sku_id": s, "gst_percent": g}
                for p, n, s, g in PRODUCTS
            ])
        if "FROM state" in sql:
            return _Result([{"state_id": i, "name": n} for i, n in STATES])
        if "device_transaction" in sql:
            return _Result([{"sku_id": s, "price": 1000.0} for _, _, s, _ in PRODUCTS])
        if "offline_customer" in sql:
            return _Result([])
        raise AssertionError(f"unexpected query: {sql[:80]}")


def test_item_cell():
    assert parse_items("Pax D180 Classic Pinpad Device * 3") == [
        {"raw_name": "Pax D180 Classic Pinpad Device", "qty": 3}
    ]
    # No space before the '*' — the sheet does this on Banner and Antenna rows.
    multi = parse_items("Raivens GPS * 1\nRaivens GPS Antenna* 1\nBanner* 1")
    assert [i["raw_name"] for i in multi] == ["Raivens GPS", "Raivens GPS Antenna", "Banner"]
    assert all(i["qty"] == 1 for i in multi)
    # A '*' with nothing before it isn't a quantity marker.
    assert parse_items("Some Device") == [{"raw_name": "Some Device", "qty": 1}]
    assert parse_items("") == []
    assert parse_items(None) == []


def test_customer_name():
    # The exact format asked for: consignee, a space, then the party.
    assert (
        customer_name_for("Mr. Rajesh Mahapatra", "Vakrangee Limited")
        == "Mr. Rajesh Mahapatra Vakrangee Limited"
    )
    # Sheet cells carry stray double spaces and trailing blanks.
    assert (
        customer_name_for("Mr.  Rajesh Mahapatra ", " Vakrangee Limited")
        == "Mr. Rajesh Mahapatra Vakrangee Limited"
    )
    # Re-uploading a sheet whose names already carry the party must not double it.
    assert (
        customer_name_for("Mr. Rajesh Mahapatra Vakrangee Limited", "Vakrangee Limited")
        == "Mr. Rajesh Mahapatra Vakrangee Limited"
    )
    assert customer_name_for("Mr. Rajesh Mahapatra", "") == "Mr. Rajesh Mahapatra"
    assert len(customer_name_for("X" * 200, "Vakrangee Limited")) == 150


def test_remarks():
    assert remarks_for("074", "11.08.2026", "UCO") == "PO 074 | 11.08.2026 | KO: UCO"
    assert remarks_for("074", "11.08.2026", "") == "PO 074 | 11.08.2026"
    assert remarks_for("", "", "") == ""
    assert len(remarks_for("074", "11.08.2026", "K" * 400)) == 255


def test_sheet_date():
    assert _sheet_date("11.08.2026") == "11.08.2026"
    # A cell Excel stored as a real date arrives as a serial number.
    assert _sheet_date(46245) == "11.08.2026"
    assert _sheet_date(None) == ""
    # A plain small number is not a date — pass it through untouched.
    assert _sheet_date(74) == "74"


def test_matching_is_exact_only():
    index, catalogue = _load_products(FakeSession())

    # Case, spacing and punctuation are free — same key, so still an exact hit.
    for spelling in ("Mantra MFS110-L1", "mantra mfs110 l1", "MANTRAMFS110L1"):
        assert _match_product(spelling, index)["product_id"] == 2, spelling
    # SKU works as a name.
    assert _match_product("MFS110L1", index)["product_id"] == 2

    # The trap this replaced: "Raivens GPS" is a strict prefix of
    # "Raivens GPS Antenna". Each must resolve to itself, and a third name that
    # merely contains one of them must resolve to nothing at all.
    assert _match_product("Raivens GPS", index)["product_id"] == 5
    assert _match_product("Raivens GPS Antenna", index)["product_id"] == 6
    assert _match_product("Raivens GPS Antenna Mount Kit", index) is None
    assert _match_product("Mantra MFS110-L1 White", index) is None
    assert _match_product("", index) is None

    # ...but the near-miss still tells the reviewer where to look.
    names = [s["name"] for s in _suggest("Raivens GPS Antenna Mount Kit", catalogue)]
    assert "Raivens GPS Antenna" in names, names


def test_price_falls_back_to_packet_amount():
    """A product never booked into stock has no inward device_transaction row,
    so _load_prices returns nothing for it. Without a fallback the order was
    written with subtotal 0 against a real total — the arithmetic disagreed
    with itself. The packet amount is spread across the units instead."""
    class NoPrices(FakeSession):
        def execute(self, statement, params=None):
            if "device_transaction" in str(statement):
                return _Result([])
            return super().execute(statement, params)

    header = ["Consignee NAME", "Consignee MOBILE NO.", "Address", "STATE", "PINCODE",
              "ITEM NAME * Quantity", "Amount on Packet"]

    # 3 units, ₹7800 packet -> ₹2600 each, and the lines now total the packet.
    result = parse_sheet(NoPrices(), [
        header,
        ["Mr. Test", "9876543210", "Somewhere", "Odisha", "768048",
         "Pax D180 Classic Pinpad Device * 3", 7800],
    ])
    item = result["drafts"][0]["items"][0]
    assert item["unit_price"] == 2600.0, item
    assert item["price_source"] == "packet_amount"
    assert item["unit_price"] * item["qty"] == 7800

    # Mixed products split by unit count, not by line.
    mixed = parse_sheet(NoPrices(), [
        header,
        ["Mr. Test", "9876543210", "Somewhere", "Odisha", "768048",
         "Raivens GPS * 1\nRaivens GPS Antenna * 1", 4550],
    ])
    assert [i["unit_price"] for i in mixed["drafts"][0]["items"]] == [2275.0, 2275.0]

    # A real catalogue price always wins — the fallback must not overwrite it.
    priced = parse_sheet(FakeSession(), [
        header,
        ["Mr. Test", "9876543210", "Somewhere", "Odisha", "768048",
         "Pax D180 Classic Pinpad Device * 3", 7800],
    ])
    assert priced["drafts"][0]["items"][0]["unit_price"] == 1000.0
    assert "price_source" not in priced["drafts"][0]["items"][0]


def test_duplicate_item_lines_merge():
    """Two lines naming one product become one line — two order_items rows for
    the same SKU would fight over the same device_transaction serials."""
    result = parse_sheet(
        FakeSession(),
        [
            ["Consignee NAME", "Consignee MOBILE NO.", "Address", "STATE", "PINCODE",
             "ITEM NAME * Quantity", "Amount on Packet"],
            ["Mr. Test", "9876543210", "Somewhere", "Delhi", "110001",
             "Mantra MFS110-L1 * 2\nMantra MFS110-L1 * 3", 5000],
        ],
    )
    items = result["drafts"][0]["items"]
    assert len(items) == 1, items
    assert items[0]["qty"] == 5, items[0]


def test_mobile():
    assert _mobile(9178662222) == "9178662222"
    assert _mobile("8920973131 / 7976388852") == "8920973131"
    assert _mobile("+91 89209 73131") == "8920973131"
    assert _mobile("not a phone") == ""
    assert _mobile(None) == ""


def test_sheet(path):
    result = parse_sheet(FakeSession(), read_rows(path))
    assert not result["error"], result["error"]
    drafts = result["drafts"]
    assert len(drafts) == 54, f"expected 54 consignees, got {len(drafts)}"
    assert result["po_number"] == "074", result["po_number"]

    first = drafts[0]
    assert first["name"] == "Mr. Rajesh Mahapatra", first["name"]
    assert first["mobile"] == "9178662222"
    assert first["pincode"] == "768048"
    assert first["state_name"] == "Odisha"
    assert first["amount"] == 7800
    assert first["items"] == [{
        "raw_name": "Pax D180 Classic Pinpad Device", "qty": 3, "product_id": 1,
        "product_name": "Pax D180 Classic Pinpad Device", "sku_id": "PAXD180",
        "unit_price": 1000.0, "gst_percent": 18.0, "suggestions": [],
    }], first["items"]
    assert not first["issues"], first["issues"]
    assert first["ko_code"] == ""
    assert first["po_date"] == "11.08.2026", first["po_date"]

    # The KO/bank column is sparse; where it is filled it reaches remarks.
    saida = next(d for d in drafts if d["name"].startswith("Ms. Saida"))
    assert saida["ko_code"] == "UCO", saida["ko_code"]
    assert (
        remarks_for(result["po_number"], saida["po_date"], saida["ko_code"])
        == "PO 074 | 11.08.2026 | KO: UCO"
    )

    # Row 13 (sheet row 14): the five-line kit, the hardest item cell in the file.
    kit = next(d for d in drafts if len(d["items"]) == 5)
    assert [i["product_id"] for i in kit["items"]] == [3, 5, 6, 4, 7], kit["items"]

    # Every row resolved every product and a real state — if the sheet grows a
    # new device this fails loudly instead of silently dropping the line.
    unmatched = [(d["row"], d["issues"]) for d in drafts if d["issues"]]
    assert not unmatched, unmatched
    assert all(d["state_id"] for d in drafts)
    assert all(len(d["pincode"]) == 6 for d in drafts)
    assert all(d["amount"] > 0 for d in drafts)

    # Split-mobile row keeps only the first number.
    koushal = next(d for d in drafts if d["name"].startswith("Mr. Koushal"))
    assert koushal["mobile"] == "8920973131", koushal["mobile"]


if __name__ == "__main__":
    test_item_cell()
    test_mobile()
    test_customer_name()
    test_remarks()
    test_sheet_date()
    test_matching_is_exact_only()
    test_price_falls_back_to_packet_amount()
    test_duplicate_item_lines_merge()
    sheet = sys.argv[1] if len(sys.argv) > 1 else None
    if sheet:
        test_sheet(sheet)
        print("sheet parse OK")
    else:
        print("unit checks OK (pass a sheet path to also parse a real file)")
