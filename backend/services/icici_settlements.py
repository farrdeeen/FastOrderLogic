# services/icici_settlements.py
"""
Settle ICICI Orange PG payments against Zoho invoices — the ICICI twin of
razorpay_settlements, sharing its proposal and apply code.

Payments come from mtm-store's checkout, which keeps `icici_txn`
(merchant_txn_no → order_id) and writes ICICI's txnID into orders.utr_number.
Either key resolves a settled row to its order exactly; no table of our own.

Applying posts a customer payment into Zoho's "ICICI mTm Store" account, with
reference_number = ICICI txnID, which is the idempotency guard.

FEES: if ICICI keeps its charges, settledAmount < txnAmount. The difference goes
to Zoho's bank_charges so the invoice still closes at the amount the customer
paid, and the deposit equals what reached the bank.

API facts verified against the LIVE gateway (2026-11-30), where the PDF spec is
wrong or vague:
  - SETTLEMENTSUMMARY (POST /command, JSON) wants settlementDate as yyyy-MM-dd,
    not the YYYYMMDD the spec says. merchantId + aggregatorID.
  - settlementDetails only reads a FORM post; as JSON it says "merchant Id is
    empty".
  - error_code 039 is how both say "nothing found" — a day with no payout is
    not an error.
  - Signing is HMAC-SHA256 over the sorted non-empty values (same as mtm-store).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from services.razorpay_settlements import (
    build_proposal, finish_scan, load_payment_index, posted_references_for,
)
from services.zoho_reconciliation import prefetch_invoices

logger = logging.getLogger(__name__)

# Zoho's "ICICI mTm Store" bank account.
ICICI_ZOHO_ACCOUNT_ID = "657895000018045002"

MAX_DAYS = 31
DETAIL_PAGE = 100          # ICICI's fixed page size for settlementDetails
NOT_FOUND = {"039"}
OK = {"0", "00", "000", "0000"}


def credentials() -> Optional[dict]:
    """Same env names as mtm-store, so the values can be copied across as-is."""
    c = {k: os.getenv(f"ICICI_{k.upper()}") for k in
         ("base_url", "merchant_id", "aggregator_id", "secure_key")}
    return c if all(c.values()) else None


def secure_hash(fields: dict, key: str) -> str:
    msg = "".join(str(fields[k]) for k in sorted(fields) if fields[k] not in (None, ""))
    return hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()


def _post(session, creds: dict, path: str, fields: dict, form: bool = False) -> dict:
    fields = {k: v for k, v in fields.items() if v not in (None, "")}
    fields["secureHash"] = secure_hash(fields, creds["secure_key"])
    url = creds["base_url"].rstrip("/") + path
    res = (session.post(url, data=fields, timeout=45) if form
           else session.post(url, json=fields, timeout=45))
    try:
        return res.json()
    except ValueError:
        return {"error_code": f"HTTP{res.status_code}", "error_desc": res.text[:200]}


def _code(j: dict) -> str:
    return str(j.get("error_code") or j.get("responseCode") or "")


def _iso(value) -> Optional[str]:
    """ICICI dates come as 28-07-2025, 20250728 or 2025-07-28 depending on the API."""
    s = str(value or "").strip()[:10]
    for fmt in ("%d-%m-%Y", "%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _amt(value) -> float:
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------
# ICICI
# --------------------------------------------------
def fetch_settled_rows(session, creds: dict, start: date, end: date) -> tuple[list[dict], list[str]]:
    """Every transaction settled between start and end, one dict per payment."""
    ids = {"merchantId": creds["merchant_id"], "aggregatorID": creds["aggregator_id"]}
    rows, warnings = [], []
    internal_errors = 0

    day = start
    while day <= end:
        summary = _post(session, creds, "/command", {
            **ids, "settlementDate": day.isoformat(), "transactionType": "SETTLEMENTSUMMARY",
        })
        code = _code(summary)
        if code not in OK:
            if "internal error" in str(summary.get("error_desc") or "").lower():
                internal_errors += 1
            if code not in NOT_FOUND:
                warnings.append(f"ICICI settlement summary for {day} failed: "
                                f"{code} {summary.get('error_desc') or summary.get('respDescription') or ''}".strip())
            day += timedelta(days=1)
            continue

        for payout in summary.get("Payouts") or summary.get("payouts") or []:
            sid = payout.get("settlementID")
            if not sid:
                continue
            last = ""
            while True:
                detail = _post(session, creds, "/settlementDetails", {
                    **ids, "settlementID": sid, "lastTxnID": last,
                }, form=True)
                if _code(detail) not in OK:
                    if _code(detail) not in NOT_FOUND:
                        warnings.append(f"ICICI settlement {sid} details failed: "
                                        f"{_code(detail)} {detail.get('error_desc') or ''}".strip())
                    break
                page = detail.get("Payouts") or detail.get("payouts") or []
                for r in page:
                    rows.append({**r, "_payout_utr": payout.get("utr_no"), "_settlement_id": sid,
                                 "_day": day.isoformat()})
                if len(page) < DETAIL_PAGE:
                    break
                nxt = detail.get("lasttxnID") or detail.get("lastTxnID") or page[-1].get("txnID")
                if not nxt or nxt == last:
                    break
                last = nxt
        day += timedelta(days=1)

    # ICICI answers 039 "Internal error" both for a day with no payout and when
    # its settlement service is broken — so a payout the portal shows can vanish.
    if internal_errors and not rows:
        warnings.append(f"ICICI's settlement API replied 039 'Internal error' for {internal_errors} "
                        "day(s) and returned no payouts. If the ICICI portal shows a settlement in "
                        "this range, ICICI's API is not returning it — raise it with ICICI support.")
    return rows, warnings


# --------------------------------------------------
# OUR SIDE
# --------------------------------------------------
def load_txn_index(db: Session) -> dict:
    """merchant_txn_no → order, from mtm-store's icici_txn."""
    rows = db.execute(text("""
        SELECT t.merchant_txn_no, o.order_id, o.invoice_id, o.invoice_number, o.total_amount
        FROM icici_txn t
        JOIN orders o ON o.order_id = t.order_id
        WHERE t.order_id IS NOT NULL
    """)).fetchall()
    return {
        r.merchant_txn_no: {
            "order_id": r.order_id, "invoice_id": r.invoice_id,
            "invoice_number": r.invoice_number, "order_total": float(r.total_amount or 0),
        }
        for r in rows
    }


