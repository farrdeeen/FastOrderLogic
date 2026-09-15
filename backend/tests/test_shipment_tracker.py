"""Shipment tracker: how a courier's track response becomes a row state.

    backend/venv/bin/python -m pytest backend/tests/test_shipment_tracker.py

No DB, no network. The objects below are real responses captured live on
2026-09-12 (trimmed), so a renamed courier field fails here rather than
silently leaving every parcel "in transit" forever.
"""

import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DB_USER", "test")
os.environ.setdefault("DB_NAME", "test")

from services.shipment_tracker import (  # noqa: E402
    classify_delhivery,
    classify_ekart,
    is_delayed,
)

# ── Delhivery: ShipmentData[i].Shipment ───────────────────────────────────────
DLV_IN_TRANSIT = {
    "AWB": "12975410139941",
    "DispatchCount": 0,
    "ExpectedDeliveryDate": "2026-09-18T23:59:59",
    "PromisedDeliveryDate": "2026-09-18T23:59:59",
    "DeliveryDate": None,
    "RTOStartedDate": None,
    "FirstAttemptDate": None,
    "OutDestinationDate": "2026-09-12T04:56:28.71",   # 2-digit fraction, real
    "Status": {
        "Instructions": "Bag Added To Trip",
        "Status": "In Transit",
        "StatusCode": "X-DLL2F",
        "StatusDateTime": "2026-09-12T22:03:39.858",
        "StatusLocation": "Gurgaon_Tauru_GW (Haryana)",
        "StatusType": "UD",
    },
}

DLV_DELIVERED_THIRD_TRY = {
    "AWB": "12975410138854",
    "DispatchCount": 3,
    "ExpectedDeliveryDate": "2026-09-01T23:59:59",
    "DeliveryDate": "2026-09-01T19:52:24.002",
    "RTOStartedDate": None,
    "FirstAttemptDate": "2026-08-30T11:09:34.709",
    "Status": {
        "Instructions": "Delivered to consignee",
        "Status": "Delivered",
        "StatusDateTime": "2026-09-01T19:52:24.002",
        "StatusLocation": "Kollam_Kadapakada_D (Kerala)",
        "StatusType": "DL",
    },
}

DLV_NDR = {
    **DLV_IN_TRANSIT,
    "DispatchCount": 1,
    "FirstAttemptDate": "2026-09-13T10:12:00",
    "Status": {
        "Instructions": "Consignee not available",
        "Status": "Pending",
        "StatusDateTime": "2026-09-13T14:20:11.100",
        "StatusLocation": "Kollam_Kadapakada_D (Kerala)",
        "StatusType": "UD",
    },
}

DLV_OUT_FOR_DELIVERY = {
    **DLV_NDR,
    "Status": {**DLV_NDR["Status"], "Status": "Dispatched", "Instructions": "Out for delivery"},
}

DLV_RTO = {
    **DLV_NDR,
    "DispatchCount": 3,
    "RTOStartedDate": "2026-09-16T09:00:00",
    "Status": {**DLV_NDR["Status"], "Status": "RTO", "StatusType": "RT"},
}

DLV_SELLER_CANCELLED = {
    **DLV_IN_TRANSIT,
    "ExpectedDeliveryDate": None,
    "PromisedDeliveryDate": None,
    "Status": {
        "Instructions": "Seller cancelled the order",
        "Status": "Not Picked",
        "StatusDateTime": "2026-08-20T12:00:00",
        "StatusLocation": "",
        "StatusType": "UD",
    },
}

# ── Ekart: normalised output of routes.ekart.track_shipment ───────────────────
EK_JUST_PLACED = {
    "courier_partner": "ekart",
    "waybill": "LUAP0001532727",
    "status": "Order Placed",
    "expected_date": "",            # edd absent until pickup — real
    "ndr_status": "",
    "attempts": None,
    "timeline": [{"date": "2026-09-12T14:32:00", "status": "Order Placed",
                  "location": "Fkl_Kalash_NDC Gurgaon", "remark": ""}],
}

EK_LATE = {
    **EK_JUST_PLACED,
    "waybill": "LUAP0001500934",
    "status": "In Transit",
    "expected_date": "2026-09-10T11:30:00",
    "timeline": [{"date": "2026-09-11T08:00:00", "status": "In Transit",
                  "location": "Motherhub_DIC NEW DELHI", "remark": ""}],
}

