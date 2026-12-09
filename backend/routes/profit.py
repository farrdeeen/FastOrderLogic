"""
routes/profit.py
────────────────
Profit & Ads tab on the dashboard (super admin only).

GET  /profit/products                      products + selling price + purchase price
PUT  /profit/products/{product_id}         {purchase_price} — saves it, then freezes NULL unit_costs
PUT  /profit/items/{item_id}/unit-cost     {unit_cost} — manual per-line override
GET  /profit/report?start=&end=            profit lines, orders, ads, products, use cases

Ownership (shared DB with mtm-store):
  website writes  orders.use_case, orders.frieght, order_attribution, ad_spend_daily
  this app writes products.purchase_price, order_items.unit_cost, purchase_price_log
Everything else here is a SELECT. No triggers: the order poller reads these tables.

Freeze rule: order_items.unit_cost := products.purchase_price where unit_cost IS
NULL. Runs on every price save and nightly; never overwrites a non-NULL cost.
"""

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from auth.clerk_auth import get_current_user
from database import SessionLocal

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/profit", tags=["Profit & Ads"])

FREEZE_HOUR = 2  # server-local (IST), nightly
_TASK: Optional[asyncio.Task] = None
_SCHEMA_READY = False


def require_profit(user=Depends(get_current_user)):
    """Super admin only. Demo accounts carry fol_is_super_admin, so they are
    refused explicitly: purchase prices and margins are not demo material."""
    if not user.get("fol_is_super_admin") or user.get("fol_is_demo"):
        raise HTTPException(status_code=403, detail="Super admin access required")
    return user


# Report scope — the dashboard's Approved rule (routes/dashboard.py _converted +
# replacement + >100), on the online channels. One filter for every query here.
_BASE = """
    o.channel IN ('mtm-store', 'website', 'affiliate', 'AI_ASSISTANT')
    AND COALESCE(o.bulk_po, '') = ''
    AND o.created_at >= :start AND o.created_at < :end_excl
"""
_APPROVED = """
    LOWER(o.payment_status) IN ('paid', 'success', 'accepted')
    AND o.awb_number IS NOT NULL AND TRIM(o.awb_number) <> ''
    AND LEFT(UPPER(COALESCE(o.order_status, '')), 3) <> 'REJ'
    AND INSTR(LOWER(COALESCE(o.invoice_number, '')), 'replace') = 0
    AND o.total_amount > 100
"""
_SCOPE = f"{_BASE} AND {_APPROVED}"

_PRICE_LOG_DDL = """
CREATE TABLE IF NOT EXISTS purchase_price_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    product_id INT NOT NULL,
    purchase_price DECIMAL(10,2) NULL,
    updated_by VARCHAR(255) NULL,
    updated_at DATETIME NOT NULL
)
"""

_FREEZE_SQL = """
    UPDATE order_items oi
    JOIN products p ON p.product_id = oi.product_id
    SET oi.unit_cost = p.purchase_price
    WHERE oi.unit_cost IS NULL AND p.purchase_price IS NOT NULL
"""


def ensure_schema(db) -> None:
    global _SCHEMA_READY
    if not _SCHEMA_READY:
        db.execute(text(_PRICE_LOG_DDL))
        db.commit()
        _SCHEMA_READY = True


def freeze_unit_costs(db, product_id: Optional[int] = None) -> int:
    """Copy purchase_price onto lines whose unit_cost is still NULL. Idempotent,
    so two gunicorn workers running it at once is harmless."""
    sql = _FREEZE_SQL + (" AND oi.product_id = :pid" if product_id is not None else "")
    n = db.execute(text(sql), {"pid": product_id}).rowcount
    db.commit()
    return n


