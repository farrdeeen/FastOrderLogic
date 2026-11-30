# services/razorpay_settlements.py
"""
Settle Razorpay payments against Zoho invoices without the manual Excel round trip.

The old path was: download Razorpay's settlement spreadsheet, import it into the
Zoho "Razorpay (Gateway)" account as statement lines, then match each line inside
Zoho. Matching there is guesswork — the only identifier the imported row carries
is the payer's mobile number in its description.

This reads the same data from Razorpay's recon API, where every row carries its
`pay_…` id. We already store that id in `orders.utr_number` for online orders, so
the match is exact rather than inferred, and the operator confirms it in our app.

Applying posts a **customer payment** deposited into the Razorpay gateway
account. That is deliberately the same object Zoho itself creates when you match
an imported line — 65 of them already sit in that account — so the end state in
the books is identical, only the route differs.

AMOUNTS ARE THE CREDITED (NET) FIGURE. The customer is charged the gateway fee on
top, so what Razorpay settles is exactly the order total: order 05344#05777 is
₹27,550 and the credit is ₹27,550, against a ₹28,200.18 charge. The fee never
touches our side of the books, so it is reported for information only.

⚠️ The Excel import must STOP for any period this covers. Both paths produce a
customer payment, so running them together double-counts every settlement.
"""

from __future__ import annotations

import logging
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from services.zoho_reconciliation import _revert_unpaid_sends, prefetch_invoices

logger = logging.getLogger(__name__)

RAZORPAY_API = "https://api.razorpay.com/v1"
ZOHO_API_BASE = "https://www.zohoapis.in/books/v3"

# Zoho's "Razorpay (Gateway)" bank account — where the deposit lands.
RAZORPAY_ZOHO_ACCOUNT_ID = "657895000010348003"

# Zoho only accepts modes already configured on the org; "Bank Transfer" is one
# of the three in use (alongside Cash and Bank Remittance).
PAYMENT_MODE = "Bank Transfer"

# Zoho refuses a payment against these.
INVOICE_UNPAYABLE = {"draft", "void"}

AMOUNT_TOLERANCE = 1.0

# Each fallback costs one Razorpay call; enough for a normal day, bounded so a
# wide back-scan cannot turn into hundreds of requests.
MAX_RRN_LOOKUPS = 80

# Above this many candidates, paging Zoho's payment history beats asking about
# each reference individually.
SMALL_SCAN_REFS = 25


def _paise(value) -> float:
    return round((value or 0) / 100.0, 2)


# --------------------------------------------------
# RAZORPAY
# --------------------------------------------------
MAX_DAY_QUERIES = 7


def fetch_recon_rows(session, auth, months: int = 2,
                     from_date: Optional[str] = None) -> tuple[list[dict], list[str]]:
    """
    The settlement recon report — the same content as the downloaded spreadsheet.

    Razorpay takes year/month, and also an optional `day`. For the everyday case
    — a cutover of today, so only today's settlements matter — asking for the
    single day returns 4 rows in 0.6s where the month returns 25 in 1.0s and
    everything but today is then discarded. Short ranges are fetched a day at a
    time; anything longer falls back to whole months, since a day per request
    stops being a saving.
    """
    rows, warnings = [], []
    today = date.today()

    if from_date:
        try:
            start = datetime.strptime(from_date, "%Y-%m-%d").date()
        except ValueError:
            start = None
        if start and 0 <= (today - start).days < MAX_DAY_QUERIES:
            day = start
            while day <= today:
                res = session.get(
                    f"{RAZORPAY_API}/settlements/recon/combined",
                    auth=auth,
                    params={"year": day.year, "month": day.month, "day": day.day,
                            "count": 1000},
                    timeout=60,
                )
                if res.ok:
                    rows.extend(res.json().get("items") or [])
                else:
                    warnings.append(
                        f"Razorpay recon for {day} failed: HTTP {res.status_code}"
                    )
                day += timedelta(days=1)
            return rows, warnings

    for back in range(months):
        month = today.month - back
        year = today.year
        while month <= 0:
            month += 12
            year -= 1

        res = session.get(
            f"{RAZORPAY_API}/settlements/recon/combined",
            auth=auth,
            params={"year": year, "month": month, "count": 1000},
            timeout=60,
        )
        if not res.ok:
            warnings.append(
                f"Razorpay recon for {year}-{month:02d} failed: HTTP {res.status_code}"
            )
            continue
        rows.extend(res.json().get("items") or [])

    return rows, warnings


