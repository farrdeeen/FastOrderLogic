"""
routes/dashboard.py
───────────────────
Dashboard API — metrics for the AI sales agent.

GET  /dashboard/stats          — all KPI metrics in one call
GET  /dashboard/ai-failures    — recent messages where AI failed or got no reply
"""

import os
import json
import logging
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, text

from database import SessionLocal
from auth.clerk_auth import get_current_user as require_user, require_feature

logger = logging.getLogger(__name__)

# Super-admin-only surfaces. Admins keep the Dashboard page but not these.
require_ai_failures = require_feature("ai-failures")
require_invoice_pending = require_feature("invoice-pending")
require_stock_recon = require_feature("stock-recon")

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


_PAID_SQL = "('paid','success','accepted')"
_CHANNEL_CASE = (
    "CASE WHEN LOWER(channel)='ai_assistant' THEN 'AI Assistant' "
    "WHEN LOWER(channel)='offline' THEN 'Offline' "
    "WHEN LOWER(channel)='wix' THEN 'Wix' "
    "WHEN LOWER(channel) IN ('mtm-store','online','website') THEN 'mTm Store' "
    "ELSE 'Other' END"
)


@router.get("/analytics")
def analytics(days: int = 30, _=Depends(require_user)):
    """Sales-by-channel, conversion funnel, query/reply time-series, disqualified
    leads, and total AI cost — one call for the dashboard analytics section."""
    db = SessionLocal()
    try:
        def rows(sql, **p):
            return db.execute(text(sql), {"days": days, **p}).mappings().all()

        sales = [
            {"channel": r["ch"], "orders": r["orders"], "paid": r["paid"],
             "revenue": r["revenue"], "gross": r["gross"]}
            for r in rows(
                f"SELECT {_CHANNEL_CASE} AS ch, COUNT(*) AS orders, "
                f"SUM(LOWER(payment_status) IN {_PAID_SQL}) AS paid, "
                f"SUM(CASE WHEN LOWER(payment_status) IN {_PAID_SQL} THEN total_amount ELSE 0 END) AS revenue, "
                "SUM(total_amount) AS gross "
                "FROM orders WHERE created_at >= NOW() - INTERVAL :days DAY "
                "GROUP BY ch ORDER BY orders DESC"
            )
        ]
        conv = dict(rows(
            "SELECT COUNT(DISTINCT cs.id) AS sessions, "
            "COUNT(DISTINCT CASE WHEN cm.message LIKE '%[ai_order_json]%' THEN cs.id END) AS ordered "
            "FROM chat_sessions cs LEFT JOIN chat_messages cm ON cm.session_id = cs.id "
            "WHERE cs.created_at >= NOW() - INTERVAL :days DAY"
        )[0])
        series = [dict(r) for r in rows(
            "SELECT DATE(timestamp) AS d, SUM(sender='user') AS user_msgs, "
            "SUM(sender='ai') AS ai_msgs FROM chat_messages "
            "WHERE timestamp >= NOW() - INTERVAL 14 DAY GROUP BY DATE(timestamp) ORDER BY d"
        )]
        leads = dict(rows(
            "SELECT SUM(meta LIKE '%service_escalation%') AS escalations, "
            "SUM(meta LIKE '%ai_failure%') AS failures "
            "FROM chat_messages WHERE timestamp >= NOW() - INTERVAL :days DAY"
        )[0])
        cost = dict(rows(
            "SELECT COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.ai_cost') AS DECIMAL(14,6))),0) AS cost, "
            "COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.prompt_tokens') AS UNSIGNED)),0) AS ptok, "
            "COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.completion_tokens') AS UNSIGNED)),0) AS ctok "
            "FROM chat_messages WHERE meta LIKE '%ai_cost%'"
        )[0])

        sessions = int(conv.get("sessions") or 0)
        ordered = int(conv.get("ordered") or 0)
        for s in sales:
            for k in ("orders", "paid", "revenue", "gross"):
                s[k] = float(s.get(k) or 0)
        return {
            "days": days,
            "sales_by_channel": sales,
            "conversion": {
                "sessions": sessions, "ordered": ordered,
                "rate": round(ordered / sessions * 100, 1) if sessions else 0.0,
            },
            "timeseries": [
                {"date": str(r["d"]), "user_msgs": int(r["user_msgs"] or 0), "ai_msgs": int(r["ai_msgs"] or 0)}
                for r in series
            ],
            "leads": {
                "escalations": int(leads.get("escalations") or 0),
                "failures": int(leads.get("failures") or 0),
            },
            "ai_cost": {
                "cost_usd": float(cost.get("cost") or 0),
                "prompt_tokens": int(cost.get("ptok") or 0),
                "completion_tokens": int(cost.get("ctok") or 0),
            },
        }
    except Exception as exc:
        logger.warning("analytics failed: %s", exc)
        return {"days": days, "sales_by_channel": [], "conversion": {}, "timeseries": [],
                "leads": {}, "ai_cost": {}, "error": str(exc)}
    finally:
        db.close()


# ── Sales Overview (merged analytics) ────────────────────────────────────────

# Reusable SQL fragments (no bind params / no LIKE — uses INSTR to dodge %-escaping;
# COLLATE coerces the utf8mb4_bin mobile columns for REGEXP_REPLACE).
_NM = "RIGHT(REGEXP_REPLACE(COALESCE(c.mobile,oc.mobile,'') COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10)"
# Customer key for orders: normalized mobile, but fall back to a per-order id when
# the mobile is blank/unparseable so those orders count as distinct customers
# (instead of all collapsing into one empty-mobile "customer").
_OKEY = f"CASE WHEN {_NM}<>'' THEN {_NM} ELSE CONCAT('o:',o.order_id) END"
_REJECTED = "LEFT(UPPER(COALESCE(o.order_status,'')),3)='REJ'"
# Replacement/exchange orders (invoice_number "Replacement" / "NA-Replacement")
# are logistics artefacts, not fresh sales — excluded from the Total Orders KPI.
_REPLACEMENT = "INSTR(LOWER(o.invoice_number),'replace')>0"

# ── What counts as a CONVERTED order ────────────────────────────────────────
# The invoice number is NOT the test. In this business the lifecycle runs
# packed → paid → SHIPPED (an AWB exists) → FULFILLED (an invoice exists), so
# invoicing happens AFTER the goods leave. Gating conversion on an invoice
# number therefore marked genuinely completed sales as unconverted — most
# visibly offline counter sales that were paid for, serialised and collected but
# never invoiced. An order is converted when it has physically completed:
#
#     paid  +  an AWB (it shipped)  +  every unit serial-numbered  +  not rejected
#
# "self collect" and "porter" are real AWB values (the customer collected, or a
# local rider took it), so only a missing/blank AWB or the "To be assigned"
# placeholder fails the shipped test.
#
# Serials live in `device_transaction` with in_out = 2 — NOT in
# order_details.sr_no (legacy; nothing written to it since 2026-04-27) and NOT in
# the `serial_numbers` table (exists but holds 0 rows). routes/orders.py derives
# its own serial_status from the same place, so the dashboard and the order
# lightbox now agree about which orders are serialised.
_AWB_PRESENT = (
    "{a}.awb_number IS NOT NULL AND TRIM({a}.awb_number) <> '' "
    "AND LOWER(TRIM({a}.awb_number)) <> 'to be assigned'"
)
# Fully serialised: at least one serial, and at least as many as units ordered.
# Matches the 'complete' arm of serial_status in routes/orders.py.
_SERIALS_COMPLETE = "sa.total_serials > 0 AND sa.total_serials >= COALESCE(qa.total_qty, 0)"


def _serial_joins(alias: str = "o") -> str:
    """The two pre-aggregated joins `_converted()` needs, for `alias`.

    Deliberately joins rather than correlating: device_transaction holds 163k
    rows and a correlated COUNT per order row does not finish inside two minutes
    over a 12-month window. Same shape as the aggregate joins in
    routes/orders.py's _ORDER_SELECT_SQL.
    """
    return (
        f" LEFT JOIN (SELECT order_id, COUNT(*) total_serials FROM device_transaction "
        f"WHERE in_out = 2 GROUP BY order_id) sa ON sa.order_id = {alias}.order_id"
        f" LEFT JOIN (SELECT order_id, SUM(quantity) total_qty FROM order_items "
        f"GROUP BY order_id) qa ON qa.order_id = {alias}.order_id"
    )


def _converted(alias: str = "o") -> str:
    """Paid + shipped + fully serialised + not rejected. Requires _serial_joins()."""
    return (
        f"LOWER({alias}.payment_status) IN ('paid','success','accepted') "
        f"AND {_AWB_PRESENT.format(a=alias)} "
        f"AND {_SERIALS_COMPLETE} "
        f"AND LEFT(UPPER(COALESCE({alias}.order_status,'')),3) <> 'REJ'"
    )


# One definition, used by BOTH the Total Orders KPI card and every chart. They
# used to disagree — the card accepted any non-'NA' invoice while the charts
# demanded an mTm one, so the card counted 239 orders over 12 months that the
# chart beneath it did not (proedge, MeTi, 'N/A', Duplicate, Redispatch…).
_FULFILLED = _converted("o")
_APPROVED = _FULFILLED
# "month" = this calendar month to date (1st → now); "last_month" = the whole
# previous calendar month (1st → 1st of this month, exclusive). Both bucket
# day-wise. Their `days` entries are nominal only — the real window comes from
# _period_since/_period_until/_period_window, which anchor on calendar
# boundaries rather than counting back N days. Same for the entries listed in
# _CAL_MONTHS below.
_PERIODS = {"today": (1, "day"), "month": (31, "day"), "last_month": (31, "day"),
            "15d": (15, "day"), "3m": (90, "month"), "6m": (180, "month"), "12m": (365, "month")}

# Periods measured in whole CALENDAR months, current month included — "3 Months"
# is Jun 1 → now when it's August, not "90 days back", which starts mid-May and
# paints a stub bucket for a month it only half covers. The label says months and
# the chart buckets by month, so the window has to be months too.
_CAL_MONTHS = {"3m": 3}

# Sales Overview only counts orders worth more than this (₹). Applied by
# _orders_period() to every order query behind that section. One number, one
# place — change it here and the KPIs, both graphs and the items list move
# together. It is echoed to the UI as `min_order_value` so the page can say
# which orders it is showing rather than quietly dropping them.
_MIN_ORDER_VALUE = 100

