# services/zoho_reconciliation.py
"""
Match Zoho Books bank-feed lines against the invoices we raised from orders.

Zoho's own suggestion endpoint (GET /banktransactions/uncategorized/{id}/match)
ranks candidates by amount proximity and nothing else, which is useless here: it
offered ₹0.80 and ₹0.49 invoices for a ₹2,124 deposit. So we resolve the invoice
ourselves — from the UTR for the two banks, from the payer's mobile for Razorpay
— and hand Zoho the exact invoice to match against.

Amount is never the primary key. Order 00117#05821 was invoiced ₹2,400 and
credited ₹2,124; only the UTR tied them together.

Nothing in scan() writes to Zoho. apply() is the only side-effecting path.
"""

from __future__ import annotations

import logging
import re
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Iterable, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

ZOHO_API_BASE = "https://www.zohoapis.in/books/v3"

# --------------------------------------------------
# ACCOUNTS
#
# `inbound` is the value of debit_or_credit for money ARRIVING from a customer,
# and it is `debit` on every account — including the two banks.
#
# That reads backwards next to a bank statement, where an incoming payment is
# called a credit. Zoho reports the ACCOUNTING direction instead: a bank account
# is an asset, and an asset increasing is a debit. The feeds confirm it
# unambiguously — on ICICI every "Payment from Ph/…" row is `debit` while every
# refund ("ragniRefund", "shyamRefund") and the court-order deduction are
# `credit`; on Axis the monthly balance charges and the GST on them are `credit`.
#
# Axis and ICICI were originally configured as "credit", which silently inverted
# both: the scan considered only outgoing money and could never match a customer
# payment on either bank. Razorpay was correct by accident.
#
# Accounts are resolved by name at scan time rather than by hardcoded id, so a
# rebuilt feed connection does not silently stop the matcher.
# --------------------------------------------------
ACCOUNTS = [
    {"key": "axis",     "name": "Axis Bank",          "match_by": "utr",    "inbound": "debit"},
    {"key": "icici",    "name": "ICICI BANK 828",     "match_by": "utr",    "inbound": "debit"},
    {"key": "razorpay", "name": "Razorpay (Gateway)", "match_by": "mobile", "inbound": "debit"},
]

# UTRs sit inside the description and the position varies by payment rail:
#   ICICI  INF/INFT/<utr>/...   MMT/IMPS/<utr>/...   UPI/<utr>/...
#   Axis   UPI/P2A/<rrn>/...    and also in reference_number as a 62… ref
# So pull every digit run of plausible length and let the exact DB match decide.
# Leading zeros matter — 045401871991 is a real UTR — so these stay strings.
DIGIT_RUN_RE = re.compile(r"\d{9,22}")
MOBILE_RE = re.compile(r"(\d{10})(?!\d)")

# Payments can land days after the order; quote a generous window when using the
# weaker mobile key so an old order does not steal a recent payment.
MOBILE_MATCH_WINDOW_DAYS = 45

# Rupee tolerance below which an amount difference is treated as "same".
# Deliberately loose: gateway fees and TDS routinely shave a few hundred off.
AMOUNT_EXACT_TOLERANCE = 1.0


# --------------------------------------------------
# ORDER-SIDE KEYS
# --------------------------------------------------
def _clean_utrs(raw: Optional[str]) -> list[str]:
    """
    orders.utr_number is free text typed by staff and holds three kinds of junk:
      - the literal string "Mark as Paid"
      - Razorpay payment ids ("pay_TM4pEB5h8v4Zep"), which never appear in a feed
      - several UTRs comma-separated, for orders paid in parts
    """
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part.lower().startswith("pay_"):
            continue
        if not any(ch.isdigit() for ch in part):
            continue
        out.append(part)
    return out


