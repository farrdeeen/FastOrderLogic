"""Freight sync: the two conversions that decide whether the stored number is right.

    python3 backend/tests/test_freight_sync.py

No DB, no network — these are the pure bits. A wrong ChargedWeight unit prices a
0.6 kg parcel as a 600 kg one (or the reverse), and a weekly timer that fires the
same day it was scheduled would sweep every startup instead of once a week.
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import freight_sync as fs  # noqa: E402


def test_charged_weight_units():
    # Grams — what Delhivery's B2C tracking actually returns.
    assert fs._charged_kg(500) == 0.5
    assert fs._charged_kg("1200") == 1.2
    # Kilograms — the accounts that report kg. 49 kg would be absurd for B2C,
    # so the boundary sits below it.
    assert fs._charged_kg(0.5) == 0.5
    assert fs._charged_kg(2) == 2
    assert fs._charged_kg(49.9) == 49.9
    assert fs._charged_kg(50) == 0.05
    # Not weighed yet / junk → no price, the row keeps its NULL.
    assert fs._charged_kg(None) is None
    assert fs._charged_kg(0) is None
    assert fs._charged_kg("") is None
    assert fs._charged_kg("NA") is None


def test_payment_mode():
    assert fs._payment_mode("cod") == "COD"
    assert fs._payment_mode("COD") == "COD"
    assert fs._payment_mode("prepaid") == "Prepaid"
    assert fs._payment_mode(None) == "Prepaid"


def test_weekly_schedule():
    fs.RUN_WEEKDAY, fs.RUN_HOUR = 0, 3          # Monday 03:00
    hour = 3600

    # Wednesday 12:00 → the coming Monday, five days out.
    wed = datetime(2026, 8, 12, 12, 0)
    assert fs._seconds_until_run(wed) == 5 * 24 * hour - 9 * hour

    # Monday 01:00 → later the same morning.
    assert fs._seconds_until_run(datetime(2026, 8, 10, 1, 0)) == 2 * hour

    # Monday 03:00 exactly, and after it → next week, never a same-tick refire.
    assert fs._seconds_until_run(datetime(2026, 8, 10, 3, 0)) == 7 * 24 * hour
    assert fs._seconds_until_run(datetime(2026, 8, 10, 4, 0)) == 7 * 24 * hour - hour


if __name__ == "__main__":
    test_charged_weight_units()
    test_payment_mode()
    test_weekly_schedule()
    print("✅ freight sync: weight units, payment mode and weekly timer all hold")