# ── Drop-off funnel (Abandoned carts + Razorpay payment-page dropouts) ───────
# Two distinct stages where a buying customer is lost:
#   1. Abandoned cart — a row in `carts` that STILL holds `cart_items`. The store
#      empties a cart when it converts to an order (checked against live data:
#      182 of 414 carts are empty and 168 of those belong to customers who did
#      order), so leftover items are exactly the unconverted ones. Carts whose
#      customer went on to place an order at/after the cart's last activity are
#      excluded — that is a converted cart with stale leftovers, not a loss.
#   2. Payment dropout — NOT derived from our tables: it comes from the Razorpay
#      API (services/razorpay_dropoffs.py), which is the only source that knows
#      who actually reached the payment screen and did not finish.
# The KPI count and the click-through list are built from the same query/call, so
# the number on the card always matches the list behind it.


# Midnight on the 1st of the current month. Deliberately interval arithmetic and
# not DATE_FORMAT(...,'%Y-%m-01'): these strings are interpolated into queries
# that also bind parameters, and a literal '%' breaks pymysql's format paramstyle.
_THIS_MONTH_START = "(CURDATE() - INTERVAL (DAY(CURDATE()) - 1) DAY)"
_LAST_MONTH_START = f"({_THIS_MONTH_START} - INTERVAL 1 MONTH)"