def _normalize_mobile(raw: Optional[str]) -> Optional[str]:
    """Reduce any Indian mobile spelling to its bare 10 digits."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) >= 10:
        return digits[-10:]
    return None


def load_order_index(db: Session) -> dict:
    """
    Every order that already carries a Zoho invoice, keyed by UTR and by mobile.

    Loaded whole rather than queried per transaction: this is ~1.9k rows on prod,
    so one round trip beats N.
    """
    rows = db.execute(
        text("""
            SELECT o.order_id,
                   o.invoice_id,
                   o.invoice_number,
                   o.total_amount,
                   o.utr_number,
                   o.created_at,
                   o.payment_status,
                   COALESCE(c.mobile, oc.mobile) AS mobile
            FROM orders o
            LEFT JOIN customer c          ON c.customer_id = o.customer_id
            LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
            WHERE o.invoice_id IS NOT NULL
              AND o.invoice_id <> ''
        """)
    ).fetchall()

    by_utr: dict[str, list[dict]] = {}
    by_mobile: dict[str, list[dict]] = {}

    for r in rows:
        order = {
            "order_id": r.order_id,
            "invoice_id": r.invoice_id,
            "invoice_number": r.invoice_number,
            "total_amount": float(r.total_amount or 0),
            "created_at": r.created_at,
            "payment_status": r.payment_status,
            "mobile": _normalize_mobile(r.mobile),
        }
        for utr in _clean_utrs(r.utr_number):
            by_utr.setdefault(utr, []).append(order)
        if order["mobile"]:
            by_mobile.setdefault(order["mobile"], []).append(order)

    return {"by_utr": by_utr, "by_mobile": by_mobile, "order_count": len(rows)}


# --------------------------------------------------
# FEED-SIDE KEYS
# --------------------------------------------------
def transaction_utr_keys(txn: dict) -> list[str]:
    keys: list[str] = []

    ref = (txn.get("reference_number") or "").strip()
    # Axis puts a usable 62… reference here; ICICI puts its own S… id, which
    # simply will not match anything and costs nothing to try.
    if ref and ref.lower() != "null":
        keys.append(ref)

    keys.extend(DIGIT_RUN_RE.findall(txn.get("description") or ""))

    seen, unique = set(), []
    for k in keys:
        if k not in seen:
            seen.add(k)
            unique.append(k)
    return unique


def transaction_mobile_keys(txn: dict) -> list[str]:
    """Razorpay writes the payer's bare mobile into description; payee is email."""
    found = []
    for field in (txn.get("description"), txn.get("payee")):
        for m in MOBILE_RE.findall(re.sub(r"\D", " ", field or "")):
            if m not in found:
                found.append(m)
    return found


# --------------------------------------------------
# ZOHO READS
# --------------------------------------------------
def _get(session, url, headers, params=None) -> dict:
    res = session.get(url, headers=headers, params=params or {}, timeout=30)
    try:
        return res.json()
    except ValueError:
        logger.error("Zoho returned non-JSON for %s: %s", url, res.text[:300])
        return {"code": -1, "message": "Invalid response from Zoho"}


def resolve_accounts(session, headers) -> tuple[list[dict], list[str]]:
    """Attach live account_ids to the configured accounts, by name."""
    j = _get(session, f"{ZOHO_API_BASE}/bankaccounts", headers)
    if j.get("code") != 0:
        return [], [f"Could not list bank accounts: {j.get('message')}"]

    live = j.get("bankaccounts", [])
    by_name = {(a.get("account_name") or "").strip().lower(): a for a in live}

    resolved, warnings = [], []
    for cfg in ACCOUNTS:
        acct = by_name.get(cfg["name"].strip().lower())
        if not acct:
            # Fall back to a contains match so a renamed account still works.
            candidates = [
                a for name, a in by_name.items()
                if cfg["name"].split()[0].lower() in name
            ]
            acct = candidates[0] if len(candidates) == 1 else None

        if not acct:
            warnings.append(
                f"Bank account '{cfg['name']}' not found in Zoho — skipped."
            )
            continue

        # Zoho exposes no way to TRIGGER a feed refresh (every candidate endpoint
        # 404s), so the next best thing is telling the operator how stale the
        # data is — they refresh in Zoho by hand and scan again. The date only
        # appears on the account detail, not in the list, hence the extra GET.
        detail = _get(session, f"{ZOHO_API_BASE}/bankaccounts/{acct['account_id']}", headers)
        last_refresh = (detail.get("bankaccount") or {}).get("feeds_last_refresh_date") or None

        resolved.append({
            **cfg,
            "account_id": acct["account_id"],
            "live_name": acct.get("account_name"),
            "uncategorized": acct.get("uncategorized_transactions"),
            "feeds_last_refresh_date": last_refresh,
        })

    return resolved, warnings