# --------------------------------------------------
# SCAN — read only
# --------------------------------------------------
def scan(db: Session, session, creds: dict, headers: dict,
         from_date: Optional[str] = None, to_date: Optional[str] = None) -> dict:
    today = date.today()
    end = _parse(to_date) or today
    start = _parse(from_date) or end
    if start > end:
        start, end = end, start
    if (end - start).days >= MAX_DAYS:
        start = end - timedelta(days=MAX_DAYS - 1)

    raw, warnings = fetch_settled_rows(session, creds, start, end)
    by_txn_no = load_txn_index(db)
    by_utr = load_payment_index(db)["by_utr"]

    rows, seen = [], set()
    for r in raw:
        txn_id = str(r.get("txnID") or "").strip()
        status = str(r.get("txnStatus") or "SUC").upper()
        credited = _amt(r.get("settledAmount"))
        if not txn_id or txn_id in seen or status != "SUC" or credited <= 0:
            continue
        seen.add(txn_id)
        gross = _amt(r.get("txnAmount")) or credited
        rows.append({
            "payment_id": txn_id,
            "merchant_txn_no": r.get("merchantTxnNo"),
            "settlement_utr": r.get("utr_no") or r.get("_payout_utr"),
            "settlement_id": r.get("_settlement_id"),
            "settled_on": _iso(r.get("settlementDate")) or r.get("_day"),
            "credited": credited,
            "gross": gross,
            # What ICICI kept: the gap between paid and settled, whatever the
            # charge fields say — they are only sent to "certified" merchants.
            "fee": round(max(gross - credited, 0), 2),
            "bank_charges": round(max(gross - credited, 0), 2),
            "method": r.get("paymentMode"),
        })

    def _order(row):
        o = by_txn_no.get(row["merchant_txn_no"])
        if o:
            return o, "merchant_txn_no"
        o = by_utr.get(row["payment_id"])
        return (o, "txn_id") if o else (None, None)

    invoice_cache: dict = {}
    matched = [(row, *_order(row)) for row in rows]
    prefetch_invoices(session, headers,
                      [o["invoice_id"] for _, o, _ in matched if o and o["invoice_id"]],
                      invoice_cache)
    posted = posted_references_for(
        headers, [row["payment_id"] for row, o, _ in matched if o and o["invoice_id"]]
    )

    proposals, unmatched = [], []
    for row, order, how in matched:
        if not order:
            unmatched.append({**row, "reason": "No order carries this ICICI transaction"})
        elif not order["invoice_id"]:
            unmatched.append({**row, "order_id": order["order_id"],
                              "reason": "Order has no Zoho invoice yet"})
        else:
            proposals.append(build_proposal(row, order, how, row["payment_id"] in posted,
                                            session, headers, invoice_cache))

    return finish_scan(proposals, unmatched, warnings, len(rows),
                       from_date=start.isoformat(), to_date=end.isoformat(),
                       days_covered=(end - start).days + 1)


def _parse(value: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date() if value else None
    except ValueError:
        return None


if __name__ == "__main__":
    # ponytail: self-check of the pure bits; the HTTP path is verified live.
    assert _iso("28-07-2025") == _iso("20250728") == _iso("2025-07-28 12:00") == "2025-07-28"
    assert _iso("junk") is None
    key = "k"
    assert secure_hash({"b": "2", "a": "1", "c": ""}, key) == hmac.new(b"k", b"12", hashlib.sha256).hexdigest()
    print("ok")