def _month_start_back(when: datetime, months: int) -> datetime:
    """Midnight on the 1st of the calendar month `months` before `when`'s month.
    The Python twin of `_THIS_MONTH_START - INTERVAL n MONTH`."""
    total = when.year * 12 + (when.month - 1) - months
    return datetime(total // 12, total % 12 + 1, 1)


def _period_since(period: str) -> str:
    """SQL expression for the start of `period` — "today" means since midnight,
    "month" the 1st of this month, "last_month" the 1st of the previous one,
    and a _CAL_MONTHS period the 1st of the month N-1 months back."""
    days, _ = _PERIODS.get(period, _PERIODS["15d"])
    if period == "today":
        return "CURDATE()"
    if period == "month":
        return _THIS_MONTH_START
    if period == "last_month":
        return _LAST_MONTH_START
    if period in _CAL_MONTHS:
        # N months INCLUDING the current one → step back N-1 month starts.
        return f"({_THIS_MONTH_START} - INTERVAL {_CAL_MONTHS[period] - 1} MONTH)"
    return f"NOW() - INTERVAL {days} DAY"


def _period_until(period: str) -> str:
    """Exclusive end of `period`, or "" when it runs up to now. Only closed
    periods (last month) have one — everything else ends at the present."""
    return _THIS_MONTH_START if period == "last_month" else ""


def _period_clause(period: str, col: str) -> str:
    """`col >= start [AND col < end]` — the whole date filter for a period.

    Use this rather than `col >= _period_since(...)`: a closed period like last
    month needs the upper bound too, or it silently spills into today.
    """
    until = _period_until(period)
    clause = f"{col} >= {_period_since(period)}"
    return f"{clause} AND {col} < {until}" if until else clause


def _orders_period(
    period: str,
    col: str = "created_at",
    amt: str = "total_amount",
    rejected: str = "LEFT(UPPER(COALESCE(order_status,'')),3)='REJ'",
) -> str:
    """`_period_clause` + the order-value floor, with rejected orders exempt.

    EVERY order-derived count, chart and revenue figure in /sales-overview goes
    through this, so the KPI cards, the two graphs and the items list can never
    disagree about which orders exist. A NULL total_amount fails `> N` and drops
    out, which is what we want — an order with no value is not a >₹100 order.

    Rejected orders are kept whatever their value: rejecting an offline order now
    zeroes it (see routes/orders.py), and without this exemption those orders
    would fall through the floor and vanish — taking the KPI's own "Rejected"
    count down with them. A rejected order is work that happened; it belongs in
    the received total as unconverted, not deleted from the page.
    """
    return (
        f"{_period_clause(period, col)} "
        f"AND ({amt} > {_MIN_ORDER_VALUE} OR {rejected})"
    )


def _period_window(period: str) -> tuple[int, int]:
    """The same window as `_period_clause`, as unix seconds — for the Razorpay API."""
    now = datetime.now()
    month_start = datetime.combine(now.date().replace(day=1), datetime.min.time())
    if period == "today":
        start = datetime.combine(now.date(), datetime.min.time())
    elif period == "month":
        start = month_start
    elif period == "last_month":
        # A day back from the 1st lands in the previous month; snap that to its
        # own 1st. Closed window: it ends where this month begins, not at `now`.
        prev = (month_start - timedelta(days=1)).replace(day=1)
        return int(prev.timestamp()), int(month_start.timestamp())
    elif period in _CAL_MONTHS:
        start = _month_start_back(now, _CAL_MONTHS[period] - 1)
    else:
        days, _ = _PERIODS.get(period, _PERIODS["15d"])
        start = now - timedelta(days=days)
    return int(start.timestamp()), int(now.timestamp())


def _razorpay_dropout_rows(db, period: str) -> tuple[list, dict]:
    """Razorpay attempts that dropped off, minus any order our own DB already
    shows as paid — Razorpay never sees a UPI-QR/UTR payment, so a customer who
    failed on the payment page and then paid us directly is not a dropout.

    Returns (rows, raw) so the KPI count and the click-through list are always
    built from the same filtered set.
    """
    from services.razorpay_dropoffs import fetch_dropouts
    raw = fetch_dropouts(*_period_window(period))
    if not raw.get("available"):
        return [], raw

    rows = raw["rows"]
    ids = [r["order_id"] for r in rows if r["order_id"]]
    paid: set = set()
    if ids:
        paid = {
            row[0] for row in db.execute(
                text("SELECT order_id FROM orders WHERE order_id IN :ids "
                     "AND LOWER(COALESCE(payment_status,'')) IN ('paid','success','accepted')")
                .bindparams(bindparam("ids", expanding=True)),
                {"ids": ids},
            ).fetchall()
        }
    return [r for r in rows if r["order_id"] not in paid], raw


def _abandoned_cart_cte(period: str) -> str:
    """Carts that still hold items and never turned into an order.

    Only the cart's own activity is period-bounded; the NOT EXISTS stays open-
    ended on purpose, so a cart from last month that converted this month is
    still excluded — it was never abandoned.
    """
    return f"""
        WITH ab AS (
          SELECT c.cart_id, c.customer_id,
                 COALESCE(c.updated_at, c.created_at) cart_at,
                 c.total_cart_price,
                 COUNT(ci.item_id) item_lines
          FROM carts c
          JOIN cart_items ci ON ci.cart_id = c.cart_id
          WHERE {_period_clause(period, "COALESCE(c.updated_at, c.created_at)")}
            AND NOT EXISTS (
              SELECT 1 FROM orders o
              WHERE o.customer_id = c.customer_id
                AND o.created_at >= COALESCE(c.updated_at, c.created_at)
            )
          GROUP BY c.cart_id, c.customer_id, cart_at, c.total_cart_price
        )
    """


_fx_cache = {"rate": None, "ts": 0.0}


def _usd_inr() -> float:
    """USD→INR, refreshed weekly from a free API; env USD_INR_RATE always wins."""
    env = os.getenv("USD_INR_RATE")
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    import time
    if _fx_cache["rate"] and (time.time() - _fx_cache["ts"] < 7 * 86400):
        return _fx_cache["rate"]
    try:
        import httpx
        r = httpx.get("https://open.er-api.com/v6/latest/USD", timeout=10)
        rate = float(((r.json() or {}).get("rates") or {}).get("INR") or 0)
        if rate > 0:
            _fx_cache.update(rate=rate, ts=time.time())
            return rate
    except Exception as exc:
        logger.warning("usd_inr fetch failed: %s", exc)
    return _fx_cache["rate"] or 84.0


@router.get("/sales-overview")
def sales_overview(period: str = "15d", user=Depends(require_user)):
    # Historical ranges are super-admin only; admins get "today" and nothing else.
    if period != "today" and not (
        user.get("fol_is_super_admin")
        or "dashboard:history" in (user.get("fol_features") or [])
    ):
        raise HTTPException(status_code=403, detail="Super admin access required")
    days, bucket = _PERIODS.get(period, _PERIODS["15d"])
    now = datetime.now()
    if period == "month":
        days = now.day  # month-to-date: report the days actually covered
    elif period == "last_month":
        days = (now.replace(day=1) - timedelta(days=1)).day  # length of that month
    elif period in _CAL_MONTHS:
        # Whole months back + this month to date, so the count is not a constant.
        days = (now.date() - _month_start_back(now, _CAL_MONTHS[period] - 1).date()).days + 1
    # Every date filter below goes through _period_clause: "today" from midnight,
    # "month"/"last_month"/"3m" on calendar boundaries (last month closed at both
    # ends), the rest from N days ago.
    db = SessionLocal()
    try:
        om_cte = (
            f"WITH om AS (SELECT o.order_id, o.created_at, o.total_amount, o.channel, "
            f"CASE WHEN {_APPROVED} THEN 1 ELSE 0 END approved, "
            f"CASE WHEN {_FULFILLED} THEN 1 ELSE 0 END fulfilled, "
            f"CASE WHEN {_REJECTED} THEN 1 ELSE 0 END rejected, "
            f"CASE WHEN {_REPLACEMENT} THEN 1 ELSE 0 END replacement, {_OKEY} mob "
            f"FROM orders o LEFT JOIN customer c ON c.customer_id=o.customer_id "
            f"LEFT JOIN offline_customer oc ON oc.customer_id=o.offline_customer_id"
            f"{_serial_joins('o')}), "
            # Lifetime CONVERTED orders per customer (all-time, never period-scoped):
            # paid + shipped + fully serialised. A customer only becomes "repeat"
            # once they have 2+ of those — placing (or abandoning) more orders that
            # never shipped no longer promotes anyone. Replacements are excluded
            # belt-and-braces; they are ₹0 and drop under the value floor anyway.
            f"life AS (SELECT mob, SUM(CASE WHEN fulfilled=1 AND replacement=0 THEN 1 ELSE 0 END) cnt "
            f"FROM om WHERE mob<>'' GROUP BY mob), "
            # 0 (not 1) is the right default: a blank-mobile order gets a synthetic
            # key that never joins `life`, and it has no fulfilled history to claim.
            # The value floor lands HERE, on the period slice — not on `om`/`life`.
            # New-vs-repeat is a fact about the customer's whole history; a buyer
            # with three paid ₹60 orders has still bought from us three times.
            f"p AS (SELECT om.*, COALESCE(life.cnt,0) life FROM om LEFT JOIN life ON life.mob=om.mob "
            # `om` already carries the rejected flag as 0/1, so the floor's
            # exemption reads it rather than re-deriving it from order_status.
            f"WHERE {_orders_period(period, 'om.created_at', 'om.total_amount', 'om.rejected=1')})"
        )
        # Total excludes replacement/exchange orders. Approved/Rejected/Pending are
        # mutually exclusive and exhaustive over that non-replacement set so their
        # percentages always sum to 100%: paid+valid-invoice → Approved (a paid
        # order counts as approved even if order_status still says REJ — matches the
        # "unreject once paid" rule); else order_status REJ → Rejected; else (no/
        # invalid invoice, unpaid) → Pending.
        kpi = dict(db.execute(text(om_cte + """
            SELECT SUM(CASE WHEN replacement=0 THEN 1 ELSE 0 END) total,
              SUM(CASE WHEN replacement=0 AND approved=1 THEN 1 ELSE 0 END) approved,
              SUM(CASE WHEN replacement=0 AND approved=0 AND rejected=1 THEN 1 ELSE 0 END) rejected,
              SUM(CASE WHEN replacement=0 AND approved=0 AND rejected=0 THEN 1 ELSE 0 END) pending,
              -- New = 0 or 1 lifetime fulfilled order, Repeat = 2+. `<=1` (not `=1`)
              -- keeps the two halves exhaustive now that `life` counts only
              -- fulfilled orders: a customer whose orders were never paid sits at 0
              -- and is still New, not uncounted.
              COUNT(DISTINCT CASE WHEN life<=1 THEN mob END) new_cust,
              COUNT(DISTINCT CASE WHEN life>=2 THEN mob END) repeat_cust,
              COUNT(DISTINCT CASE WHEN life<=1 AND approved=1 THEN mob END) new_appr,
              COUNT(DISTINCT CASE WHEN life>=2 AND approved=1 THEN mob END) repeat_appr,
              -- Order counts (not customer counts) per segment — the merged
              -- Customers KPI shows orders + their approval rate.
              SUM(CASE WHEN replacement=0 AND life<=1 THEN 1 ELSE 0 END) new_ord,
              SUM(CASE WHEN replacement=0 AND life>=2 THEN 1 ELSE 0 END) repeat_ord,
              SUM(CASE WHEN replacement=0 AND life<=1 AND approved=1 THEN 1 ELSE 0 END) new_ord_appr,
              SUM(CASE WHEN replacement=0 AND life>=2 AND approved=1 THEN 1 ELSE 0 END) repeat_ord_appr
            FROM p""")).mappings().first())

        bucket_expr = "DATE(p.created_at)" if bucket == "day" else "DATE_FORMAT(p.created_at,'%Y-%m')"
        ts = db.execute(text(om_cte + f"""
            SELECT {bucket_expr} bucket, COUNT(*) total, SUM(fulfilled) approved,
              SUM(CASE WHEN life<=1 THEN 1 ELSE 0 END) new_orders,
              SUM(CASE WHEN life>=2 THEN 1 ELSE 0 END) repeat_orders
            FROM p GROUP BY bucket ORDER BY bucket""")).mappings().all()

        ch_case = (
            "CASE WHEN LOWER(channel)='ai_assistant' THEN 'AI Assistant' "
            "WHEN LOWER(channel)='offline' THEN 'Offline' WHEN LOWER(channel)='wix' THEN 'Wix' "
            "WHEN LOWER(channel) IN ('mtm-store','online','website') THEN 'mTm Store' ELSE 'Other' END"
        )
        # Revenue is the money on CONVERTED orders — same test as the bars above
        # them, so the revenue line and the conversion % can never tell different
        # stories. An order that never shipped contributes nothing.
        rev = f"SUM(CASE WHEN {_converted('o')} THEN o.total_amount ELSE 0 END)"
        # The Sales-by-Channel graph splits every channel bar the same way the Total
        # Orders chart does: full height = orders RECEIVED, solid part = CONVERTED
        # (paid + shipped + fully serialised), and the conversion % on top =
        # converted ÷ received.
        fulfilled = _converted("o")
        chan = db.execute(text(
            f"SELECT {ch_case} ch, COUNT(*) received, "
            f"SUM(CASE WHEN {fulfilled} THEN 1 ELSE 0 END) orders, {rev} revenue "
            f"FROM orders o{_serial_joins('o')} "
            f"WHERE {_orders_period(period, 'o.created_at', 'o.total_amount', _REJECTED)} "
            f"GROUP BY ch ORDER BY orders DESC"
        )).mappings().all()

        # Channel counts with no CONVERTED filter (the value floor still applies,
        # like everywhere else) — feeds the Total Orders KPI distribution only. No
        # serial joins here: it counts every received order, converted or not.
        chan_kpi = db.execute(text(
            f"SELECT {ch_case} ch, COUNT(*) orders "
            f"FROM orders WHERE {_orders_period(period)} GROUP BY ch ORDER BY orders DESC"
        )).mappings().all()

        # Items ordered in the window — product name + total qty + #orders it appears
        # in, each also split out for CONVERTED orders only (paid + shipped + fully
        # serialised — the same rule as the charts). The lightbox shows ordered vs
        # paid side by side, so "50 ordered, 8 paid" is readable at a glance. Feeds
        # the "Items Ordered" KPI (top 5 on the card, full list in its lightbox).
        # Excludes the Offline channel (COALESCE keeps NULL/other channels in).
        # Capped at 500 rows so the payload stays lean on 12-month views.
        items_ordered = db.execute(text(
            f"SELECT COALESCE(p.name,'Item') name, "
            f"SUM(oi.quantity) qty, COUNT(DISTINCT oi.order_id) orders, "
            f"SUM(CASE WHEN {_FULFILLED} THEN oi.quantity ELSE 0 END) qty_paid, "
            f"COUNT(DISTINCT CASE WHEN {_FULFILLED} THEN oi.order_id END) orders_paid "
            f"FROM order_items oi JOIN orders o ON o.order_id=oi.order_id "
            f"LEFT JOIN products p ON p.product_id=oi.product_id{_serial_joins('o')} "
            f"WHERE {_orders_period(period, 'o.created_at', 'o.total_amount', _REJECTED)} "
            f"AND COALESCE(LOWER(o.channel),'') <> 'offline' "
            f"GROUP BY p.name ORDER BY qty DESC, orders DESC LIMIT 500"
        )).mappings().all()

        # Per-bucket per-channel series for the grouped bar chart (day or month).
        ch_bucket = "DATE(o.created_at)" if bucket == "day" else "DATE_FORMAT(o.created_at,'%Y-%m')"
        crows = db.execute(text(
            # `conv`, not `o` — `o` is now the table alias and reusing it as a
            # column label makes the statement ambiguous to read (and to grep).
            f"SELECT {ch_bucket} b, {ch_case} ch, COUNT(*) recv, "
            f"SUM(CASE WHEN {fulfilled} THEN 1 ELSE 0 END) conv, {rev} r "
            f"FROM orders o{_serial_joins('o')} "
            f"WHERE {_orders_period(period, 'o.created_at', 'o.total_amount', _REJECTED)} "
            f"GROUP BY b, ch ORDER BY b"
        )).mappings().all()
        CH_ORDER = ["Wix", "mTm Store", "AI Assistant", "Offline"]
        smap: dict = {}
        for r in crows:
            b = str(r["b"])
            smap.setdefault(b, {})[r["ch"]] = {"orders": int(r["conv"] or 0), "revenue": float(r["r"] or 0),
                                               "received": int(r["recv"] or 0)}
        channel_series = [
            {"bucket": b, "ch": {c: smap[b].get(c, {"orders": 0, "revenue": 0, "received": 0}) for c in CH_ORDER}}
            for b in sorted(smap)
        ]

        leads = dict(db.execute(text(
            f"WITH sess AS (SELECT cs.id, cs.is_human, cs.last_message_at, "
            f"RIGHT(REGEXP_REPLACE(cs.phone_number COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10) mob, "
            f"(SELECT COUNT(*) FROM chat_messages m WHERE m.session_id=cs.id AND m.sender='user') uc, "
            f"(SELECT m2.sender FROM chat_messages m2 WHERE m2.session_id=cs.id ORDER BY m2.timestamp DESC LIMIT 1) last_s, "
            f"(SELECT MAX(INSTR(m3.meta,'service_escalation')>0) FROM chat_messages m3 WHERE m3.session_id=cs.id) esc "
            # Count chats by ACTIVITY in the window, not creation date — matches the
            # chat box, which lists by COALESCE(last_message_at, created_at). A chat
            # started earlier but messaged again today is a lead we handled today.
            f"FROM chat_sessions cs WHERE {_period_clause(period, 'COALESCE(cs.last_message_at, cs.created_at)')}), "
            # Lifetime chat-session count per phone (all-time, no date filter) — repeat
            # means "has chatted with us before", not "has ordered before".
            f"life AS (SELECT RIGHT(REGEXP_REPLACE(phone_number COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10) mob, "
            f"COUNT(*) cnt FROM chat_sessions GROUP BY mob) "
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN uc>=1 AND last_s IN ('ai','system') AND last_message_at < NOW()-INTERVAL 1 DAY THEN 1 ELSE 0 END) no_response, "
            "SUM(CASE WHEN COALESCE(l.cnt,0)>=2 THEN 1 ELSE 0 END) repeat_sess, "
            "SUM(CASE WHEN COALESCE(l.cnt,0)<2 THEN 1 ELSE 0 END) new_sess, "
            "SUM(CASE WHEN sess.is_human=1 OR sess.esc=1 THEN 1 ELSE 0 END) escalated "
            "FROM sess LEFT JOIN life l ON l.mob=sess.mob"
        )).mappings().first())

        # Chats that had activity TODAY — deliberately not period-scoped, so the
        # Leads card can always show "today" next to the filtered total.
        leads_today = db.execute(text(
            "SELECT COUNT(*) FROM chat_sessions "
            "WHERE COALESCE(last_message_at, created_at) >= CURDATE()"
        )).scalar() or 0

        # Drop-off funnel counts — same query/API call the click-through lists
        # use, so the card number and the list length can never disagree.
        try:
            abandoned_carts = db.execute(text(
                _abandoned_cart_cte(period) + " SELECT COUNT(*) FROM ab"
            )).scalar() or 0
        except Exception as exc:
            # Never let the funnel take the whole overview down with it.
            logger.warning("sales_overview abandoned carts failed: %s", exc)
            abandoned_carts = 0

        # Razorpay is deliberately NOT called here. It is an external API behind a
        # multi-page walk, and blocking the whole overview on it made every KPI on
        # the page wait for a third party. The Drop-offs card asks
        # /dropoffs/payment-dropouts for this number on its own, so a slow or down
        # Razorpay now costs one card instead of the entire dashboard.

        spend = dict(db.execute(text(
            "SELECT COALESCE(SUM(CAST(JSON_EXTRACT(meta,'$.ai_cost') AS DECIMAL(14,6))),0) cost "
            f"FROM chat_messages WHERE INSTR(meta,'ai_cost')>0 AND {_period_clause(period, 'timestamp')}"
        )).mappings().first())

        # Total customer base (all-time, not period-scoped) — dedup online (`customer`)
        # and offline (`offline_customer`) rows by normalized mobile, so someone who
        # exists in both tables is counted once. No-mobile rows fall back to a
        # table-prefixed synthetic key so they still count as distinct customers.
        cust_total = dict(db.execute(text(
            "WITH allc AS ("
            "SELECT customer_id, RIGHT(REGEXP_REPLACE(COALESCE(mobile,'') COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10) mob, 'c' src FROM customer "
            "UNION ALL "
            "SELECT customer_id, RIGHT(REGEXP_REPLACE(COALESCE(mobile,'') COLLATE utf8mb4_0900_ai_ci,'[^0-9]',''),10) mob, 'o' src FROM offline_customer"
            ") SELECT COUNT(DISTINCT CASE WHEN mob<>'' THEN mob ELSE CONCAT(src,':',customer_id) END) total FROM allc"
        )).mappings().first())

        fx = _usd_inr()
        bal = _openrouter_balance()  # cached; see _BAL_TTL
        spent_usd = float(spend.get("cost") or 0)

        def g(d, k):
            return int(d.get(k) or 0)
        return {
            "period": period, "days": days, "bucket": bucket, "fx_usd_inr": round(fx, 2),
            "min_order_value": _MIN_ORDER_VALUE,
            "ai": {
                "balance_usd": bal.get("balance_usd"), "balance_inr": round((bal.get("balance_usd") or 0) * fx, 0) if bal.get("available") else None,
                "spent_usd": round(spent_usd, 4), "spent_inr": round(spent_usd * fx, 0), "available": bal.get("available", False),
            },
            "customers": {"total": g(cust_total, "total")},
            "orders": {"total": g(kpi, "total"), "approved": g(kpi, "approved"),
                       "rejected": g(kpi, "rejected"), "pending": g(kpi, "pending")},
            "new_customers": {"placed": g(kpi, "new_cust"), "approved": g(kpi, "new_appr"),
                              "orders": g(kpi, "new_ord"), "orders_approved": g(kpi, "new_ord_appr")},
            "repeat_customers": {"placed": g(kpi, "repeat_cust"), "approved": g(kpi, "repeat_appr"),
                                 "orders": g(kpi, "repeat_ord"), "orders_approved": g(kpi, "repeat_ord_appr")},
            "leads": {"total": g(leads, "total"), "no_response": g(leads, "no_response"),
                      "new": g(leads, "new_sess"), "repeat": g(leads, "repeat_sess"),
                      "escalated": g(leads, "escalated"), "today": int(leads_today or 0)},
            "dropoffs": {
                "abandoned_carts": int(abandoned_carts or 0),
                # No payment_dropouts key on purpose — the card fetches it from
                # /dropoffs/payment-dropouts so this response never waits on
                # Razorpay. Until that lands the card shows a loading dash.
            },
            "channels": [{"channel": r["ch"], "orders": int(r["orders"] or 0), "received": int(r["received"] or 0),
                          "revenue": float(r["revenue"] or 0)} for r in chan],
            "channels_kpi": [{"channel": r["ch"], "orders": int(r["orders"] or 0)} for r in chan_kpi],
            "items_ordered": [{"name": r["name"], "qty": int(r["qty"] or 0), "orders": int(r["orders"] or 0),
                               "qty_paid": int(r["qty_paid"] or 0), "orders_paid": int(r["orders_paid"] or 0)}
                              for r in items_ordered],
            "channel_series": channel_series,
            "timeseries": [{"bucket": str(r["bucket"]), "total": int(r["total"] or 0), "approved": int(r["approved"] or 0),
                            "new_orders": int(r["new_orders"] or 0), "repeat_orders": int(r["repeat_orders"] or 0)} for r in ts],
        }
    except Exception as exc:
        logger.warning("sales_overview failed: %s", exc)
        return {"period": period, "error": str(exc), "orders": {}, "new_customers": {}, "repeat_customers": {},
                "leads": {}, "dropoffs": {}, "channels": [], "items_ordered": [], "timeseries": [],
                "ai": {}, "customers": {}}
    finally:
        db.close()