# ── pure report math (tested in tests/test_profit.py) ────────────────────────
def parse_freight(raw) -> Optional[float]:
    """orders.frieght is VARCHAR. Blank, 0 or junk = not known yet (None)."""
    try:
        v = float(str(raw).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def normalise_use_case(raw) -> str:
    return " ".join(str(raw or "").split()).lower()


def _r(v):
    return None if v is None else round(v, 2)


def build_report(lines: list, spend: list, product_names: dict) -> dict:
    """lines: one dict per in-scope order item (see _LINES_SQL).
    spend: ad_spend_daily rows summed per (platform, campaign_id, ad_id, product_id).

    Ad cost: per platform × product, spend ÷ paid units attributed to that
    platform, × line qty. A platform's product_id 0 spend is spread over its
    attributed lines by revenue. What lands on no paid line is 'unallocated', so
    allocated + unallocated = the bill. AI_ASSISTANT and unattributed lines: 0.
    """
    # Order revenue and freight
    order_rev = defaultdict(float)
    order_lines = defaultdict(int)
    for ln in lines:
        order_rev[ln["order_id"]] += float(ln["total_price"] or 0)
        order_lines[ln["order_id"]] += 1

    def ad_platform(ln) -> str:
        if (ln["channel"] or "").upper() == "AI_ASSISTANT":
            return ""
        return (ln.get("ad_platform") or "").strip().lower()

    units = defaultdict(float)     # (platform, product_id) → paid units
    plat_rev = defaultdict(float)  # platform → attributed revenue
    for ln in lines:
        p = ad_platform(ln)
        if p:
            units[(p, ln["product_id"])] += float(ln["quantity"] or 0)
            plat_rev[p] += float(ln["total_price"] or 0)

    spend_pp = defaultdict(float)  # (platform, product_id) → spend
    total_spend = 0.0
    for s in spend:
        spend_pp[(s["platform"], int(s["product_id"] or 0))] += float(s["spend"] or 0)
        total_spend += float(s["spend"] or 0)

    out_lines = []
    for ln in lines:
        rev = float(ln["total_price"] or 0)
        qty = float(ln["quantity"] or 0)
        oid = ln["order_id"]
        unit_cost = None if ln["unit_cost"] is None else float(ln["unit_cost"])
        line_cost = None if unit_cost is None else unit_cost * qty
        freight = parse_freight(ln["frieght"])
        if freight is None:
            freight_share = None
        elif order_rev[oid] > 0:
            freight_share = freight * rev / order_rev[oid]
        else:
            freight_share = freight / order_lines[oid]
        p = ad_platform(ln)
        ad = 0.0
        if p:
            pid = ln["product_id"]
            if pid and units[(p, pid)] > 0:
                ad += spend_pp.get((p, pid), 0.0) / units[(p, pid)] * qty
            if plat_rev[p] > 0:
                ad += spend_pp.get((p, 0), 0.0) * rev / plat_rev[p]
        flags = []
        if unit_cost is None:
            flags.append("no_unit_cost")
        if freight is None:
            flags.append("no_freight")
        # Missing parts are left out of the cost and flagged — never a silent 0.
        profit_before_ads = rev - (line_cost or 0) - (freight_share or 0)
        out_lines.append({
            "item_id": ln["item_id"], "order_id": oid, "date": ln["created_at"],
            "channel": ln["channel"], "use_case": ln["use_case"],
            "product_id": ln["product_id"], "product": ln["product_name"],
            "qty": qty, "revenue": rev, "unit_cost": unit_cost, "line_cost": line_cost,
            "freight_share": freight_share, "ad_cost": ad,
            "profit_before_ads": profit_before_ads, "profit": profit_before_ads - ad,
            "flags": flags,
            "ad_platform": p or None, "ad_campaign_id": ln.get("ad_campaign_id"),
            "ad_adset_id": ln.get("ad_adset_id"), "ad_id": ln.get("ad_id"),
        })

    # Unallocated: spend with no attributed paid line to land on.
    unallocated_rows = []
    for (p, pid), amt in sorted(spend_pp.items()):
        if amt == 0:
            continue
        landed = plat_rev[p] > 0 if pid == 0 else units[(p, pid)] > 0
        if not landed:
            unallocated_rows.append({"platform": p, "product_id": pid,
                                     "product": product_names.get(pid) if pid else None,
                                     "spend": amt})
    allocated = sum(l["ad_cost"] for l in out_lines)
    unallocated = sum(u["spend"] for u in unallocated_rows)

    # Per order
    orders = {}
    for l in out_lines:
        o = orders.get(l["order_id"])
        if o is None:
            o = orders[l["order_id"]] = {
                k: l[k] for k in ("order_id", "date", "channel", "use_case", "ad_platform",
                                  "ad_campaign_id", "ad_adset_id", "ad_id")
            }
            o.update(qty=0.0, revenue=0.0, line_cost=0.0, freight_share=0.0, ad_cost=0.0,
                     profit_before_ads=0.0, profit=0.0, flags=set())
        for k in ("qty", "revenue", "ad_cost", "profit_before_ads", "profit"):
            o[k] += l[k]
        o["line_cost"] += l["line_cost"] or 0
        o["freight_share"] += l["freight_share"] or 0
        o["flags"].update(l["flags"])
    for o in orders.values():
        o["flags"] = sorted(o["flags"])

    # Ads performance: platform → campaign → ad. Keys from both sides so every
    # rupee of spend and every attributed order appears somewhere.
    camp_names = {}
    ads = defaultdict(lambda: {"spend": 0.0, "impressions": 0, "clicks": 0, "orders": set(),
                               "revenue": 0.0, "profit_before_ads": 0.0, "ad_cost": 0.0})
    for s in spend:
        key = (s["platform"], s["campaign_id"] or "", s["ad_id"] or "")
        a = ads[key]
        a["spend"] += float(s["spend"] or 0)
        a["impressions"] += int(s["impressions"] or 0)
        a["clicks"] += int(s["clicks"] or 0)
        if s.get("campaign_name"):
            camp_names[(key[0], key[1])] = s["campaign_name"]
    for l in out_lines:
        if not l["ad_platform"]:
            continue
        a = ads[(l["ad_platform"], l["ad_campaign_id"] or "", l["ad_id"] or "")]
        a["orders"].add(l["order_id"])
        a["revenue"] += l["revenue"]
        a["profit_before_ads"] += l["profit_before_ads"]
        a["ad_cost"] += l["ad_cost"]

    def finish(a):
        return {
            "spend": _r(a["spend"]), "impressions": a["impressions"], "clicks": a["clicks"],
            "orders": len(a["orders"]), "revenue": _r(a["revenue"]),
            "profit_before_ads": _r(a["profit_before_ads"]), "ad_cost": _r(a["ad_cost"]),
            "profit_after_ads": _r(a["profit_before_ads"] - a["ad_cost"]),
            "roas": round(a["revenue"] / a["spend"], 2) if a["spend"] else None,
        }

    def merge(rows):
        m = {"spend": 0.0, "impressions": 0, "clicks": 0, "orders": set(), "revenue": 0.0,
             "profit_before_ads": 0.0, "ad_cost": 0.0}
        for a in rows:
            for k in ("spend", "impressions", "clicks", "revenue", "profit_before_ads", "ad_cost"):
                m[k] += a[k]
            m["orders"] |= a["orders"]
        return m

    platforms = []
    for p in sorted({k[0] for k in ads}):
        campaigns = []
        for c in sorted({k[1] for k in ads if k[0] == p}):
            keys = sorted(k for k in ads if k[0] == p and k[1] == c)
            campaigns.append({
                "campaign_id": c, "campaign_name": camp_names.get((p, c)),
                **finish(merge(ads[k] for k in keys)),
                "ads": [{"ad_id": k[2], **finish(ads[k])} for k in keys],
            })
        platforms.append({"platform": p, **finish(merge(ads[k] for k in ads if k[0] == p)),
                          "campaigns": campaigns})

    by_product = []
    for (p, pid) in sorted(set(spend_pp) | set(units)):
        u = units.get((p, pid), 0.0)
        sp = spend_pp.get((p, pid), 0.0)
        by_product.append({
            "platform": p, "product_id": pid,
            "product": product_names.get(pid) if pid else "Not tied to a product",
            "spend": _r(sp), "paid_units": u,
            "cost_per_unit": _r(sp / u) if u and pid else None,
        })

    # Use cases
    uc = {}
    for o in orders.values():
        key = normalise_use_case(o["use_case"])
        g = uc.setdefault(key, {"use_case": key or None, "raw": set(), "orders": [], "revenue": 0.0})
        if o["use_case"] and o["use_case"].strip():
            g["raw"].add(o["use_case"].strip())
        g["orders"].append({"order_id": o["order_id"], "date": o["date"], "revenue": _r(o["revenue"]),
                            "channel": o["channel"], "use_case": o["use_case"]})
        g["revenue"] += o["revenue"]
    use_cases = sorted(
        ({"use_case": g["use_case"], "raw": sorted(g["raw"]), "count": len(g["orders"]),
          "revenue": _r(g["revenue"]), "orders": g["orders"]} for g in uc.values()),
        key=lambda g: (g["use_case"] is None, -g["count"]),
    )

    def rnd(d):
        return {k: (_r(v) if isinstance(v, float) else v) for k, v in d.items()}

    totals = {
        "revenue": sum(l["revenue"] for l in out_lines),
        "line_cost": sum(l["line_cost"] or 0 for l in out_lines),
        "freight": sum(l["freight_share"] or 0 for l in out_lines),
        "ad_cost": allocated,
        "profit_before_ads": sum(l["profit_before_ads"] for l in out_lines),
        "profit": sum(l["profit"] for l in out_lines),
        "qty": sum(l["qty"] for l in out_lines),
    }
    totals = {**rnd(totals),
              "lines": len(out_lines), "orders": len(orders),
              "lines_missing_unit_cost": sum("no_unit_cost" in l["flags"] for l in out_lines),
              "orders_missing_freight": sum("no_freight" in o["flags"] for o in orders.values())}
    return {
        "totals": totals,
        "ad_spend": {"total": _r(total_spend), "allocated": _r(allocated),
                     "unallocated": _r(unallocated),
                     "unallocated_rows": [rnd(u) for u in unallocated_rows]},
        "lines": [rnd(l) for l in out_lines],
        "orders": sorted((rnd(o) for o in orders.values()), key=lambda o: o["date"]),
        "ads": platforms,
        "by_product": by_product,
        "use_cases": use_cases,
    }


# ── SQL ──────────────────────────────────────────────────────────────────────
_LINES_SQL = f"""
    SELECT oi.item_id, oi.order_id, oi.product_id, oi.quantity, oi.total_price, oi.unit_cost,
           o.created_at, o.channel, o.use_case, o.frieght, p.name AS product_name,
           a.ad_platform, a.ad_campaign_id, a.ad_adset_id, a.ad_id
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    LEFT JOIN products p ON p.product_id = oi.product_id
    LEFT JOIN order_attribution a ON a.order_id = o.order_id
    WHERE {_SCOPE}
    ORDER BY o.created_at, oi.item_id
"""

_SPEND_SQL = """
    SELECT LOWER(platform) AS platform, campaign_id, ad_id, product_id,
           MAX(campaign_name) AS campaign_name, SUM(spend) AS spend,
           SUM(impressions) AS impressions, SUM(clicks) AS clicks
    FROM ad_spend_daily
    WHERE date BETWEEN :start AND :end
    GROUP BY LOWER(platform), campaign_id, ad_id, product_id
"""


# Ad-attributed orders that did NOT make the Approved rule, with why. Info only:
# their spend is already carried by the paid orders (build_report).
_NOT_PAID_SQL = f"""
    SELECT o.order_id, o.created_at, o.channel, o.total_amount, o.payment_status,
           o.order_status, o.awb_number, LOWER(a.ad_platform) AS ad_platform,
           a.ad_campaign_id, a.ad_id,
           CASE
             WHEN LEFT(UPPER(COALESCE(o.order_status, '')), 3) = 'REJ'
                  AND LOWER(COALESCE(o.payment_status, '')) = 'cancelled' THEN 'Cancelled (no COD / not paid)'
             WHEN LEFT(UPPER(COALESCE(o.order_status, '')), 3) = 'REJ' THEN 'Rejected'
             WHEN LOWER(COALESCE(o.payment_status, '')) = 'cancelled' THEN 'Cancelled (no COD / not paid)'
             WHEN LOWER(COALESCE(o.payment_status, '')) NOT IN ('paid', 'success', 'accepted') THEN 'Payment pending'
             WHEN o.awb_number IS NULL OR TRIM(o.awb_number) = '' THEN 'Paid, not shipped'
             ELSE 'Replacement / under 100'
           END AS reason
    FROM orders o
    JOIN order_attribution a ON a.order_id = o.order_id
    WHERE {_BASE}
      AND COALESCE(a.ad_platform, '') <> '' AND o.channel <> 'AI_ASSISTANT'
      AND NOT ({_APPROVED})
    ORDER BY o.created_at
"""


def _iso(v):
    return v.isoformat(sep=" ") if isinstance(v, datetime) else v


def run_report(db, start: date, end: date) -> dict:
    p = {"start": start, "end": end, "end_excl": end + timedelta(days=1)}
    lines = [dict(r) for r in db.execute(text(_LINES_SQL), p).mappings()]
    for ln in lines:
        ln["created_at"] = _iso(ln["created_at"])
    spend = [dict(r) for r in db.execute(text(_SPEND_SQL), p).mappings()]
    names = dict(db.execute(text("SELECT product_id, name FROM products")).fetchall())
    report = build_report(lines, spend, names)
    # Cross-check: order-header revenue for the same scope.
    report["totals"]["orders_total_amount"] = float(db.execute(
        text(f"SELECT COALESCE(SUM(o.total_amount), 0) FROM orders o WHERE {_SCOPE}"), p
    ).scalar())
    np_rows = [dict(r) for r in db.execute(text(_NOT_PAID_SQL), p).mappings()]
    by_reason = defaultdict(lambda: {"orders": 0, "amount": 0.0})
    for r in np_rows:
        r["created_at"] = _iso(r["created_at"])
        r["total_amount"] = float(r["total_amount"] or 0)
        g = by_reason[(r["ad_platform"], r["reason"])]
        g["orders"] += 1
        g["amount"] += r["total_amount"]
    report["not_paid"] = {
        "orders": np_rows,
        "by_reason": [{"platform": k[0], "reason": k[1], "orders": v["orders"], "amount": _r(v["amount"])}
                      for k, v in sorted(by_reason.items())],
    }
    report["range"] = {"start": start.isoformat(), "end": end.isoformat()}
    return report


# ── routes ───────────────────────────────────────────────────────────────────
@router.get("/report")
def report(start: date, end: date, _=Depends(require_profit)):
    if end < start:
        raise HTTPException(status_code=400, detail="end is before start")
    db = SessionLocal()
    try:
        return run_report(db, start, end)
    finally:
        db.close()


@router.get("/products")
def products(_=Depends(require_profit)):
    db = SessionLocal()
    try:
        ensure_schema(db)
        rows = db.execute(text("""
            SELECT p.product_id, p.name, p.purchase_price,
                   MIN(COALESCE(NULLIF(pc.price, 0), NULLIF(pc.original_price, 0))) AS price_min,
                   MAX(COALESCE(NULLIF(pc.price, 0), NULLIF(pc.original_price, 0))) AS price_max,
                   (SELECT MAX(l.updated_at) FROM purchase_price_log l
                     WHERE l.product_id = p.product_id) AS purchase_updated_at
            FROM products p
            LEFT JOIN product_colors pc ON pc.product_id = p.product_id
            GROUP BY p.product_id, p.name, p.purchase_price
            ORDER BY p.name
        """)).mappings().all()
        return [{**r, "purchase_updated_at": _iso(r["purchase_updated_at"])} for r in rows]
    finally:
        db.close()


class PriceIn(BaseModel):
    purchase_price: Optional[float] = Field(None, ge=0)


@router.put("/products/{product_id}")
def save_purchase_price(product_id: int, body: PriceIn, user=Depends(require_profit)):
    db = SessionLocal()
    try:
        ensure_schema(db)
        n = db.execute(text("UPDATE products SET purchase_price = :v WHERE product_id = :id"),
                       {"v": body.purchase_price, "id": product_id}).rowcount
        if not n and not db.execute(text("SELECT 1 FROM products WHERE product_id = :id"),
                                    {"id": product_id}).first():
            db.rollback()
            raise HTTPException(status_code=404, detail="Product not found")
        db.execute(text("""INSERT INTO purchase_price_log (product_id, purchase_price, updated_by, updated_at)
                           VALUES (:id, :v, :by, NOW())"""),
                   {"id": product_id, "v": body.purchase_price,
                    "by": user.get("email") or user.get("sub")})
        db.commit()
        frozen = freeze_unit_costs(db, product_id) if body.purchase_price is not None else 0
        return {"ok": True, "frozen_lines": frozen}
    finally:
        db.close()


class UnitCostIn(BaseModel):
    unit_cost: Optional[float] = Field(None, ge=0)


@router.put("/items/{item_id}/unit-cost")
def save_unit_cost(item_id: int, body: UnitCostIn, _=Depends(require_profit)):
    db = SessionLocal()
    try:
        n = db.execute(text("UPDATE order_items SET unit_cost = :v WHERE item_id = :id"),
                       {"v": body.unit_cost, "id": item_id}).rowcount
        db.commit()
        if not n and not db.execute(text("SELECT 1 FROM order_items WHERE item_id = :id"),
                                    {"id": item_id}).first():
            raise HTTPException(status_code=404, detail="Order line not found")
        return {"ok": True}
    finally:
        db.close()


# ── nightly freeze ───────────────────────────────────────────────────────────
async def _loop() -> None:
    while True:
        now = datetime.now()
        run_at = now.replace(hour=FREEZE_HOUR, minute=0, second=0, microsecond=0)
        if run_at <= now:
            run_at += timedelta(days=1)
        await asyncio.sleep((run_at - now).total_seconds())
        db = SessionLocal()
        try:
            logger.warning("profit: nightly unit_cost freeze set %s lines", freeze_unit_costs(db))
        except Exception:
            logger.exception("profit: nightly unit_cost freeze failed")
        finally:
            db.close()


def start_unit_cost_freezer() -> None:
    """Started in every gunicorn worker; the UPDATE only touches NULL rows, so a
    second worker running it finds nothing to do."""
    global _TASK
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop())
