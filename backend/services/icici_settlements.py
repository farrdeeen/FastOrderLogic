# services/icici_settlements.py
"""
Settle ICICI Orange PG payments against Zoho invoices — the ICICI twin of
razorpay_settlements, sharing its proposal and apply code.

PAYOUT FIRST. ICICI's settlement APIs (summary, details, SETTLSTATUS) are not
live for our MID — every call answers 039 "Internal error", and ICICI confirmed
it (2026-12). So the source of truth is the money itself: each ICICI payout
lands in Zoho's "ICICI BANK 828" feed narrated
    EZY/MESOPG_SET_<merchantId>_<DDMMYYYY>
and equals the sum of the previous day's paid ICICI payments (verified live:
02-12 ₹15,221 = 5,562 + 6,378 + 3,281). A payment is proposed only when a
payout it belongs to has actually reached the bank and the totals agree — a
payment ICICI never paid out can never be marked paid here.

Payments come from mtm-store's `icici_txn` (merchant_txn_no → order_id, with
ICICI's txnID). Applying posts a customer payment into Zoho's "ICICI mTm Store"
account with reference_number = txnID (the idempotency guard); staff already
book each payout as a transfer ICICI mTm Store → ICICI BANK 828, so the books
balance. If ICICI ever keeps a fee, payout < payments: the gap is spread over
the payout's payments as bank_charges so each invoice still closes in full.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from services.razorpay_settlements import (
    build_proposal, finish_scan, posted_references_for,
)
from services.zoho_reconciliation import ZOHO_API_BASE, _get, prefetch_invoices

logger = logging.getLogger(__name__)

# Zoho's "ICICI mTm Store" account — where invoice payments are posted.
ICICI_ZOHO_ACCOUNT_ID = "657895000018045002"
# Zoho's "ICICI BANK 828" — the real bank feed the payouts land in.
ICICI_BANK_ACCOUNT_ID = "657895000000023071"

PAYOUT_RE = re.compile(r"MESOPG_SET_\d+_(\d{8})")
MAX_DAYS = 31
LOOKBACK_DAYS = 7          # a payout may sweep up this many unsettled days (weekends, holidays)
MAX_FEE_RATE = 0.03        # payout may be short of its payments by at most this (gateway fee)


# --------------------------------------------------
# MATCHING — pure, see __main__
# --------------------------------------------------
def match_payouts(payouts: list[dict], payments: list[dict]) -> tuple[list[tuple], list[dict]]:
    """
    payouts:  [{"ref", "date": date, "amount"}]
    payments: [{"txn_id", "paid_on": date, "amount", ...}]
    → ([(payout, [payments], fee)], [unmatched payout + reason])

    Payouts are walked oldest first. Each takes the unsettled payments from the
    days before it, newest day first, widening one day at a time (up to
    LOOKBACK_DAYS) until the total covers the payout. It matches only when the
    payout equals that total, or falls short of it by no more than a gateway fee.
    """
    left = sorted(payments, key=lambda p: p["paid_on"])
    matched, unmatched = [], []
    for po in sorted(payouts, key=lambda p: p["date"]):
        days = sorted({p["paid_on"] for p in left
                       if po["date"] - timedelta(days=LOOKBACK_DAYS) <= p["paid_on"] < po["date"]},
                      reverse=True)
        group, total, hit = [], 0.0, None
        for d in days:
            group += [p for p in left if p["paid_on"] == d]
            total = round(sum(p["amount"] for p in group), 2)
            fee = round(total - po["amount"], 2)
            if 0 <= fee <= total * MAX_FEE_RATE:
                hit = (po, list(group), fee)
                break
            if total > po["amount"]:
                break
        if hit:
            matched.append(hit)
            used = {p["txn_id"] for p in hit[1]}
            left = [p for p in left if p["txn_id"] not in used]
        else:
            unmatched.append({**po, "closest": total})
    return matched, unmatched


def spread_fee(amounts: list[float], fee: float) -> list[float]:
    """Fee shared in proportion to each payment; the rounding remainder lands on the last."""
    total = sum(amounts)
    if not fee or not total:
        return [0.0] * len(amounts)
    shares = [round(fee * a / total, 2) for a in amounts]
    shares[-1] = round(fee - sum(shares[:-1]), 2)
    return shares


# --------------------------------------------------
# SOURCES
# --------------------------------------------------
def fetch_payouts(session, headers: dict, start: date, end: date) -> list[dict]:
    """ICICI payout credits in the bank feed, whatever their Zoho status."""
    out, page = [], 1
    while page <= 10:
        j = _get(session, f"{ZOHO_API_BASE}/banktransactions", headers, {
            "account_id": ICICI_BANK_ACCOUNT_ID, "date_start": start.isoformat(),
            "date_end": end.isoformat(), "per_page": 200, "page": page,
        })
        if j.get("code") != 0:
            raise RuntimeError(f"Could not read the ICICI BANK 828 feed from Zoho: {j.get('message')}")
        for t in j.get("banktransactions") or []:
            m = PAYOUT_RE.search(t.get("description") or "")
            if m and float(t.get("amount") or 0) > 0:
                out.append({
                    "ref": t.get("reference_number") or t.get("transaction_id"),
                    "narration": t.get("description"),
                    "date": datetime.strptime(t["date"], "%Y-%m-%d").date(),
                    "amount": round(float(t["amount"]), 2),
                })
        if not (j.get("page_context") or {}).get("has_more_page"):
            break
        page += 1
    return out


def load_payments(db: Session, since: date) -> list[dict]:
    """Paid ICICI payments from mtm-store, with their order and invoice."""
    rows = db.execute(text("""
        SELECT t.icici_txn_id, t.merchant_txn_no, t.amount, t.created_at,
               o.order_id, o.invoice_id, o.invoice_number, o.total_amount
        FROM icici_txn t
        LEFT JOIN orders o ON o.order_id = t.order_id
        WHERE t.status = 'paid' AND t.icici_txn_id IS NOT NULL AND t.created_at >= :since
    """), {"since": since}).fetchall()
    return [{
        "txn_id": r.icici_txn_id, "merchant_txn_no": r.merchant_txn_no,
        "amount": round(float(r.amount or 0), 2), "paid_on": r.created_at.date(),
        "order": r.order_id and {
            "order_id": r.order_id, "invoice_id": r.invoice_id,
            "invoice_number": r.invoice_number, "order_total": float(r.total_amount or 0),
        },
    } for r in rows]


# --------------------------------------------------
# SCAN — read only
# --------------------------------------------------
def scan(db: Session, session, headers: dict,
         from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    end = _parse(to_date) or date.today()
    start = _parse(from_date) or end - timedelta(days=6)
    if start > end:
        start, end = end, start
    if (end - start).days >= MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS - 1)

    # Read a lookback before the window too, so payouts just before it consume
    # their own payments instead of leaving them to be mis-grouped here.
    lead = start - timedelta(days=LOOKBACK_DAYS)
    payouts = fetch_payouts(session, headers, lead, end)
    payments = load_payments(db, lead - timedelta(days=LOOKBACK_DAYS))
    groups, short = match_payouts(payouts, payments)

    rows, unmatched, warnings = [], [], []
    for po, group, fee in groups:
        if po["date"] < start:
            continue
        for p, charge in zip(group, spread_fee([p["amount"] for p in group], fee)):
            rows.append(({
                "payment_id": p["txn_id"],
                "merchant_txn_no": p["merchant_txn_no"],
                "settlement_utr": po["narration"],
                "settled_on": po["date"].isoformat(),
                "credited": round(p["amount"] - charge, 2),
                "gross": p["amount"],
                "fee": charge,
                "bank_charges": charge,
                "method": None,
            }, p["order"]))

    for po in short:
        if po["date"] < start:
            continue
        unmatched.append({
            "payment_id": po["ref"], "settlement_utr": po["narration"],
            "settled_on": po["date"].isoformat(), "credited": po["amount"], "gross": po["amount"],
            "reason": (f"Payout ₹{po['amount']:,.2f} doesn't equal any run of unsettled ICICI "
                       f"payments before it (closest ₹{po['closest']:,.2f}) — e.g. a payment "
                       "made outside the store checkout. Nothing will be posted for it."),
        })

    with_invoice = [(b, o) for b, o in rows if o and o["invoice_id"]]
    invoice_cache: dict = {}
    prefetch_invoices(session, headers, [o["invoice_id"] for _, o in with_invoice], invoice_cache)
    posted = posted_references_for(headers, [b["payment_id"] for b, _ in with_invoice])

    proposals = []
    for base, order in rows:
        if not order:
            unmatched.append({**base, "reason": "Paid out, but no order carries this ICICI transaction"})
        elif not order["invoice_id"]:
            unmatched.append({**base, "order_id": order["order_id"],
                              "reason": "Paid out, but the order has no Zoho invoice yet"})
        else:
            proposals.append(build_proposal(base, order, "payout", base["payment_id"] in posted,
                                            session, headers, invoice_cache))

    waiting = [p for p in payments if start <= p["paid_on"] <= end
               and not any(p["txn_id"] == q["txn_id"] for _, g, _ in groups for q in g)]
    if waiting:
        warnings.append(f"{len(waiting)} paid ICICI payment(s) in this range have no payout in the "
                        "bank yet (₹{:,.2f}) — they appear once ICICI pays them out."
                        .format(sum(p["amount"] for p in waiting)))

    return finish_scan(proposals, unmatched, warnings, len(rows),
                       from_date=start.isoformat(), to_date=end.isoformat(),
                       days_covered=(end - start).days + 1)


def _parse(value: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date() if value else None
    except ValueError:
        return None


if __name__ == "__main__":
    # ponytail: self-check of the matcher on the live 1–4 Dec 2026 shape.
    D = lambda d: date(2026, 12, d)
    pay = lambda t, d, a: {"txn_id": t, "paid_on": D(d), "amount": a}
    payments = [pay("a", 1, 5562), pay("b", 1, 6378), pay("c", 1, 3281), pay("d", 2, 2751),
                pay("e", 3, 2781), pay("f", 3, 1941), pay("g", 4, 999)]
    payouts = [{"ref": "x", "date": D(1), "amount": 50001},          # test UPI, no order
               {"ref": "p2", "date": D(2), "amount": 15221},
               {"ref": "p3", "date": D(3), "amount": 2751},
               {"ref": "p4", "date": D(4), "amount": 4722}]
    m, u = match_payouts(payouts, payments)
    assert [(po["ref"], sorted(p["txn_id"] for p in g), fee) for po, g, fee in m] == [
        ("p2", ["a", "b", "c"], 0), ("p3", ["d"], 0), ("p4", ["e", "f"], 0)]
    assert [x["ref"] for x in u] == ["x"]
    # weekend: one payout sweeps two days, with a 1% fee
    m, u = match_payouts([{"ref": "w", "date": D(8), "amount": 99.0}],
                         [pay("s", 6, 60), pay("t", 7, 40)])
    assert m[0][2] == 1.0 and len(m[0][1]) == 2 and not u
    # a payout short by more than a fee never matches
    m, u = match_payouts([{"ref": "z", "date": D(8), "amount": 50}], [pay("s", 7, 100)])
    assert not m and u[0]["closest"] == 100
    assert spread_fee([60, 40], 1.0) == [0.6, 0.4] and round(sum(spread_fee([1, 1, 1], 0.1)), 2) == 0.1
    print("ok")