def _guard_period(period: str, user: dict) -> str:
    """Same rule as sales_overview — history is super-admin only."""
    if period not in _PERIODS:
        period = "15d"
    if period != "today" and not (
        user.get("fol_is_super_admin")
        or "dashboard:history" in (user.get("fol_features") or [])
    ):
        raise HTTPException(status_code=403, detail="Super admin access required")
    return period


@router.get("/dropoffs/abandoned-carts")
def dropoff_abandoned_carts(period: str = "15d", limit: int = 200, user=Depends(require_user)):
    """Carts that still hold items and never became an order — the customer (when
    the store has one) plus what was sitting in the cart. Guest/incomplete
    customer rows are common here, so a cart with no name or mobile still lists
    its items; that is the whole point of the list."""
    period = _guard_period(period, user)
    limit = max(1, min(int(limit or 200), 500))
    db = SessionLocal()
    try:
        rows = db.execute(text(
            _abandoned_cart_cte(period) + """
            SELECT ab.cart_id, ab.customer_id, ab.cart_at, ab.total_cart_price,
                   NULLIF(TRIM(cu.name),'') cust_name,
                   NULLIF(TRIM(cu.mobile),'') cust_mobile,
                   NULLIF(TRIM(cu.email),'') cust_email
            FROM ab LEFT JOIN customer cu ON cu.customer_id = ab.customer_id
            ORDER BY ab.cart_at DESC LIMIT :lim"""
        ), {"lim": limit}).mappings().all()

        carts = [{
            "cart_id": int(r["cart_id"]),
            "customer_id": int(r["customer_id"]) if r["customer_id"] is not None else None,
            "customer_name": r["cust_name"] or "",
            "phone": r["cust_mobile"] or "",
            "email": r["cust_email"] or "",
            "amount": float(r["total_cart_price"] or 0),
            "last_activity": _to_iso(r["cart_at"]),
            "items": [],
        } for r in rows]
        by_cart = {c["cart_id"]: c for c in carts}

        if by_cart:
            # Model/colour are optional on a cart line — fold them into the label
            # only when present so a plain product doesn't read "Product · ·".
            for r in db.execute(text("""
                SELECT ci.cart_id, COALESCE(p.name,'Item') name, COALESCE(p.sku_id,'') sku_id,
                       pm.name model_name, pc.name color_name,
                       SUM(ci.quantity) qty, SUM(ci.total_item_price) amount
                FROM cart_items ci
                LEFT JOIN products p ON p.product_id = ci.product_id
                LEFT JOIN product_models pm ON pm.model_id = ci.model_id
                LEFT JOIN product_colors pc ON pc.color_id = ci.color_id
                WHERE ci.cart_id IN :ids
                GROUP BY ci.cart_id, name, sku_id, model_name, color_name
                ORDER BY ci.cart_id
            """).bindparams(bindparam("ids", expanding=True)),
                {"ids": list(by_cart)}).mappings().all():
                cart = by_cart.get(int(r["cart_id"]))
                if not cart:
                    continue
                variant = " · ".join(
                    v for v in (r["model_name"], r["color_name"])
                    if v and str(v).strip() and str(v).strip().upper() != "DEFAULT"
                )
                cart["items"].append({
                    "name": f"{r['name']} ({variant})" if variant else r["name"],
                    "sku_id": r["sku_id"],
                    "qty": int(r["qty"] or 0),
                    "amount": float(r["amount"] or 0),
                })

        return {"period": period, "count": len(carts), "carts": carts}
    except Exception as exc:
        logger.warning("dropoff_abandoned_carts failed: %s", exc)
        return {"period": period, "count": 0, "carts": [], "error": str(exc)}
    finally:
        db.close()


