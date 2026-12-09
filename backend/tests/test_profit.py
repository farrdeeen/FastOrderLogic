"""Profit & Ads allocation math (routes/profit.build_report) — no DB."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes.profit import build_report, parse_freight, normalise_use_case


def line(item_id, order_id, product_id, qty, rev, unit_cost=None, channel="mtm-store",
         platform=None, freight="", use_case=None, campaign="c1", ad="a1"):
    return {"item_id": item_id, "order_id": order_id, "product_id": product_id, "quantity": qty,
            "total_price": rev, "unit_cost": unit_cost, "created_at": "2026-11-05 10:00:00",
            "channel": channel, "use_case": use_case, "frieght": freight,
            "product_name": f"P{product_id}", "ad_platform": platform,
            "ad_campaign_id": campaign if platform else None, "ad_adset_id": None,
            "ad_id": ad if platform else None}


def spend(platform, product_id, amount, campaign="c1", ad="a1"):
    return {"platform": platform, "campaign_id": campaign, "ad_id": ad, "product_id": product_id,
            "campaign_name": "Camp", "spend": amount, "impressions": 10, "clicks": 2}


def test_allocation_reconciles_to_the_bill():
    lines = [
        line(1, "A", 7, 2, 1000, unit_cost=300, platform="meta", freight="100"),
        line(2, "A", 8, 1, 1000, unit_cost=200, platform="meta", freight="100"),
        line(3, "B", 7, 1, 500, unit_cost=300, platform="meta", freight="0"),
        line(4, "C", 7, 1, 500, unit_cost=None, channel="AI_ASSISTANT", platform="meta"),
        line(5, "D", 7, 1, 500, unit_cost=300),  # unattributed
    ]
    bill = [spend("meta", 7, 90), spend("meta", 0, 50), spend("meta", 9, 40),  # 9: no orders
            spend("google", 0, 25)]                                           # no google orders
    r = build_report(lines, bill, {7: "P7", 8: "P8", 9: "P9"})
    by = {l["item_id"]: l for l in r["lines"]}

    # product 7: 90 over 3 meta units (lines 1,3) = 30/unit; AI line 4 excluded
    # product 0: 50 over meta revenue 2500 by revenue
    assert by[1]["ad_cost"] == round(60 + 50 * 1000 / 2500, 2)
    assert by[2]["ad_cost"] == round(0 + 50 * 1000 / 2500, 2)   # product 8 has no spend
    assert by[3]["ad_cost"] == round(30 + 50 * 500 / 2500, 2)
    assert by[4]["ad_cost"] == 0 and by[5]["ad_cost"] == 0

    a = r["ad_spend"]
    assert a["total"] == 205
    assert a["unallocated"] == 65            # product 9 (40) + google product 0 (25)
    assert abs(a["allocated"] + a["unallocated"] - a["total"]) < 0.01

    # freight split by line revenue; "0" = unknown, flagged not zeroed silently
    assert by[1]["freight_share"] == 50 and by[2]["freight_share"] == 50
    assert by[3]["freight_share"] is None and "no_freight" in by[3]["flags"]
    assert "no_unit_cost" in by[4]["flags"] and by[4]["line_cost"] is None
    assert by[1]["profit"] == round(1000 - 600 - 50 - by[1]["ad_cost"], 2)

    assert r["totals"]["revenue"] == 3500
    assert r["totals"]["lines_missing_unit_cost"] == 1


def test_helpers():
    assert parse_freight("57.82") == 57.82
    assert parse_freight("") is None and parse_freight("0") is None and parse_freight(None) is None
    assert normalise_use_case("  For   Office\nUSE ") == "for office use"