# --------------------------------------------------
# OUR SIDE
# --------------------------------------------------
def load_payment_index(db: Session) -> dict:
    """
    Orders keyed two ways, because we store two different Razorpay references.

    Wix and dashboard-recorded orders carry the `pay_…` id. But an order paid
    through a WhatsApp payment link is written by the razorpay webhook, and that
    stores `acquirer_data.rrn` — the 12-digit bank UTR — not the payment id. Most
    AI_ASSISTANT orders are that second kind, so a pay_-id-only index misses
    them entirely and reports their settlements as unmatched.
    """
    rows = db.execute(
        text("""
            SELECT order_id, utr_number, invoice_id, invoice_number,
                   total_amount, created_at
            FROM orders
            WHERE utr_number IS NOT NULL AND utr_number <> ''
        """)
    ).fetchall()

    by_pay, by_utr = {}, {}
    for r in rows:
        order = {
            "order_id": r.order_id,
            "invoice_id": r.invoice_id,
            "invoice_number": r.invoice_number,
            "order_total": float(r.total_amount or 0),
        }
        # utr_number is free text: stray spaces, and split payments recorded as
        # several comma-separated references on one order.
        for part in (r.utr_number or "").split(","):
            part = part.strip()
            if not part:
                continue
            if part.startswith("pay_"):
                by_pay[part] = order
            elif any(ch.isdigit() for ch in part):
                by_utr[part] = order

    return {"by_pay": by_pay, "by_utr": by_utr}


def payment_rrns(auth, pay_ids, workers: int = 8) -> dict:
    """RRNs for many payments at once.

    Each lookup is only ~0.08s, but they were issued one per unmatched row in
    series, behind everything else in the scan. Pure network wait, so a small
    pool collapses it. Each worker gets its own Session — requests.Session is
    not safe to share across threads.
    """
    ids = [p for p in dict.fromkeys(pay_ids) if p]
    if not ids:
        return {}

    def _one(pay_id):
        with requests.Session() as own:
            return pay_id, payment_rrn(own, auth, pay_id)

    with ThreadPoolExecutor(max_workers=min(workers, len(ids))) as pool:
        return {k: v for k, v in pool.map(_one, ids)}


def payment_rrn(session, auth, pay_id: str) -> Optional[str]:
    """The bank reference behind a Razorpay payment, as the webhook records it."""
    try:
        res = session.get(f"{RAZORPAY_API}/payments/{pay_id}", auth=auth, timeout=30)
        if not res.ok:
            return None
        acquirer = res.json().get("acquirer_data") or {}
        return (
            acquirer.get("rrn")
            or acquirer.get("upi_transaction_id")
            or acquirer.get("bank_transaction_id")
        )
    except Exception as exc:
        logger.warning("RRN lookup failed for %s: %s", pay_id, exc)
        return None


# --------------------------------------------------
# ZOHO
# --------------------------------------------------
def _zoho_get(session, url, headers, params=None) -> dict:
    res = session.get(url, headers=headers, params=params or {}, timeout=30)
    try:
        return res.json()
    except ValueError:
        logger.error("Zoho non-JSON for %s: %s", url, res.text[:200])
        return {"code": -1, "message": "Invalid response from Zoho"}


def existing_payment(session, headers, pay_id: str) -> Optional[dict]:
    """
    Has this Razorpay payment already been posted?

    reference_number carries the pay_ id and Zoho honours it as an exact filter,
    so this is the idempotency guard: a re-run, a double click, or an overlapping
    month window can never post the same settlement twice.

    Used one-at-a-time only at apply time. The scan uses load_posted_references()
    instead — see there for why.
    """
    j = _zoho_get(
        session, f"{ZOHO_API_BASE}/customerpayments", headers,
        {"reference_number": pay_id},
    )
    payments = j.get("customerpayments") or []
    return payments[0] if payments else None