@router.get("/dropoffs/payment-dropouts")
def dropoff_payment_dropouts(period: str = "15d", limit: int = 200, user=Depends(require_user)):
    """Customers who reached the Razorpay payment screen and never completed —
    sourced from the Razorpay API, not our order rows (only Razorpay knows who
    actually landed on the screen). Attempts that carry our order id are enriched
    with the customer + items from our DB; the rest still show whatever Razorpay
    captured (contact, amount, method, failure reason)."""
    period = _guard_period(period, user)
    limit = max(1, min(int(limit or 200), 500))
    db = SessionLocal()
    try:
        drop_rows, rzp = _razorpay_dropout_rows(db, period)
        if not rzp.get("available"):
            return {"period": period, "count": 0, "orders": [], "available": False,
                    "error": rzp.get("error")}

        rows = drop_rows[:limit]
        orders = [{
            "order_id": r["order_id"],
            "payment_id": r["payment_id"],
            "customer_name": "",
            "phone": r["phone"],
            "email": r["email"],
            "amount": r["amount"],
            "attempts": r["attempts"],
            "method": r["method"],
            "status": r["status"],
            "error": r["error"],
            "created_at": (
                datetime.fromtimestamp(r["last_attempt_ts"]).isoformat()
                if r["last_attempt_ts"] else None
            ),
            "items": [],
        } for r in rows]

        # Enrich the attempts we could map back to an order of ours.
        by_order = {o["order_id"]: o for o in orders if o["order_id"]}
        if by_order:
            ids = list(by_order)
            for r in db.execute(text("""
                SELECT o.order_id,
                       COALESCE(NULLIF(TRIM(c.name),''), NULLIF(TRIM(oc.name),'')) cust_name,
                       COALESCE(NULLIF(TRIM(c.mobile),''), NULLIF(TRIM(oc.mobile),'')) cust_mobile,
                       o.total_amount
                FROM orders o
                LEFT JOIN customer c ON c.customer_id = o.customer_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                WHERE o.order_id IN :ids
            """).bindparams(bindparam("ids", expanding=True)),
                {"ids": ids}).mappings().all():
                order = by_order.get(r["order_id"])
                if order:
                    order["customer_name"] = r["cust_name"] or ""
                    order["phone"] = order["phone"] or (r["cust_mobile"] or "")
                    if not order["amount"]:
                        order["amount"] = float(r["total_amount"] or 0)

            for r in db.execute(text("""
                SELECT oi.order_id, COALESCE(p.name,'Item') name,
                       COALESCE(p.sku_id,'') sku_id, SUM(oi.quantity) qty
                FROM order_items oi
                LEFT JOIN products p ON p.product_id = oi.product_id
                WHERE oi.order_id IN :ids
                GROUP BY oi.order_id, name, sku_id
            """).bindparams(bindparam("ids", expanding=True)),
                {"ids": ids}).mappings().all():
                order = by_order.get(r["order_id"])
                if order:
                    order["items"].append({
                        "name": r["name"], "sku_id": r["sku_id"], "qty": int(r["qty"] or 0),
                    })

        # `count` is the true number of dropouts, NOT len(orders) — the list is
        # capped by `limit`, and the KPI card asks for limit=1 precisely so it can
        # read this number without paying for the rows.
        return {"period": period, "count": len(drop_rows), "orders": orders,
                "available": True, "error": rzp.get("error")}
    except Exception as exc:
        logger.warning("dropoff_payment_dropouts failed: %s", exc)
        return {"period": period, "count": 0, "orders": [], "available": False, "error": str(exc)}
    finally:
        db.close()


@router.get("/chat-summary/latest")
def chat_summary_latest(_=Depends(require_user)):
    """Most recent AI-generated daily chat summary (generated once/day at 8 PM —
    stays as-is until the next run replaces it). Powers the "Today" filter's
    chat-intelligence card. Returns {} if none has been generated yet."""
    from services.chat_summary_service import get_latest_summary
    return get_latest_summary() or {}


@router.get("/todays-orders")
def todays_orders(_=Depends(require_user)):
    """All orders created today — item(s), qty, amount, AWB, invoice. For the live
    dashboard table (polled, no reload)."""
    db = SessionLocal()
    try:
        orders = db.execute(text("""
            SELECT o.order_id, o.created_at, o.total_amount, o.total_items,
                   o.awb_number, o.invoice_number, o.utr_number, o.payment_status, o.order_status, o.channel,
                   o.remarks,
                   COALESCE(c.name, oc.name) AS cust_name,
                   COALESCE(c.mobile, oc.mobile) AS cust_mobile
            FROM orders o
            LEFT JOIN customer c          ON c.customer_id  = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            WHERE o.created_at >= CURDATE()
            ORDER BY o.created_at DESC
        """)).mappings().all()
        ids = [o["order_id"] for o in orders]
        items_by_order: dict = {}
        if ids:
            from sqlalchemy import bindparam
            rows = db.execute(
                text("""SELECT oi.order_id, p.name AS name, oi.quantity AS qty
                        FROM order_items oi LEFT JOIN products p ON p.product_id = oi.product_id
                        WHERE oi.order_id IN :ids""").bindparams(bindparam("ids", expanding=True)),
                {"ids": ids},
            ).mappings().all()
            for r in rows:
                items_by_order.setdefault(r["order_id"], []).append(
                    {"name": (r["name"] or "Item"), "qty": int(r["qty"] or 1)}
                )
        out = []
        for o in orders:
            out.append({
                "order_id": o["order_id"],
                "customer": o["cust_name"] or "—",
                # Already joined for the name — no extra query for the chat link.
                "phone": o["cust_mobile"] or "",
                "created_at": o["created_at"].isoformat() if o["created_at"] else None,
                "amount": float(o["total_amount"] or 0),
                "awb": o["awb_number"] or "",
                "invoice": o["invoice_number"] or "",
                "utr": o["utr_number"] or "",
                "payment_status": o["payment_status"] or "",
                "order_status": o["order_status"] or "",
                "channel": o["channel"] or "",
                "remarks": o["remarks"] or "",
                "items": items_by_order.get(o["order_id"], []),
            })
        return {"date": str(date.today()), "count": len(out), "orders": out}
    except Exception as exc:
        logger.warning("todays_orders failed: %s", exc)
        return {"count": 0, "orders": [], "error": str(exc)}
    finally:
        db.close()


# A credit balance that moves in fractions of a cent per chat does not need to be
# fetched per request. Uncached, this cost every /sales-overview an OpenRouter
# round trip — on every load, every period change, and every websocket refresh.
_bal_cache: dict = {"data": None, "ts": 0.0}
_BAL_TTL = 60.0


def _openrouter_balance() -> dict:
    """Remaining OpenRouter credit (USD), cached for _BAL_TTL seconds.

    On a failed refresh the last good value is served rather than
    {"available": False} — a blip in OpenRouter should not blank the AI Wallet
    card and make it look like the account is empty.
    """
    import time
    now = time.time()
    cached = _bal_cache["data"]
    if cached is not None and (now - _bal_cache["ts"]) < _BAL_TTL:
        return cached

    import httpx
    key = os.getenv("OPENROUTER_API_KEY", "")
    if not key:
        return {"available": False}
    try:
        r = httpx.get("https://openrouter.ai/api/v1/credits",
                      headers={"Authorization": f"Bearer {key}"}, timeout=10)
        if r.status_code == 200:
            d = r.json().get("data", {})
            tc = float(d.get("total_credits") or 0)
            tu = float(d.get("total_usage") or 0)
            fresh = {"available": True, "balance_usd": round(tc - tu, 4),
                     "total_credits": tc, "total_usage": tu}
            _bal_cache.update(data=fresh, ts=now)
            return fresh
        logger.warning("ai_balance: OpenRouter %s", r.status_code)
    except Exception as exc:
        logger.warning("ai_balance failed: %s", exc)
    return cached if cached is not None else {"available": False}


@router.get("/ai-balance")
def ai_balance(_=Depends(require_user)):
    """Remaining OpenRouter credit balance (USD)."""
    return _openrouter_balance()


class StockReconCount(BaseModel):
    model_name: str
    physical_count: int


class StockReconCompletePayload(BaseModel):
    run_id: int
    counts: list[StockReconCount]


class StockReconStopPayload(BaseModel):
    run_id: Optional[int] = None


class InvoicePendingBulkUpdatePayload(BaseModel):
    order_ids: list[str]
    invoice_number: str


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ─── GET /dashboard/stats ─────────────────────────────────────────────────────