def fetch_uncategorized(session, headers, account_id: str, max_pages: int = 5) -> list[dict]:
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        j = _get(
            session,
            f"{ZOHO_API_BASE}/banktransactions",
            headers,
            {
                "account_id": account_id,
                "filter_by": "Status.Uncategorized",
                "per_page": 200,
                "page": page,
            },
        )
        if j.get("code") != 0:
            logger.warning("Uncategorized fetch failed for %s: %s", account_id, j.get("message"))
            break
        out.extend(j.get("banktransactions", []))
        if not (j.get("page_context") or {}).get("has_more_page"):
            break
    return out


def fetch_invoice(session, headers, invoice_id: str, cache: dict) -> Optional[dict]:
    if invoice_id in cache:
        return cache[invoice_id]
    j = _get(session, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
    inv = j.get("invoice") if j.get("code") == 0 else None
    cache[invoice_id] = inv
    return inv


def prefetch_invoices(session, headers, invoice_ids, cache: dict, workers: int = 8) -> None:
    """
    Warm the cache concurrently.

    One invoice takes ~0.27s, which is fine alone and ruinous forty times in a
    row — that serial chain was most of the scan's wall time. The work is pure
    network wait, so widening it is nearly free. Results land in the same cache
    fetch_invoice reads, so the evaluation loop below stays sequential and
    simple.

    requests.Session is not thread-safe for concurrent use, so each worker gets
    its own; the caller's session is left alone.
    """
    todo = [i for i in dict.fromkeys(invoice_ids) if i and i not in cache]
    if not todo:
        return

    def _one(invoice_id):
        with requests.Session() as own:
            j = _get(own, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
            return invoice_id, (j.get("invoice") if j.get("code") == 0 else None)

    with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as pool:
        for invoice_id, invoice in pool.map(_one, todo):
            cache[invoice_id] = invoice


# --------------------------------------------------
# MATCHING
# --------------------------------------------------
def _pick_by_amount_and_date(orders: list[dict], amount: float, txn_date) -> tuple[Optional[dict], str]:
    """
    Disambiguate several orders sharing one key (same mobile ordering twice).
    Amount is the tiebreak here — unlike the UTR path, where it is only advisory.
    """
    if len(orders) == 1:
        return orders[0], "single"

    exact = [o for o in orders if abs(o["total_amount"] - amount) <= AMOUNT_EXACT_TOLERANCE]
    if len(exact) == 1:
        return exact[0], "amount"

    pool = exact or orders
    if txn_date:
        dated = [o for o in pool if o.get("created_at")]
        if dated:
            nearest = min(dated, key=lambda o: abs((o["created_at"].date() - txn_date).days))
            if abs((nearest["created_at"].date() - txn_date).days) <= MOBILE_MATCH_WINDOW_DAYS:
                return nearest, "nearest_date"

    return None, "ambiguous"


def _parse_date(value: Optional[str]):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date() if value else None
    except ValueError:
        return None


def _evaluate(txn: dict, account: dict, order: dict, matched_by: str, matched_key: str,
              how: str, session, headers, invoice_cache: dict) -> dict:
    amount = float(txn.get("amount") or 0)
    invoice = fetch_invoice(session, headers, order["invoice_id"], invoice_cache)

    proposal = {
        "transaction_id": txn.get("transaction_id"),
        "account": account["key"],
        "account_id": account["account_id"],
        "account_name": account["live_name"],
        "date": txn.get("date"),
        "amount": amount,
        "description": txn.get("description"),
        "reference_number": txn.get("reference_number"),
        "payee": txn.get("payee"),
        "matched_by": matched_by,
        "matched_key": matched_key,
        "resolution": how,
        "order_id": order["order_id"],
        "invoice_id": order["invoice_id"],
        "invoice_number": order["invoice_number"],
        "order_total": order["total_amount"],
        "amount_delta": round(amount - order["total_amount"], 2),
        "blocked": None,
        "notes": [],
    }

    if not invoice:
        proposal["blocked"] = "invoice_missing"
        proposal["notes"].append("Invoice id on the order no longer exists in Zoho.")
        proposal["confidence"] = "review"
        return proposal

    balance = float(invoice.get("balance") or 0)
    # Carried on the proposal so the operator can judge "is this the right
    # invoice, and are the items right?" from the list itself. The invoice is
    # already fetched here, so this costs nothing extra.
    proposal["invoice_items"] = [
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
    proposal["invoice_status"] = invoice.get("status")
    proposal["invoice_balance"] = balance
    proposal["invoice_total"] = invoice.get("total")

    # What Zoho actually settles against is the invoice balance, not the order
    # total, and the two drift: order 05344#05777 totals ₹27,550 in our DB but
    # its Zoho invoice is ₹28,200. Comparing against the order alone reported a
    # ₹0 delta on what is really a ₹650 short payment.
    proposal["balance_delta"] = round(amount - balance, 2) if balance else None

    # Zoho will not apply a payment to a draft. Our create_invoice leaves every
    # invoice in draft, so this is the common case, not the edge case.
    if invoice.get("status") == "draft":
        proposal["blocked"] = "draft"
        proposal["notes"].append(
            "Invoice is still a draft — it must be marked sent before Zoho will match a payment."
        )
    elif float(invoice.get("balance") or 0) <= 0:
        proposal["blocked"] = "already_paid"
        proposal["notes"].append("Invoice already has a zero balance.")

    balance_off = (
        proposal["balance_delta"] is not None
        and abs(proposal["balance_delta"]) > AMOUNT_EXACT_TOLERANCE
    )

    # A UTR is a bank-issued unique reference, so an exact hit stays strong
    # evidence even when the amount differs — fees and TDS routinely change it.
    # A mobile number is a much weaker key, and there the amount is the only
    # corroboration we have, so it has to line up with the outstanding balance.
    if matched_by == "utr" and how == "single":
        proposal["confidence"] = "high"
    elif matched_by == "mobile" and how in ("single", "amount") and not balance_off:
        proposal["confidence"] = "high"
    else:
        proposal["confidence"] = "review"

    if balance_off:
        delta = proposal["balance_delta"]
        proposal["notes"].append(
            f"{'Over' if delta > 0 else 'Short'} against the invoice balance by "
            f"₹{abs(delta):,.2f} — Zoho will leave the rest {'unapplied' if delta > 0 else 'outstanding'}."
        )
    elif abs(proposal["amount_delta"]) > AMOUNT_EXACT_TOLERANCE:
        proposal["notes"].append(
            f"Differs from the order total by ₹{proposal['amount_delta']:,.2f}."
        )

    return proposal


def _group_split_payments(proposals: list[dict]) -> None:
    """
    Several feed lines settling one invoice is normal, not a conflict.

    Customers pay big invoices in instalments — some orders already carry
    comma-separated multi-UTR (`658300856615,658300856953`) for exactly this. So
    when more than one line points at the same invoice, judge them together: the
    question is whether the instalments *add up* to the outstanding balance, not
    whether each one does. Judged individually every instalment looks short and
    would be dismissed as a review case.

    Mutates proposals in place.
    """
    groups: dict[str, list[dict]] = {}
    for p in proposals:
        groups.setdefault(p["invoice_id"], []).append(p)

    for group in groups.values():
        if len(group) < 2:
            continue

        # Every member saw the same pre-payment balance — it is cached per scan.
        balance = group[0].get("invoice_balance") or 0
        combined = round(sum(p["amount"] for p in group), 2)
        delta = round(combined - balance, 2) if balance else None
        covers = delta is not None and abs(delta) <= AMOUNT_EXACT_TOLERANCE

        for p in group:
            p["split_group"] = {
                "size": len(group),
                "combined": combined,
                "balance": balance,
                "delta": delta,
                "covers_balance": covers,
            }

            # Drop the per-line "short against the balance" note: it was measured
            # against the whole balance and is misleading once we know this line
            # is one instalment of several.
            p["notes"] = [
                n for n in p["notes"]
                if not n.startswith(("Short against", "Over against"))
            ]

            if covers:
                p["notes"].append(
                    f"Instalment {len(group)}-of-{len(group)}: these lines total "
                    f"₹{combined:,.2f} and clear the ₹{balance:,.2f} balance."
                )
                # Each line was already matched on its own key; together they
                # reconcile exactly. Nothing left to second-guess.
                if not p["blocked"]:
                    p["confidence"] = "high"
            else:
                short = "over" if (delta or 0) > 0 else "short"
                p["notes"].append(
                    f"{len(group)} lines total ₹{combined:,.2f} against a "
                    f"₹{balance:,.2f} balance — ₹{abs(delta or 0):,.2f} {short}."
                )
                p["confidence"] = "review"


def scan(db: Session, session, headers: dict, max_pages: int = 5) -> dict:
    """Read-only. Returns proposed matches; writes nothing to Zoho or the DB."""
    index = load_order_index(db)
    accounts, warnings = resolve_accounts(session, headers)

    proposals: list[dict] = []
    pending: list[tuple] = []
    unmatched: list[dict] = []
    account_stats: list[dict] = []
    invoice_cache: dict = {}

    for account in accounts:
        txns = fetch_uncategorized(session, headers, account["account_id"], max_pages)
        inbound = [t for t in txns if t.get("debit_or_credit") == account["inbound"]]

        account_stats.append({
            "key": account["key"],
            "name": account["live_name"],
            "account_id": account["account_id"],
            "uncategorized_total": len(txns),
            "inbound_considered": len(inbound),
            "matched_by": account["match_by"],
            "feeds_last_refresh_date": account.get("feeds_last_refresh_date"),
        })

        for txn in inbound:
            txn_date = _parse_date(txn.get("date"))
            amount = float(txn.get("amount") or 0)
            hit = None

            if account["match_by"] == "utr":
                for key in transaction_utr_keys(txn):
                    orders = index["by_utr"].get(key)
                    if orders:
                        order, how = _pick_by_amount_and_date(orders, amount, txn_date)
                        if order:
                            hit = (order, "utr", key, how)
                            break
            else:
                for key in transaction_mobile_keys(txn):
                    orders = index["by_mobile"].get(key)
                    if orders:
                        order, how = _pick_by_amount_and_date(orders, amount, txn_date)
                        if order:
                            hit = (order, "mobile", key, how)
                            break

            if hit:
                # Collected rather than evaluated inline, so every invoice this
                # scan needs can be fetched in one concurrent burst below.
                pending.append((txn, account, *hit))
            else:
                unmatched.append({
                    "transaction_id": txn.get("transaction_id"),
                    "account": account["key"],
                    "date": txn.get("date"),
                    "amount": amount,
                    "description": txn.get("description"),
                    "reference_number": txn.get("reference_number"),
                    "payee": txn.get("payee"),
                })

    prefetch_invoices(session, headers, [o["invoice_id"] for _, _, o, _, _, _ in pending], invoice_cache)
    for txn, account, order, matched_by, key, how in pending:
        proposals.append(
            _evaluate(txn, account, order, matched_by, key, how,
                      session, headers, invoice_cache)
        )

    _group_split_payments(proposals)

    # Actionable first — but keep instalments against one invoice adjacent, so
    # the operator reads them as the single decision they actually are.
    proposals.sort(
        key=lambda p: (
            bool(p["blocked"]),
            p["confidence"] != "high",
            p["invoice_id"],
            p["date"] or "",
        )
    )

    return {
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "orders_indexed": index["order_count"],
        "accounts": account_stats,
        "proposals": proposals,
        "unmatched": unmatched,
        "warnings": warnings,
        "summary": {
            "proposed": len(proposals),
            "high_confidence": sum(1 for p in proposals if p["confidence"] == "high" and not p["blocked"]),
            "needs_review": sum(1 for p in proposals if p["confidence"] == "review" and not p["blocked"]),
            "blocked": sum(1 for p in proposals if p["blocked"]),
            "unmatched": len(unmatched),
            "split_invoices": len({
                p["invoice_id"] for p in proposals if p.get("split_group")
            }),
        },
    }


# --------------------------------------------------
# APPLY — the only path that writes
# --------------------------------------------------
def apply_matches(session, headers: dict, selections: Iterable[dict],
                  mark_sent: bool = False) -> dict:
    """
    Each selection is {"transaction_id", "invoice_id", "amount", "date",
    "reference_number", "account_id"}.

    account_id has to be the uncategorized transaction's own bank account —
    Zoho rejects the categorize call with code 11086 ("Invalid account
    chosen") if it's left out, since categorizing decides what an existing
    bank movement WAS, not where to deposit a new payment.

    `/banktransactions/uncategorized/{id}/match` against an invoice only
    succeeds when the transaction amount equals the invoice's full balance —
    Zoho rejects anything else with code 108002 ("total amount does not match"),
    which silently killed every split/instalment payment. The correct path for
    a partial amount is the same one Zoho's own UI takes: categorize the
    uncategorized line AS a customer payment, applied to the customer and then
    to the invoice for whatever part of the balance it covers. That is a single
    call and works for a full payment too (amount_applied == balance), so every
    selection goes through it — no separate branch for splits.

    A wrong match lands in the books and has to be unmatched by hand in Zoho, so
    callers are expected to have shown the operator exactly what they are about
    to apply. `mark_sent` opts into moving a draft invoice to sent first, which
    is the only way Zoho will accept a payment against it.
    """
    results = []
    # Several instalments can target one invoice; it only needs marking sent once.
    sent_done: set = set()
    # Invoices this call actually moved draft -> sent, and those a payment
    # really landed on. Anything in the first set and not the second is a
    # half-change: status advanced, no money attached. See the rollback below.
    moved_to_sent: set = set()
    paid_ok: set = set()

    for sel in selections:
        txn_id = sel.get("transaction_id")
        invoice_id = sel.get("invoice_id")
        amount = float(sel.get("amount") or 0)

        if not txn_id or not invoice_id or amount <= 0:
            results.append({
                "transaction_id": txn_id,
                "invoice_id": invoice_id,
                "ok": False,
                "error": "transaction_id, invoice_id and a positive amount are required",
            })
            continue

        if mark_sent and invoice_id not in sent_done:
            sent_done.add(invoice_id)
            sent = session.post(
                f"{ZOHO_API_BASE}/invoices/{invoice_id}/status/sent",
                headers=headers,
                timeout=30,
            )
            try:
                sent_json = sent.json()
            except ValueError:
                sent_json = {"code": -1, "message": sent.text[:200]}
            # code 0 is success; an invoice already sent errors harmlessly and
            # must not abort the payment that follows.
            if sent_json.get("code") == 0:
                # Only what WE moved is ours to move back — see the rollback
                # after the loop. An invoice that was already sent is untouched
                # by us and must stay sent whatever happens to the payment.
                moved_to_sent.add(invoice_id)
            elif sent_json.get("code") is not None:
                logger.info("Mark-sent on %s returned: %s", invoice_id, sent_json.get("message"))

        inv_json = _get(session, f"{ZOHO_API_BASE}/invoices/{invoice_id}", headers)
        invoice = inv_json.get("invoice") if inv_json.get("code") == 0 else None
        if not invoice:
            results.append({
                "transaction_id": txn_id, "invoice_id": invoice_id, "ok": False,
                "error": "Invoice not found in Zoho",
            })
            continue

        balance = float(invoice.get("balance") or 0)
        # Never apply more to the invoice than it is actually owed — the rest of
        # a bigger bank transaction is left unapplied on the customer, same as
        # Zoho would leave it on an overpaid match.
        applied = round(min(amount, balance), 2) if balance > 0 else amount

        res = session.post(
            f"{ZOHO_API_BASE}/banktransactions/uncategorized/{txn_id}/categorize/customerpayments",
            headers=headers,
            json={
                "customer_id": invoice.get("customer_id"),
                "account_id": sel.get("account_id"),
                "amount": amount,
                "date": sel.get("date") or datetime.now().strftime("%Y-%m-%d"),
                "reference_number": sel.get("reference_number") or "",
                "invoices": [{"invoice_id": invoice_id, "amount_applied": applied}],
            },
            timeout=30,
        )

        try:
            j = res.json()
        except ValueError:
            j = {"code": -1, "message": res.text[:200]}

        ok = j.get("code") == 0
        if ok:
            paid_ok.add(invoice_id)
        else:
            logger.error(
                "Categorize failed txn=%s invoice=%s: %s", txn_id, invoice_id, j
            )

        results.append({
            "transaction_id": txn_id,
            "invoice_id": invoice_id,
            "ok": ok,
            "applied": applied if ok else None,
            "message": j.get("message"),
            "code": j.get("code"),
        })

    reverted = _revert_unpaid_sends(session, headers, moved_to_sent - paid_ok)

    return {
        "applied": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "results": results,
        "reverted_to_draft": reverted,
    }


def _revert_unpaid_sends(session, headers: dict, invoice_ids) -> list[dict]:
    """
    Put back any invoice this call marked sent but never got a payment onto.

    Marking sent is a real change to the books, and it is only ever done here as
    a step towards attaching a payment — Zoho refuses to pay a draft. When the
    payment then fails (code 11086 stranded a week of these), leaving the
    invoice sent is a half-change: it looks issued and settled-pending to
    everyone downstream while no money was ever recorded against it.

    Reverting is safe precisely because the set is filtered to invoices with no
    successful payment in this run — an instalment that DID land keeps its
    invoice sent, since Zoho will not draft an invoice with a payment on it
    anyway. Never reverts an invoice that was already sent before this call.
    """
    reverted = []
    for invoice_id in sorted(invoice_ids):
        try:
            res = session.post(
                f"{ZOHO_API_BASE}/invoices/{invoice_id}/status/draft",
                headers=headers,
                timeout=30,
            )
            body = res.json()
        except ValueError:
            body = {"code": -1, "message": res.text[:200]}
        except Exception as exc:                       # network died mid-rollback
            body = {"code": -1, "message": str(exc)}

        ok = body.get("code") == 0
        # Both outcomes are logged at WARNING or above on purpose: the live app
        # runs at WARNING, so an info line here would never be recorded — and a
        # rollback moves an invoice's status in the books, which must leave a
        # trace. A FAILED rollback is the one case that genuinely leaves a
        # half-changed invoice, so it is also reported back to the caller —
        # someone has to put that one back by hand in Zoho.
        (logger.warning if ok else logger.error)(
            "Rollback sent->draft on %s: %s", invoice_id, body.get("message")
        )
        reverted.append({
            "invoice_id": invoice_id, "ok": ok, "message": body.get("message"),
        })
    return reverted