def posted_references_for(headers, pay_ids, workers: int = 8) -> set:
    """Which of these references already exist on a Zoho customer payment."""
    ids = [p for p in dict.fromkeys(pay_ids) if p]
    if not ids:
        return set()

    def _one(pay_id):
        with requests.Session() as own:
            return pay_id, existing_payment(own, headers, pay_id) is not None

    with ThreadPoolExecutor(max_workers=min(workers, len(ids))) as pool:
        return {pid for pid, found in pool.map(_one, ids) if found}


def load_posted_references(session, headers, max_pages: int = 6) -> tuple[set, bool]:
    """
    Every reference_number already on a customer payment, in a handful of calls.

    Checking each settlement individually meant one request per row, and a couple
    of months of settlements is enough to hit Zoho's rate limit. Throttled
    requests come back as errors, which the caller cannot tell apart from "not
    found" — so a rate-limited scan quietly reported healthy invoices as missing.
    Bulk-loading trades ~200 requests for ~6.

    Returns (references, complete). `complete` is False if we stopped early,
    which means "not in this set" no longer proves "not posted".
    """
    refs, complete = set(), True

    for page in range(1, max_pages + 1):
        j = _zoho_get(
            session, f"{ZOHO_API_BASE}/customerpayments", headers,
            {"per_page": 200, "page": page, "sort_column": "date", "sort_order": "D"},
        )
        if j.get("code") != 0:
            logger.warning("customerpayments page %s failed: %s", page, j.get("message"))
            complete = False
            break

        for p in j.get("customerpayments") or []:
            ref = (p.get("reference_number") or "").strip()
            if ref:
                refs.add(ref)

        if not (j.get("page_context") or {}).get("has_more_page"):
            break
    else:
        complete = False  # ran out of pages before Zoho ran out of payments

    return refs, complete