@router.get("/stats")
def get_dashboard_stats(
    _=Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Returns all dashboard KPIs in a single query-efficient call.

    Metrics:
    - leads_today          : orders created today (from orders table)
    - conversations_total  : total chat sessions ever
    - conversations_today  : chat sessions active today
    - no_response_count    : sessions with user messages but no AI reply in last 24h
    - orders_converted     : sessions that resulted in a parsed order JSON
    - orders_dispatched    : orders with a non-null AWB / shipped status
    - ai_failures_today    : messages where the AI returned an error string
    - channel_*            : offline / wix order counts, total and today
    - avg_response_time_s  : average seconds between user message and AI reply
    - weekly_leads         : leads per day for the last 7 days (for sparkline)
    - weekly_conversations : conversations started per day for last 7 days
    """
    today_start = datetime.combine(date.today(), datetime.min.time())
    yesterday   = today_start - timedelta(days=1)
    week_ago    = today_start - timedelta(days=7)

    # ── Leads (orders) today ──
    leads_today = db.execute(
        text("SELECT COUNT(*) FROM orders WHERE created_at >= :ts"),
        {"ts": today_start},
    ).scalar() or 0

    # ── Channel split: total + today ──
    channel_row = db.execute(
        text("""
            SELECT
                SUM(CASE WHEN LOWER(COALESCE(channel, '')) = 'offline' THEN 1 ELSE 0 END) AS offline_total,
                SUM(CASE WHEN LOWER(COALESCE(channel, '')) = 'offline' AND created_at >= :ts THEN 1 ELSE 0 END) AS offline_today,
                SUM(CASE WHEN LOWER(COALESCE(channel, '')) = 'wix' THEN 1 ELSE 0 END) AS wix_total,
                SUM(CASE WHEN LOWER(COALESCE(channel, '')) = 'wix' AND created_at >= :ts THEN 1 ELSE 0 END) AS wix_today
            FROM orders
        """),
        {"ts": today_start},
    ).first()
    channel_counts = dict(channel_row._mapping) if channel_row else {}

    # ── Conversations ──
    conversations_total = db.execute(
        text("SELECT COUNT(*) FROM chat_sessions"),
    ).scalar() or 0

    conversations_today = db.execute(
        text("SELECT COUNT(*) FROM chat_sessions WHERE created_at >= :ts"),
        {"ts": today_start},
    ).scalar() or 0

    # ── No-response: sessions where user sent a message in the last 24h
    #    and there is NO subsequent ai/system message ──
    no_response_count = db.execute(
        text("""
            SELECT COUNT(DISTINCT cm.session_id)
            FROM chat_messages cm
            WHERE cm.sender = 'user'
              AND cm.timestamp >= :ts
              AND NOT EXISTS (
                  SELECT 1 FROM chat_messages cm2
                  WHERE cm2.session_id = cm.session_id
                    AND cm2.sender IN ('ai', 'system')
                    AND cm2.timestamp > cm.timestamp
              )
        """),
        {"ts": yesterday},
    ).scalar() or 0

    # ── Orders converted: sessions with an AI message containing order JSON ──
    orders_converted = db.execute(
        text("""
            SELECT COUNT(DISTINCT session_id)
            FROM chat_messages
            WHERE sender = 'ai'
              AND meta IS NOT NULL
              AND JSON_EXTRACT(meta, '$.order_data') IS NOT NULL
        """),
    ).scalar() or 0

    # ── Orders dispatched: orders table with awb_number or dispatched status ──
    orders_dispatched = db.execute(
        text("""
            SELECT COUNT(*) FROM orders
            WHERE awb_number IS NOT NULL AND awb_number != ''
        """),
    ).scalar() or 0

    # ── AI failures today: replies containing known error strings ──
    ai_failures_today = db.execute(
        text("""
            SELECT COUNT(*) FROM chat_messages
            WHERE sender IN ('ai', 'system')
              AND timestamp >= :ts
              AND (
                  message LIKE '%having trouble connecting%'
                  OR message LIKE '%Something went wrong%'
                  OR message LIKE '%not configured%'
                  OR message LIKE '%assistant is temporarily busy%'
                  OR (
                      meta IS NOT NULL
                      AND JSON_VALID(meta)
                      AND (
                          JSON_UNQUOTE(JSON_EXTRACT(meta, '$.ai_failure')) = 'true'
                          OR JSON_UNQUOTE(JSON_EXTRACT(meta, '$.flow')) = 'ai_failure'
                          OR JSON_EXTRACT(meta, '$.error_response') IS NOT NULL
                      )
                  )
              )
        """),
        {"ts": today_start},
    ).scalar() or 0

    # ── Avg response time (seconds) between user msg and next AI msg ──
    avg_row = db.execute(
        text("""
            SELECT AVG(diff) FROM (
                SELECT TIMESTAMPDIFF(SECOND, cm_user.timestamp, MIN(cm_ai.timestamp)) AS diff
                FROM chat_messages cm_user
                JOIN chat_messages cm_ai
                  ON cm_ai.session_id = cm_user.session_id
                 AND cm_ai.sender IN ('ai', 'system')
                 AND cm_ai.timestamp > cm_user.timestamp
                WHERE cm_user.sender = 'user'
                  AND cm_user.timestamp >= :ts
                GROUP BY cm_user.id
            ) sub
        """),
        {"ts": week_ago},
    ).scalar()
    avg_response_time_s = round(float(avg_row), 1) if avg_row else 0

    # ── Weekly leads (last 7 days) ──
    weekly_leads_rows = db.execute(
        text("""
            SELECT DATE(created_at) AS day, COUNT(*) AS cnt
            FROM orders
            WHERE created_at >= :ts
            GROUP BY DATE(created_at)
            ORDER BY day
        """),
        {"ts": week_ago},
    ).fetchall()
    weekly_leads = _fill_week_gaps(weekly_leads_rows)

    # ── Weekly conversations ──
    weekly_conv_rows = db.execute(
        text("""
            SELECT DATE(created_at) AS day, COUNT(*) AS cnt
            FROM chat_sessions
            WHERE created_at >= :ts
            GROUP BY DATE(created_at)
            ORDER BY day
        """),
        {"ts": week_ago},
    ).fetchall()
    weekly_conversations = _fill_week_gaps(weekly_conv_rows)

    return {
        "leads_today":           leads_today,
        "conversations_total":   conversations_total,
        "conversations_today":   conversations_today,
        "no_response_count":     no_response_count,
        "orders_converted":      orders_converted,
        "orders_dispatched":     orders_dispatched,
        "ai_failures_today":     ai_failures_today,
        "channel_offline_total":  channel_counts.get("offline_total") or 0,
        "channel_offline_today":  channel_counts.get("offline_today") or 0,
        "channel_wix_total":      channel_counts.get("wix_total") or 0,
        "channel_wix_today":      channel_counts.get("wix_today") or 0,
        "avg_response_time_s":   avg_response_time_s,
        "weekly_leads":          weekly_leads,
        "weekly_conversations":  weekly_conversations,
        "generated_at":          datetime.now().isoformat(),
    }


# ─── GET /dashboard/ai-failures ──────────────────────────────────────────────

@router.get("/ai-failures")
def get_ai_failures(
    _=Depends(require_ai_failures),
    limit: int = 50,
    db: Session = Depends(get_db),
):
    """Recent AI failure messages with session context."""
    rows = db.execute(
        text("""
            SELECT
                cm.id,
                cm.session_id,
                cm.message,
                cm.meta,
                cm.timestamp,
                cs.phone_number,
                cs.wa_contact_name
            FROM chat_messages cm
            JOIN chat_sessions cs ON cs.id = cm.session_id
            WHERE cm.sender IN ('ai', 'system')
              AND (
                  cm.message LIKE '%having trouble connecting%'
                  OR cm.message LIKE '%Something went wrong%'
                  OR cm.message LIKE '%not configured%'
                  OR cm.message LIKE '%assistant is temporarily busy%'
                  OR (
                      cm.meta IS NOT NULL
                      AND JSON_VALID(cm.meta)
                      AND (
                          JSON_UNQUOTE(JSON_EXTRACT(cm.meta, '$.ai_failure')) = 'true'
                          OR JSON_UNQUOTE(JSON_EXTRACT(cm.meta, '$.flow')) = 'ai_failure'
                          OR JSON_EXTRACT(cm.meta, '$.error_response') IS NOT NULL
                      )
                  )
              )
            ORDER BY cm.timestamp DESC
            LIMIT :lim
        """),
        {"lim": limit},
    ).fetchall()

    failures = []
    for row in rows:
        item = dict(row._mapping)
        meta = _parse_meta(item.get("meta"))
        item["error_response"] = _extract_failure_response(meta, item.get("message") or "")
        item["error_detail"] = item["error_response"]
        item["provider_errors"] = meta.get("provider_errors") if isinstance(meta, dict) else None
        item["flow"] = meta.get("flow") if isinstance(meta, dict) else None
        failures.append(item)
    return failures


# ─── GET /dashboard/recent-conversations ─────────────────────────────────────

@router.get("/recent-conversations")
def get_recent_conversations(
    _=Depends(require_user),
    limit: int = 10,
    db: Session = Depends(get_db),
):
    """Last N conversations with message counts and status."""
    rows = db.execute(
        text("""
            SELECT
                cs.id,
                cs.phone_number,
                cs.wa_contact_name,
                cs.status,
                cs.last_message,
                cs.last_message_at,
                cs.created_at,
                (SELECT COUNT(*) FROM chat_messages cm WHERE cm.session_id = cs.id) AS msg_count,
                (SELECT COUNT(*) FROM chat_messages cm WHERE cm.session_id = cs.id AND cm.sender = 'user') AS user_msgs,
                (SELECT COUNT(*) FROM chat_messages cm WHERE cm.session_id = cs.id AND cm.sender = 'ai') AS ai_msgs
            FROM chat_sessions cs
            ORDER BY cs.updated_at DESC
            LIMIT :lim
        """),
        {"lim": limit},
    ).fetchall()
    return [dict(r._mapping) for r in rows]


# ─── GET /dashboard/invoice-pending ──────────────────────────────────────────

@router.get("/invoice-pending")
def get_invoice_pending(
    _=Depends(require_invoice_pending),
    limit: int = 50,
    db: Session = Depends(get_db),
):
    """
    Customers with more than one order where the invoice has not been generated.

    Each customer row includes grouped order IDs and product quantities so the
    monthly credit invoice can be prepared without opening every order.
    """
    limit = max(1, min(int(limit or 50), 100))
    rows = db.execute(
        text("""
            SELECT
                CASE
                    WHEN o.customer_id IS NOT NULL THEN 'online'
                    ELSE 'offline'
                END AS customer_type,
                COALESCE(o.customer_id, o.offline_customer_id) AS customer_id,
                COALESCE(c.name, oc.name, 'Unknown Customer') AS customer_name,
                COALESCE(c.mobile, oc.mobile, '') AS customer_mobile,
                o.order_id,
                o.created_at,
                o.total_amount,
                o.total_items AS order_total_items,
                oi.item_id,
                oi.product_id,
                p.name AS product_name,
                p.sku_id,
                oi.quantity
            FROM orders o
            LEFT JOIN customer c ON c.customer_id = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            LEFT JOIN order_items oi ON oi.order_id = o.order_id
            LEFT JOIN products p ON p.product_id = oi.product_id
            WHERE (
                o.invoice_number IS NULL
                OR TRIM(o.invoice_number) = ''
            )
              AND UPPER(COALESCE(o.order_status, '')) <> 'REJECTED'
            ORDER BY customer_name ASC, o.created_at ASC, o.order_id ASC, oi.item_id ASC
        """),
    ).fetchall()

    groups = {}
    for row in rows:
        r = row._mapping
        customer_id = r["customer_id"]
        if customer_id is None:
            continue

        key = f"{r['customer_type']}:{customer_id}"
        group = groups.setdefault(
            key,
            {
                "customer_key": key,
                "customer_type": r["customer_type"],
                "customer_id": customer_id,
                "customer_name": r["customer_name"] or "Unknown Customer",
                "customer_mobile": r["customer_mobile"] or "",
                "_orders": {},
                "_devices": {},
            },
        )

        order_id = r["order_id"]
        order = group["_orders"].setdefault(
            order_id,
            {
                "order_id": order_id,
                "created_at": _to_iso(r["created_at"]),
                "_created_sort": r["created_at"],
                "total_amount": float(r["total_amount"] or 0),
                "quantity": 0,
                "fallback_quantity": int(r["order_total_items"] or 0),
                "_has_items": False,
            },
        )

        if r["product_id"] is None:
            continue

        quantity = int(r["quantity"] or 0)
        order["quantity"] += quantity
        order["_has_items"] = True

        product_name = r["product_name"] or "Unknown Product"
        sku_id = r["sku_id"] or ""
        device_key = f"{sku_id}|{product_name}"
        device = group["_devices"].setdefault(
            device_key,
            {
                "product_name": product_name,
                "sku_id": sku_id,
                "quantity": 0,
                "_order_ids": set(),
            },
        )
        device["quantity"] += quantity
        device["_order_ids"].add(order_id)

    result = []
    for group in groups.values():
        raw_orders = list(group["_orders"].values())
        if len(raw_orders) <= 1:
            continue

        orders = []
        for order in raw_orders:
            quantity = order["quantity"] if order["_has_items"] else order["fallback_quantity"]
            orders.append({
                "order_id": order["order_id"],
                "created_at": order["created_at"],
                "total_amount": order["total_amount"],
                "quantity": quantity,
            })

        devices = []
        for device in group["_devices"].values():
            devices.append({
                "product_name": device["product_name"],
                "sku_id": device["sku_id"],
                "quantity": device["quantity"],
                "order_count": len(device["_order_ids"]),
                "order_ids": sorted(device["_order_ids"]),
            })

        dates = [o["_created_sort"] for o in raw_orders if o["_created_sort"]]
        result.append({
            "customer_key": group["customer_key"],
            "customer_type": group["customer_type"],
            "customer_id": group["customer_id"],
            "customer_name": group["customer_name"],
            "customer_mobile": group["customer_mobile"],
            "order_count": len(orders),
            "total_quantity": sum(o["quantity"] for o in orders),
            "total_amount": sum(o["total_amount"] for o in orders),
            "order_ids": [o["order_id"] for o in orders],
            "first_order_at": _to_iso(min(dates)) if dates else None,
            "last_order_at": _to_iso(max(dates)) if dates else None,
            "orders": sorted(orders, key=lambda o: o["created_at"] or ""),
            "devices": sorted(
                devices,
                key=lambda d: (-d["quantity"], d["product_name"].lower(), d["sku_id"].lower()),
            ),
        })

    result.sort(key=lambda g: g["last_order_at"] or "", reverse=True)
    return result[:limit]


@router.put("/invoice-pending/invoice-number")
def update_invoice_pending_numbers(
    payload: InvoicePendingBulkUpdatePayload,
    _=Depends(require_invoice_pending),
    db: Session = Depends(get_db),
):
    invoice_number = (payload.invoice_number or "").strip()
    order_ids = []
    seen = set()
    for order_id in payload.order_ids or []:
        oid = str(order_id or "").strip()
        if oid and oid not in seen:
            seen.add(oid)
            order_ids.append(oid)

    if not invoice_number:
        raise HTTPException(status_code=400, detail="Invoice number is required")
    if not order_ids:
        raise HTTPException(status_code=400, detail="Order IDs are required")
    if len(order_ids) > 100:
        raise HTTPException(status_code=400, detail="Cannot update more than 100 orders at once")

    placeholders = ", ".join(f":oid_{idx}" for idx in range(len(order_ids)))
    params = {
        "invoice_number": invoice_number,
        "updated_at": datetime.now(),
        **{f"oid_{idx}": order_id for idx, order_id in enumerate(order_ids)},
    }
    result = db.execute(
        text(f"""
            UPDATE orders
            SET invoice_number = :invoice_number,
                updated_at = :updated_at
            WHERE order_id IN ({placeholders})
              AND (
                  invoice_number IS NULL
                  OR TRIM(invoice_number) = ''
              )
              AND UPPER(COALESCE(order_status, '')) <> 'REJECTED'
        """),
        params,
    )
    db.commit()

    try:
        from routes.orders import notify_order_change

        for order_id in order_ids:
            notify_order_change(order_id, "updated")
    except Exception as exc:
        logger.debug("Order websocket notify failed after bulk invoice update: %s", exc)

    return {
        "success": True,
        "invoice_number": invoice_number,
        "requested_count": len(order_ids),
        "updated_count": result.rowcount or 0,
        "order_ids": order_ids,
    }


# ─── Stock recon endpoints ───────────────────────────────────────────────────

def _stock_recon_week_bounds(day: Optional[date] = None) -> tuple[date, date]:
    target = day or date.today()
    week_start = target - timedelta(days=target.weekday())
    return week_start, week_start + timedelta(days=6)


def _get_stock_recon_rows(db: Session) -> list[dict]:
    rows = db.execute(
        text("""
            SELECT
                `DEVICE` AS model_name,
                `stock` AS expected_count
            FROM vw_mtm_stock
            WHERE `DEVICE` IS NOT NULL
              AND TRIM(`DEVICE`) != ''
            ORDER BY `DEVICE` ASC
        """),
    ).fetchall()

    result = [
        {
            "model_name": row._mapping["model_name"],
            "expected_count": int(row._mapping["expected_count"] or 0),
        }
        for row in rows
    ]
    if result:
        return result

    # Fallback to the view's source logic so a stale/missing view result does not
    # start a recon with an empty model list.
    fallback_rows = db.execute(
        text("""
            SELECT
                main_dt.model_name AS model_name,
                COUNT(DISTINCT main_dt.device_srno) AS expected_count
            FROM device_transaction main_dt
            WHERE main_dt.in_out = 1
              AND main_dt.model_name IS NOT NULL
              AND TRIM(main_dt.model_name) != ''
              AND NOT EXISTS (
                  SELECT 1
                  FROM device_transaction sub
                  WHERE sub.device_srno = main_dt.device_srno
                    AND sub.in_out = 2
              )
            GROUP BY main_dt.model_name
            ORDER BY main_dt.model_name ASC
        """),
    ).fetchall()

    return [
        {
            "model_name": row._mapping["model_name"],
            "expected_count": int(row._mapping["expected_count"] or 0),
        }
        for row in fallback_rows
    ]


def _stock_recon_item_payload(rows: list[dict]) -> list[dict]:
    """Frontend gets only model names during a live recon."""
    return [{"model_name": row["model_name"]} for row in rows]


def _insert_missed_recon_log(
    db: Session,
    run_id: int,
    week_start: date,
    week_end: date,
):
    db.execute(
        text("""
            INSERT INTO stock_recon_logs (
                run_id,
                week_start,
                week_end,
                log_type,
                message
            )
            SELECT
                :run_id,
                :week_start,
                :week_end,
                'missed',
                'Stock recon was not completed for this week.'
            WHERE NOT EXISTS (
                SELECT 1
                FROM stock_recon_logs
                WHERE run_id = :run_id
                  AND log_type = 'missed'
            )
        """),
        {
            "run_id": run_id,
            "week_start": week_start,
            "week_end": week_end,
        },
    )


def _ensure_stock_recon_missed_weeks(db: Session):
    today = date.today()
    current_week_start, _ = _stock_recon_week_bounds(today)

    old_in_progress = db.execute(
        text("""
            SELECT run_id, week_start, week_end
            FROM stock_recon_runs
            WHERE status = 'in_progress'
              AND week_end < :today
        """),
        {"today": today},
    ).fetchall()

    for row in old_in_progress:
        data = row._mapping
        completed_for_week = db.execute(
            text("""
                SELECT 1
                FROM stock_recon_runs
                WHERE week_start = :week_start
                  AND status = 'completed'
                LIMIT 1
            """),
            {"week_start": data["week_start"]},
        ).first()
        if completed_for_week:
            db.execute(
                text("DELETE FROM stock_recon_logs WHERE run_id = :run_id"),
                {"run_id": data["run_id"]},
            )
            db.execute(
                text("DELETE FROM stock_recon_runs WHERE run_id = :run_id"),
                {"run_id": data["run_id"]},
            )
            continue

        missed_for_week = db.execute(
            text("""
                SELECT 1
                FROM stock_recon_runs
                WHERE week_start = :week_start
                  AND status = 'missed'
                LIMIT 1
            """),
            {"week_start": data["week_start"]},
        ).first()
        if missed_for_week:
            db.execute(
                text("DELETE FROM stock_recon_logs WHERE run_id = :run_id"),
                {"run_id": data["run_id"]},
            )
            db.execute(
                text("DELETE FROM stock_recon_runs WHERE run_id = :run_id"),
                {"run_id": data["run_id"]},
            )
            continue

        db.execute(
            text("""
                UPDATE stock_recon_runs
                SET status = 'missed',
                    completed_at = COALESCE(completed_at, NOW()),
                    note = 'Stock recon was not completed for this week.'
                WHERE run_id = :run_id
            """),
            {"run_id": data["run_id"]},
        )
        _insert_missed_recon_log(
            db,
            data["run_id"],
            data["week_start"],
            data["week_end"],
        )

    previous_week_start = current_week_start - timedelta(days=7)
    previous_week_end = current_week_start - timedelta(days=1)

    db.execute(
        text("""
            INSERT INTO stock_recon_runs (
                week_start,
                week_end,
                status,
                completed_at,
                note
            )
            SELECT
                :week_start,
                :week_end,
                'missed',
                NOW(),
                'Stock recon was not completed for this week.'
            WHERE NOT EXISTS (
                SELECT 1
                FROM stock_recon_runs
                WHERE week_start = :week_start
                  AND status = 'completed'
            )
              AND NOT EXISTS (
                SELECT 1
                FROM stock_recon_runs
                WHERE week_start = :week_start
                  AND status = 'missed'
            )
        """),
        {
            "week_start": previous_week_start,
            "week_end": previous_week_end,
        },
    )

    missed_run = db.execute(
        text("""
            SELECT run_id
            FROM stock_recon_runs
            WHERE week_start = :week_start
              AND status = 'missed'
              AND NOT EXISTS (
                  SELECT 1
                  FROM stock_recon_runs completed_run
                  WHERE completed_run.week_start = :week_start
                    AND completed_run.status = 'completed'
              )
            LIMIT 1
        """),
        {"week_start": previous_week_start},
    ).first()
    if missed_run:
        _insert_missed_recon_log(
            db,
            missed_run._mapping["run_id"],
            previous_week_start,
            previous_week_end,
        )

    db.commit()


def _format_stock_recon_run(row) -> Optional[dict]:
    if not row:
        return None
    data = dict(row._mapping)
    return {
        **data,
        "week_start": _to_iso(data.get("week_start")),
        "week_end": _to_iso(data.get("week_end")),
        "started_at": _to_iso(data.get("started_at")),
        "completed_at": _to_iso(data.get("completed_at")),
        "created_at": _to_iso(data.get("created_at")),
        "updated_at": _to_iso(data.get("updated_at")),
    }


@router.get("/stock-recon/status")
def get_stock_recon_status(
    _=Depends(require_stock_recon),
    db: Session = Depends(get_db),
):
    _ensure_stock_recon_missed_weeks(db)
    week_start, week_end = _stock_recon_week_bounds()

    active_run = db.execute(
        text("""
            SELECT *
            FROM stock_recon_runs
            WHERE status = 'in_progress'
            ORDER BY started_at DESC, run_id DESC
            LIMIT 1
        """),
    ).first()

    last_completed = db.execute(
        text("""
            SELECT *
            FROM stock_recon_runs
            WHERE status = 'completed'
            ORDER BY completed_at DESC, run_id DESC
            LIMIT 1
        """),
    ).first()

    stock_rows = _get_stock_recon_rows(db) if active_run else []
    return {
        "current_week_start": week_start.isoformat(),
        "current_week_end": week_end.isoformat(),
        "in_progress": _format_stock_recon_run(active_run),
        "last_completed": _format_stock_recon_run(last_completed),
        "items": _stock_recon_item_payload(stock_rows),
    }


@router.get("/stock-recon/logs")
def get_stock_recon_logs(
    _=Depends(require_stock_recon),
    limit: int = 20,
    db: Session = Depends(get_db),
):
    _ensure_stock_recon_missed_weeks(db)
    limit = max(1, min(int(limit or 20), 100))

    runs = db.execute(
        text("""
            SELECT *
            FROM stock_recon_runs
            ORDER BY week_start DESC, run_id DESC
            LIMIT :limit
        """),
        {"limit": limit},
    ).fetchall()

    run_ids = [row._mapping["run_id"] for row in runs]
    logs_by_run = {run_id: [] for run_id in run_ids}

    for run_id in run_ids:
        log_rows = db.execute(
            text("""
                SELECT *
                FROM stock_recon_logs
                WHERE run_id = :run_id
                ORDER BY created_at ASC, log_id ASC
            """),
            {"run_id": run_id},
        ).fetchall()

        for row in log_rows:
            log = dict(row._mapping)
            log["week_start"] = _to_iso(log.get("week_start"))
            log["week_end"] = _to_iso(log.get("week_end"))
            log["created_at"] = _to_iso(log.get("created_at"))
            logs_by_run.setdefault(log["run_id"], []).append(log)

    result = []
    for row in runs:
        run = _format_stock_recon_run(row)
        run["logs"] = logs_by_run.get(run["run_id"], [])
        result.append(run)
    return result


@router.post("/stock-recon/start")
def start_stock_recon(
    user=Depends(require_stock_recon),
    db: Session = Depends(get_db),
):
    _ensure_stock_recon_missed_weeks(db)
    week_start, week_end = _stock_recon_week_bounds()

    active_run = db.execute(
        text("""
            SELECT *
            FROM stock_recon_runs
            WHERE status = 'in_progress'
              AND week_end >= :today
            ORDER BY started_at DESC, run_id DESC
            LIMIT 1
        """),
        {"today": date.today()},
    ).first()

    stock_rows = _get_stock_recon_rows(db)

    if active_run:
        return {
            "run": _format_stock_recon_run(active_run),
            "items": _stock_recon_item_payload(stock_rows),
        }

    result = db.execute(
        text("""
            INSERT INTO stock_recon_runs (
                week_start,
                week_end,
                status,
                started_at,
                started_by,
                model_count,
                mismatch_count
            )
            VALUES (
                :week_start,
                :week_end,
                'in_progress',
                NOW(),
                :started_by,
                :model_count,
                0
            )
        """),
        {
            "week_start": week_start,
            "week_end": week_end,
            "started_by": user.get("sub") if isinstance(user, dict) else None,
            "model_count": len(stock_rows),
        },
    )
    db.commit()

    run = db.execute(
        text("SELECT * FROM stock_recon_runs WHERE run_id = :run_id"),
        {"run_id": result.lastrowid},
    ).first()
    return {
        "run": _format_stock_recon_run(run),
        "items": _stock_recon_item_payload(stock_rows),
    }


@router.post("/stock-recon/stop")
def stop_stock_recon(
    payload: StockReconStopPayload,
    _=Depends(require_stock_recon),
    db: Session = Depends(get_db),
):
    params = {"run_id": payload.run_id} if payload.run_id else {}
    run = db.execute(
        text(
            """
            SELECT *
            FROM stock_recon_runs
            WHERE status = 'in_progress'
              {run_filter}
            ORDER BY started_at DESC, run_id DESC
            LIMIT 1
            """.format(
                run_filter="AND run_id = :run_id" if payload.run_id else ""
            ),
        ),
        params,
    ).first()

    if not run:
        return {"success": True, "stopped": False, "message": "No active stock recon found."}

    run_id = run._mapping["run_id"]
    db.execute(
        text("DELETE FROM stock_recon_logs WHERE run_id = :run_id"),
        {"run_id": run_id},
    )
    db.execute(
        text("DELETE FROM stock_recon_runs WHERE run_id = :run_id"),
        {"run_id": run_id},
    )
    db.commit()
    return {"success": True, "stopped": True, "run_id": run_id}


@router.post("/stock-recon/complete")
def complete_stock_recon(
    payload: StockReconCompletePayload,
    user=Depends(require_stock_recon),
    db: Session = Depends(get_db),
):
    run_row = db.execute(
        text("""
            SELECT *
            FROM stock_recon_runs
            WHERE run_id = :run_id
            LIMIT 1
        """),
        {"run_id": payload.run_id},
    ).first()
    if not run_row:
        raise HTTPException(status_code=404, detail="Stock recon run not found.")

    run = dict(run_row._mapping)
    if run["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="This stock recon is not in progress.")

    stock_rows = _get_stock_recon_rows(db)
    expected_by_model = {row["model_name"]: row["expected_count"] for row in stock_rows}
    counts_by_model = {
        item.model_name: max(0, int(item.physical_count or 0))
        for item in payload.counts
    }

    missing_inputs = [
        model_name
        for model_name in expected_by_model
        if model_name not in counts_by_model
    ]
    if missing_inputs:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Physical counts are missing for some models.",
                "models": missing_inputs[:20],
            },
        )

    db.execute(
        text("DELETE FROM stock_recon_logs WHERE run_id = :run_id"),
        {"run_id": payload.run_id},
    )

    mismatch_rows = []
    for model_name, expected_count in expected_by_model.items():
        physical_count = counts_by_model[model_name]
        if physical_count == expected_count:
            continue

        mismatch_count = abs(expected_count - physical_count)
        log_type = "missing" if physical_count < expected_count else "extra"
        mismatch_rows.append({
            "run_id": payload.run_id,
            "week_start": run["week_start"],
            "week_end": run["week_end"],
            "log_type": log_type,
            "model_name": model_name,
            "mismatch_count": mismatch_count,
            "message": f"{model_name}: {log_type} {mismatch_count}",
        })

    for row in mismatch_rows:
        db.execute(
            text("""
                INSERT INTO stock_recon_logs (
                    run_id,
                    week_start,
                    week_end,
                    log_type,
                    model_name,
                    mismatch_count,
                    message
                )
                VALUES (
                    :run_id,
                    :week_start,
                    :week_end,
                    :log_type,
                    :model_name,
                    :mismatch_count,
                    :message
                )
            """),
            row,
        )

    db.execute(
        text("""
            UPDATE stock_recon_runs
            SET status = 'completed',
                completed_at = NOW(),
                completed_by = :completed_by,
                model_count = :model_count,
                mismatch_count = :mismatch_count,
                note = :note
            WHERE run_id = :run_id
        """),
        {
            "completed_by": user.get("sub") if isinstance(user, dict) else None,
            "model_count": len(stock_rows),
            "mismatch_count": len(mismatch_rows),
            "note": (
                "No stock mismatch found."
                if not mismatch_rows
                else f"{len(mismatch_rows)} model mismatch rows logged."
            ),
            "run_id": payload.run_id,
        },
    )
    db.commit()

    completed_run = db.execute(
        text("SELECT * FROM stock_recon_runs WHERE run_id = :run_id"),
        {"run_id": payload.run_id},
    ).first()
    run_payload = _format_stock_recon_run(completed_run)
    run_payload["logs"] = [
        {
            "run_id": row["run_id"],
            "week_start": _to_iso(row["week_start"]),
            "week_end": _to_iso(row["week_end"]),
            "log_type": row["log_type"],
            "model_name": row["model_name"],
            "mismatch_count": row["mismatch_count"],
            "message": row["message"],
        }
        for row in mismatch_rows
    ]
    return run_payload


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _fill_week_gaps(rows) -> list[dict]:
    """Ensures we have an entry for each of the last 7 days (zero-fill missing days)."""
    day_map = {}
    for r in rows:
        day_map[str(r.day)] = r.cnt

    result = []
    for i in range(6, -1, -1):
        day = (date.today() - timedelta(days=i)).isoformat()
        result.append({"day": day, "count": day_map.get(day, 0)})
    return result


def _to_iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _parse_meta(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}


def _extract_failure_response(meta: dict, fallback: str) -> str:
    if not isinstance(meta, dict):
        return fallback

    for key in ("error_response", "error", "response_body", "detail"):
        value = meta.get(key)
        if value:
            return str(value)

    provider_errors = meta.get("provider_errors") or []
    if isinstance(provider_errors, list):
        chunks = []
        for err in provider_errors:
            if not isinstance(err, dict):
                continue
            provider = err.get("provider") or "provider"
            kind = err.get("kind") or "error"
            status = err.get("status_code")
            title = f"{provider} {kind}"
            if status:
                title += f" ({status})"
            body = err.get("response_body") or err.get("detail") or ""
            chunks.append(f"{title}:\n{body}")
        if chunks:
            return "\n\n".join(chunks)

    return fallback


@router.get("/catalogue")
async def get_catalogue_status(_=Depends(require_user)):
    """Returns in-memory catalogue info and first 20 products."""
    from services.product_catalogue import _catalogue, _last_fetched
    return {
        "product_count": len(_catalogue),
        "last_fetched":  _last_fetched.isoformat() if _last_fetched else None,
        "products":      _catalogue[:20],
    }
 
 
# ─── POST /dashboard/catalogue/refresh ───────────────────────────────────────
 
@router.post("/catalogue/refresh")
async def refresh_catalogue_endpoint(_=Depends(require_user)):
    """Force a full re-fetch of the Wix product catalogue into memory."""
    from services.product_catalogue import refresh_catalogue
    result = await refresh_catalogue()
    return {"success": True, **result}