EK_DELIVERED = {**EK_LATE, "status": "Delivered",
                "timeline": [{"date": "2026-09-12T11:00:00", "status": "Delivered",
                              "location": "Kollam", "remark": ""}]}

EK_OUT_FOR_DELIVERY = {**EK_LATE, "status": "Out For Delivery"}
EK_NDR_BY_TEXT = {**EK_LATE, "status": "Undelivered",
                  "timeline": [{"date": "2026-09-12T15:00:00", "status": "Undelivered",
                                "location": "Kollam", "remark": "Customer not reachable"}]}
EK_NDR_BY_FIELD = {**EK_LATE, "ndr_status": "CNA", "attempts": 1}

# Live LUAP0001521412 (2026-09-15), trimmed: attempts is absent, the timeline
# tells the story — OFD, undelivered, OFD again, delivered.
def _ek(status, remark="", date="2026-09-14T10:00:00"):
    return {"date": date, "status": status, "location": "BargurHub_BRR BARGUR", "remark": remark}

EK_SECOND_TRY_TIMELINE = [                      # newest first, as track_shipment returns it
    _ek("Delivered", date="2026-09-14T16:30:00"),
    _ek("Out for Delivery", date="2026-09-14T16:13:00"),
    _ek("Undelivered", "CUSTOMER_NO_RESPONSE", "2026-09-14T13:38:00"),
    _ek("Out for Delivery", "OFD", "2026-09-14T10:30:00"),
    _ek("In Transit", "Received at BargurHub_BRR", "2026-09-14T07:43:00"),
]
EK_DELIVERED_SECOND_TRY = {**EK_LATE, "status": "Delivered", "attempts": None, "timeline": EK_SECOND_TRY_TIMELINE}
EK_FAILED_ONCE = {**EK_LATE, "status": "Undelivered", "attempts": None, "timeline": EK_SECOND_TRY_TIMELINE[2:]}
EK_RETRY_IN_PROGRESS = {**EK_LATE, "status": "Out for Delivery", "ndr_status": "Delivery Rescheduled",
                        "attempts": None, "timeline": EK_SECOND_TRY_TIMELINE[1:]}


def test_delhivery_in_transit():
    p = classify_delhivery(DLV_IN_TRANSIT)
    assert p["state"] == "in_transit"
    assert p["edd"] == datetime(2026, 9, 18, 23, 59, 59)
    assert p["last_scan"] == "Bag Added To Trip · Gurgaon_Tauru_GW (Haryana)"
    assert p["last_scan_at"] == datetime(2026, 9, 12, 22, 3, 39)   # fraction dropped
    assert p["attempts"] == 0 and p["ndr_reason"] is None and p["delivered_at"] is None


def test_delhivery_delivered_after_failed_attempts_is_not_ndr():
    p = classify_delhivery(DLV_DELIVERED_THIRD_TRY)
    assert p["state"] == "delivered"
    assert p["attempts"] == 3
    assert p["delivered_at"] == datetime(2026, 9, 1, 19, 52, 24)
    assert p["ndr_reason"] is None


def test_delhivery_failed_attempt_is_ndr_with_reason():
    p = classify_delhivery(DLV_NDR)
    assert p["state"] == "ndr"
    assert p["ndr_reason"] == "Consignee not available"


def test_delhivery_out_for_delivery_is_an_attempt_in_progress():
    # DispatchCount already ticked, but nothing has failed yet.
    assert classify_delhivery(DLV_OUT_FOR_DELIVERY)["state"] == "in_transit"


def test_delhivery_rto_and_cancelled():
    assert classify_delhivery(DLV_RTO)["state"] == "rto"
    assert classify_delhivery(DLV_SELLER_CANCELLED)["state"] == "cancelled"
    assert classify_delhivery(DLV_SELLER_CANCELLED)["edd"] is None


def test_ekart_no_edd_is_in_transit_and_never_delayed():
    p = classify_ekart(EK_JUST_PLACED)
    assert p["state"] == "in_transit" and p["edd"] is None and p["attempts"] == 0
    assert not is_delayed(p["state"], p["edd"], now=datetime(2026, 12, 1))