def fetch_invoice(session, headers, invoice_id: str, cache: dict) -> tuple[Optional[dict], bool]:
    """
    Returns (invoice, ok). `ok` is False when the lookup itself failed — a
    rate-limited or erroring call must never be reported as a deleted invoice.
    """
    if invoice_id in cache:
        return cache[invoice_id], True

    j = _zoho_get(session, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
    if j.get("code") == 0 and "invoice" in j:
        cache[invoice_id] = j["invoice"]
        return j["invoice"], True

    # Zoho uses code 1002/"not found"-ish for a genuinely absent record; anything
    # else (rate limit, auth, 5xx) is a transport problem, not a missing invoice.
    message = str(j.get("message") or "").lower()
    genuinely_missing = "not" in message and ("exist" in message or "found" in message)
    if genuinely_missing:
        cache[invoice_id] = None
        return None, True

    logger.warning("Invoice lookup failed for %s: %s", invoice_id, j.get("message"))
    return None, False


# --------------------------------------------------
# SCAN — read only
# --------------------------------------------------
def scan(db: Session, session, auth, headers: dict, months: int = 2,
         from_date: Optional[str] = None) -> dict:
    """`from_date` (YYYY-MM-DD) hides settlements settled before it — set it to
    the cutover day so anything already reconciled from the Excel never shows."""
    # A cutover of today makes the previous month pure waste — a ~1.1s fetch and
    # a thousand rows discarded a moment later. Narrow the window to the months
    # the cutoff can actually reach.
    if from_date:
        try:
            cut = datetime.strptime(from_date, "%Y-%m-%d").date()
            today = date.today()
            months = max(1, min(months, (today.year - cut.year) * 12 + today.month - cut.month + 1))
        except ValueError:
            pass

    rows, warnings = fetch_recon_rows(session, auth, months, from_date)
    index = load_payment_index(db)
    invoice_cache: dict = {}

    # Resolve every bank reference this scan could need in one concurrent burst,
    # before the loop, instead of one blocking call per unmatched row.
    def _needs_rrn(row):
        if row.get("type") != "payment" or _paise(row.get("credit")) <= 0:
            return False
        pid = row.get("payment_id") or row.get("entity_id")
        if not pid or pid in index["by_pay"]:
            return False
        at = row.get("settled_at")
        if from_date and at and datetime.fromtimestamp(at).strftime("%Y-%m-%d") < from_date:
            return False
        return True

    rrn_map = payment_rrns(
        auth,
        [(r.get("payment_id") or r.get("entity_id")) for r in rows if _needs_rrn(r)][:MAX_RRN_LOOKUPS],
    )

    # Warm every invoice this scan will look at, concurrently. Serially these
    # were ~0.27s each and dominated a wide back-scan; the cache they land in is
    # the one fetch_invoice reads, so the loop below is unchanged.
    def _candidate_invoice(row):
        pid = row.get("payment_id") or row.get("entity_id")
        order = index["by_pay"].get(pid) or index["by_utr"].get(
            str(rrn_map.get(pid) or "").strip()
        )
        return (order or {}).get("invoice_id")

    prefetch_invoices(
        session, headers,
        [i for i in (_candidate_invoice(r) for r in rows if r.get("type") == "payment") if i],
        invoice_cache,
    )

    # For a day's worth of settlements, asking Zoho about each reference in
    # parallel costs a fraction of paging the whole payment history (6 pages at
    # ~0.8s each). Bulk paging still wins on a wide back-scan.
    candidate_ids = [
        (r.get("payment_id") or r.get("entity_id"))
        for r in rows if r.get("type") == "payment" and _candidate_invoice(r)
    ]
    if len(candidate_ids) <= SMALL_SCAN_REFS:
        posted_refs, refs_complete = posted_references_for(headers, candidate_ids), True
    else:
        posted_refs, refs_complete = load_posted_references(session, headers)
    if not refs_complete:
        warnings.append(
            "Could not read the full customer-payment history, so 'already in Zoho' "
            "may be understated. Apply re-checks each one individually, so nothing "
            "can double-post — but review before posting in bulk."
        )

    proposals, unmatched = [], []
    seen_pay_ids = set()
    rrn_lookups = 0

    for row in rows:
        if row.get("type") != "payment":
            continue

        pay_id = row.get("payment_id") or row.get("entity_id")
        if not pay_id or pay_id in seen_pay_ids:
            continue
        seen_pay_ids.add(pay_id)

        credited = _paise(row.get("credit"))
        if credited <= 0:
            # Not settled to the bank yet, or a refund/adjustment row.
            continue

        settled_at = row.get("settled_at")
        settled_date = (
            datetime.fromtimestamp(settled_at).strftime("%Y-%m-%d")
            if settled_at else None
        )

        # Everything settled before the cutover was reconciled from the
        # spreadsheet. Dropped outright rather than shown as blocked — they are
        # not decisions, just noise. Undated rows are kept so nothing vanishes.
        if from_date and settled_date and settled_date < from_date:
            continue

        base = {
            "payment_id": pay_id,
            "settlement_utr": row.get("settlement_utr"),
            "settled_on": settled_date,
            "credited": credited,
            "gross": _paise(row.get("amount")),
            "fee": _paise(row.get("fee")),
            "method": row.get("method"),
        }

        order = index["by_pay"].get(pay_id)
        matched_by = "payment_id"

        # Fall back to the bank reference. Costs one Razorpay call, so it only
        # runs for rows the payment id could not resolve, and is capped so a
        # wide scan cannot turn into hundreds of requests.
        if not order:
            rrn = rrn_map.get(pay_id)
            if rrn:
                order = index["by_utr"].get(str(rrn).strip())
                base["rrn"] = rrn
                if order:
                    matched_by = "utr"

        if not order:
            unmatched.append({
                **base,
                "reason": "No order carries this payment id or its bank reference",
            })
            continue

        if not order["invoice_id"]:
            unmatched.append({
                **base,
                "order_id": order["order_id"],
                "reason": "Order has no Zoho invoice yet",
            })
            continue

        proposals.append(build_proposal(
            base, order, matched_by, pay_id in posted_refs,
            session, headers, invoice_cache,
        ))

    return finish_scan(proposals, unmatched, warnings, len(seen_pay_ids),
                       months_covered=months, from_date=from_date)


def build_proposal(base: dict, order: dict, matched_by: str, already: bool,
                   session, headers: dict, invoice_cache: dict) -> dict:
    """
    One matched settlement → a proposal row, with every reason it cannot be
    posted. Shared by every gateway: `base` carries `credited` and, where the
    gateway kept its fee, `bank_charges` — the invoice is settled by the two
    together, so that sum is what is compared against the balance.
    """
    # Already-posted settlements need no invoice lookup at all, which is what
    # keeps the whole scan inside Zoho's rate limit: most rows in any given
    # window were reconciled long ago.
    invoice, lookup_ok = (None, True) if already else fetch_invoice(
        session, headers, order["invoice_id"], invoice_cache
    )
    settles = round(base["credited"] + float(base.get("bank_charges") or 0), 2)

    p = {
        **base,
        "matched_by": matched_by,
        "order_id": order["order_id"],
        "invoice_id": order["invoice_id"],
        "invoice_number": order["invoice_number"],
        "order_total": order["order_total"],
        "blocked": None,
        "notes": [],
    }

    if already:
        p["blocked"] = "already_posted"
        p["notes"].append("Already posted to Zoho against this payment id.")
    elif not lookup_ok:
        p["blocked"] = "lookup_failed"
        p["notes"].append(
            "Could not read the invoice from Zoho just now — likely rate limited. "
            "Scan again in a minute."
        )
    elif not invoice:
        p["blocked"] = "invoice_missing"
        p["notes"].append("The order's invoice no longer exists in Zoho.")
    else:
        p["invoice_status"] = invoice.get("status")
        p["invoice_balance"] = float(invoice.get("balance") or 0)
        p["customer_id"] = invoice.get("customer_id")
        p["customer_name"] = invoice.get("customer_name")
        # Same as the bank recon rows: the invoice is already fetched, so
        # showing its lines here costs nothing and saves opening the editor
        # just to check whether the items are right.
        p["invoice_items"] = [
            {
                "name": li.get("name"),
                "quantity": li.get("quantity"),
                "amount": round(
                    float(li.get("rate") or 0) * float(li.get("quantity") or 0)
                    * (1 + float(li.get("tax_percentage") or 0) / 100), 2
                ),
            }
            for li in (invoice.get("line_items") or [])
        ]

        if invoice.get("status") in INVOICE_UNPAYABLE:
            p["blocked"] = "draft"
            p["notes"].append(
                f"Invoice is {invoice.get('status')} — mark it sent before a payment can be applied."
            )
        elif p["invoice_balance"] <= 0:
            p["blocked"] = "already_paid"
            p["notes"].append("Invoice already has a zero balance.")

        delta = round(settles - p["invoice_balance"], 2)
        p["balance_delta"] = delta
        if not p["blocked"] and abs(delta) > AMOUNT_TOLERANCE:
            p["notes"].append(
                f"Credited amount differs from the invoice balance by ₹{abs(delta):,.2f} — "
                f"only ₹{min(settles, p['invoice_balance']):,.2f} will be applied."
            )

    # The gateway's own id is stored verbatim on the order, so a hit is
    # exact. Amount only downgrades it when it disagrees.
    p["confidence"] = (
        "high"
        if not p["blocked"] and abs(p.get("balance_delta") or 0) <= AMOUNT_TOLERANCE
        else "review"
    )
    return p


def finish_scan(proposals: list, unmatched: list, warnings: list, recon_rows: int,
                **extra) -> dict:
    proposals.sort(key=lambda p: (bool(p["blocked"]), p["confidence"] != "high",
                                  p["settled_on"] or ""))
    return {
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        **extra,
        "proposals": proposals,
        "unmatched": unmatched,
        "warnings": warnings,
        "summary": {
            "recon_rows": recon_rows,
            "proposed": len(proposals),
            "ready": sum(1 for p in proposals if p["confidence"] == "high" and not p["blocked"]),
            "needs_review": sum(1 for p in proposals if p["confidence"] == "review" and not p["blocked"]),
            "blocked": sum(1 for p in proposals if p["blocked"]),
            "already_posted": sum(1 for p in proposals if p["blocked"] == "already_posted"),
            "unmatched": len(unmatched),
        },
    }


# --------------------------------------------------
# APPLY — the only path that writes
# --------------------------------------------------
def apply_payments(session, headers: dict, selections: Iterable[dict],
                   mark_sent: bool = False,
                   account_id: str = RAZORPAY_ZOHO_ACCOUNT_ID,
                   label: str = "Razorpay") -> dict:
    """
    Post each selected settlement as a customer payment into the gateway account.

    Amounts are never taken on trust from the caller: the invoice is re-read here
    and what gets applied is clamped to its outstanding balance, so a stale
    screen cannot overpay an invoice.

    Marking a draft sent is a real change to the books and only ever a step
    towards attaching the payment, so any invoice this call sends but fails to
    pay is put back to draft — see zoho_reconciliation._revert_unpaid_sends.
    """
    results = []
    moved_to_sent: set = set()
    paid_ok: set = set()

    for sel in selections:
        pay_id = sel.get("payment_id")
        invoice_id = sel.get("invoice_id")
        credited = float(sel.get("credited") or 0)
        # A gateway that keeps its fee settles less than the customer paid. The
        # invoice is still settled in full: the fee goes to Zoho's bank_charges,
        # so the deposit itself still equals what reached the bank.
        bank_charges = round(max(float(sel.get("bank_charges") or 0), 0), 2)

        if not pay_id or not invoice_id or credited <= 0:
            results.append({"payment_id": pay_id, "ok": False,
                            "error": "payment_id, invoice_id and a positive amount are required"})
            continue

        # Re-check idempotency at apply time, not just at scan time — the scan
        # may be minutes old and another operator may have posted it since.
        if existing_payment(session, headers, pay_id):
            results.append({"payment_id": pay_id, "ok": False, "skipped": True,
                            "message": "Already posted to Zoho — skipped."})
            continue

        j = _zoho_get(session, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
        invoice = j.get("invoice")
        if not invoice:
            results.append({"payment_id": pay_id, "ok": False,
                            "error": "Invoice not found in Zoho"})
            continue

        if invoice.get("status") in INVOICE_UNPAYABLE:
            if not (mark_sent and invoice.get("status") == "draft"):
                results.append({"payment_id": pay_id, "ok": False,
                                "error": f"Invoice is {invoice.get('status')}; Zoho will not accept a payment"})
                continue
            sent = session.post(f"{ZOHO_API_BASE}/invoices/{invoice_id}/status/sent",
                                headers=headers, timeout=30)
            try:
                # Only a real draft -> sent transition is ours to undo.
                if sent.json().get("code") == 0:
                    moved_to_sent.add(invoice_id)
            except ValueError:
                pass
            invoice = (_zoho_get(session, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
                       .get("invoice") or invoice)

        balance = float(invoice.get("balance") or 0)
        if balance <= 0:
            results.append({"payment_id": pay_id, "ok": False,
                            "error": "Invoice already has a zero balance"})
            continue

        applied = round(min(credited + bank_charges, balance), 2)

        payload = {
            "customer_id": invoice.get("customer_id"),
            "payment_mode": PAYMENT_MODE,
            "amount": applied,
            "date": sel.get("settled_on") or date.today().strftime("%Y-%m-%d"),
            "account_id": account_id,
            "reference_number": pay_id,
            "description": f"{label} settlement {sel.get('settlement_utr') or ''}".strip(),
            "invoices": [{"invoice_id": invoice_id, "amount_applied": applied}],
        }
        # Clamped with the payment: never more fee than the amount applied.
        if bank_charges and applied > bank_charges:
            payload["bank_charges"] = bank_charges

        res = session.post(f"{ZOHO_API_BASE}/customerpayments", headers=headers,
                           json=payload, timeout=30)
        try:
            body = res.json()
        except ValueError:
            body = {"code": -1, "message": res.text[:200]}

        ok = "payment" in body
        if ok:
            paid_ok.add(invoice_id)
        else:
            logger.error("%s payment post failed for %s: %s", label, pay_id, body)

        results.append({
            "payment_id": pay_id,
            "invoice_id": invoice_id,
            "ok": ok,
            "applied": applied if ok else None,
            "zoho_payment": (body.get("payment") or {}).get("payment_number") if ok else None,
            "message": body.get("message"),
        })

    reverted = _revert_unpaid_sends(session, headers, moved_to_sent - paid_ok)

    return {
        "posted": sum(1 for r in results if r.get("ok")),
        "skipped": sum(1 for r in results if r.get("skipped")),
        "failed": sum(1 for r in results if not r.get("ok") and not r.get("skipped")),
        "results": results,
        "reverted_to_draft": reverted,
    }
