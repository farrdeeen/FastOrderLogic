"""Freight sync: what we read out of the courier's charge ledger, and when.

    python3 backend/tests/test_freight_sync.py

No DB, no network. The record below is a real row from Ekart's
/data/v2/shipment-charges/list, trimmed — it pins the field names the money
comes out of, so a renamed field fails here instead of silently writing nothing.
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import freight_sync as fs  # noqa: E402

EKART_RECORD = {
    "ctime": 1786541537282,
    "chargeDate": 1786598105000,
    "id": "LUAP0001424883",
    "swiftId": "LUAP0001424883",
    "wbn": "LUAP0001424883",
    "orderNumber": "05525#06007",
    "shipmentStatus": "Out for Pickup",
    "zone": "D",
    "courier": "EKART",
    "chargedWeight": 500,
    "freightCharges": "49.00",
    "codCharges": "0.00",
    "taxes": "8.82",
    "total": "57.82",
}


def test_reads_the_billed_total():
    charges = fs.parse_charge_records([EKART_RECORD])
    # Keyed both ways: our order id, and the waybill for anything manifested
    # outside this system.
    assert charges["05525#06007"] == 57.82
    assert charges["LUAP0001424883"] == 57.82
    # The billed total, not the freight component — taxes and COD are debited too.
    assert charges["05525#06007"] != 49.00


def test_skips_what_is_not_billed_yet():
    # No total, null total, zero: Ekart has not charged for these. Storing 0
    # would read as "this shipment was free" and never be revisited.
    assert fs.parse_charge_records([{"orderNumber": "A", "total": None}]) == {}
    assert fs.parse_charge_records([{"orderNumber": "A", "total": "0.00"}]) == {}
    assert fs.parse_charge_records([{"orderNumber": "A"}]) == {}
    assert fs.parse_charge_records([{"total": "57.82"}]) == {}   # nothing to match on
    assert fs.parse_charge_records([]) == {}
    assert fs.parse_charge_records(None) == {}
    assert fs.parse_charge_records([{"orderNumber": "A", "total": "n/a"}]) == {}


def test_weekly_schedule():
    fs.RUN_WEEKDAY, fs.RUN_HOUR = 0, 3          # Monday 03:00
    hour = 3600

    # Wednesday 12:00 → the coming Monday, five days out.
    assert fs._seconds_until_run(datetime(2026, 8, 12, 12, 0)) == 5 * 24 * hour - 9 * hour
    # Monday 01:00 → later the same morning.
    assert fs._seconds_until_run(datetime(2026, 8, 10, 1, 0)) == 2 * hour
    # Monday 03:00 exactly, and after it → next week, never a same-tick refire.
    assert fs._seconds_until_run(datetime(2026, 8, 10, 3, 0)) == 7 * 24 * hour
    assert fs._seconds_until_run(datetime(2026, 8, 10, 4, 0)) == 7 * 24 * hour - hour


if __name__ == "__main__":
    test_reads_the_billed_total()
    test_skips_what_is_not_billed_yet()
    test_weekly_schedule()
    print("✅ freight sync: billed totals parsed, unbilled skipped, weekly timer holds")