def test_ekart_states():
    assert classify_ekart(EK_DELIVERED)["state"] == "delivered"
    assert classify_ekart(EK_DELIVERED)["delivered_at"] == datetime(2026, 9, 12, 11, 0)
    assert classify_ekart(EK_OUT_FOR_DELIVERY)["state"] == "in_transit"   # "deliver" ≠ delivered
    assert classify_ekart(EK_NDR_BY_TEXT)["state"] == "ndr"
    assert classify_ekart(EK_NDR_BY_TEXT)["ndr_reason"] == "Customer not reachable"
    assert classify_ekart(EK_NDR_BY_FIELD)["state"] == "ndr"
    assert classify_ekart(EK_NDR_BY_FIELD)["ndr_reason"] == "CNA"


def test_ekart_attempts_are_counted_from_out_for_delivery_scans():
    assert classify_ekart(EK_DELIVERED_SECOND_TRY)["attempts"] == 2
    assert classify_ekart(EK_DELIVERED_SECOND_TRY)["state"] == "delivered"
    p = classify_ekart(EK_FAILED_ONCE)
    assert p["state"] == "ndr" and p["attempts"] == 1 and p["ndr_reason"] == "CUSTOMER_NO_RESPONSE"
    # Back out on the road: an attempt in progress, not a standing NDR — even
    # though ndrStatus still says rescheduled.
    p = classify_ekart(EK_RETRY_IN_PROGRESS)
    assert p["state"] == "in_transit" and p["attempts"] == 2
    assert classify_ekart(EK_NDR_BY_FIELD)["attempts"] == 1        # the field still counts when present


def test_delayed_is_edd_plus_one_day_and_only_while_active():
    p = classify_ekart(EK_LATE)                       # EDD 10 Sep 11:30
    assert not is_delayed(p["state"], p["edd"], now=datetime(2026, 9, 11, 11, 0))   # inside grace
    assert is_delayed(p["state"], p["edd"], now=datetime(2026, 9, 12, 17, 0))       # 2 days past
    assert not is_delayed("delivered", p["edd"], now=datetime(2026, 9, 12, 17, 0))
    assert is_delayed("ndr", p["edd"], now=datetime(2026, 9, 12, 17, 0))




# ── Excel export: the colour band survives the trip into the file ─────────────
def test_export_rows_are_filled_like_the_page():
    import re
    from zipfile import ZipFile
    from io import BytesIO
    from routes.couriers import shipment_status_label
    from services.xlsx_writer import STYLE_AMBER, STYLE_GREEN, STYLE_PLAIN, STYLE_RED, write_sheet

    late = {"is_delayed": 1, "minutes_past_edd": 7912, "state": "in_transit"}
    ndr = {"is_delayed": 0, "state": "ndr", "ndr_reason": "Customer Unavailable"}
    assert shipment_status_label(late) == "Delayed 5 days"
    assert shipment_status_label(ndr) == "Attempt failed — Customer Unavailable"
    assert shipment_status_label({"state": "delivered"}) == "Delivered"
    assert shipment_status_label({"state": "in_transit"}) == "In transit"

    blob = write_sheet(
        ["Order", "Note"],
        [["A", None], ["B", "x"], ["C", "y"], ["D", "z"]],
        row_styles=[STYLE_RED, STYLE_AMBER, STYLE_GREEN, STYLE_PLAIN],
    )
    with ZipFile(BytesIO(blob)) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        styles = z.read("xl/styles.xml").decode()
    # One solid fill per colour, in the order the STYLE_* ids point at.
    assert re.findall(r'fgColor rgb="(\w+)"', styles) == ["FFFFC7CE", "FFFFEB9C", "FFC6EFCE"]
    assert f'<c r="A2" t="inlineStr" s="{STYLE_RED}">' in sheet
    assert f'<c r="B2" s="{STYLE_RED}"/>' in sheet            # blank cell keeps the band
    assert f'<c r="A3" t="inlineStr" s="{STYLE_AMBER}">' in sheet
    assert f'<c r="A4" t="inlineStr" s="{STYLE_GREEN}">' in sheet
    assert '<c r="A5" t="inlineStr">' in sheet                  # plain row: no style


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
