"""
services/customer_rag.py
────────────────────────
Assembles the RAG context injected into the sales agent's system prompt:

  Layer 4 — CUSTOMER RELATIONSHIP (MySQL): who the customer is — name, tags
            (First-Time / Existing / Repeat / High-Value / Wholesale /
            Returning-After-Gap), order count, lifetime value, products bought,
            and any PENDING order (so we never re-place a paid-pending order).

  Layer 2 — PRODUCT + FAQ KNOWLEDGE (MySQL vectors): the most relevant product and
            product chunks for this message (multilingual vector search; degrades
            to keyword search over the same memories if the embedder is unavailable).

  Layer 3 — ADMIN KNOWLEDGE (MySQL vectors): admin-curated Q→A answers, added by
            resolving "knowledge gaps" on the dashboard. Never wiped by reseed;
            takes effect on the very next customer message.

(The old sales_learning auto-learn-from-operators layer was retired — replaced by
the explicit knowledge-gap → admin-answer flow in services/knowledge_gaps.py.)
"""

import hashlib
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from services import brain_store as vs

logger = logging.getLogger(__name__)

_PAID = ("paid", "success", "accepted")
_PAID_SQL = "('paid','success','accepted')"
# REJECTED orders are invisible to the AI's customer context: they don't count
# toward history/LTV/repeat status, never surface as pending-payment orders, and
# never trigger payment reminders. (orders.order_status = 'Rejected')
_NOT_REJECTED = "LOWER(COALESCE(o.order_status,'')) <> 'rejected'"

# Customer-tag thresholds and retrieval sizes now come from the Brain-Map settings
# store, which seeds its own defaults from these same env vars — so an untouched
# install behaves exactly as before, and an admin can retune from the map without a
# restart. Read through _knob() (never cached here) so an edit is live on the very
# next message.
_HIGH_VALUE_LTV = float(os.getenv("RAG_HIGH_VALUE_LTV", "15000"))
_WHOLESALE_QTY = int(os.getenv("RAG_WHOLESALE_QTY", "5"))
_LONG_GAP_DAYS = int(os.getenv("RAG_LONG_GAP_DAYS", "120"))

_ENV_KNOB_FALLBACK = {
    "high_value_ltv": _HIGH_VALUE_LTV,
    "wholesale_qty": _WHOLESALE_QTY,
    "long_gap_days": _LONG_GAP_DAYS,
    "knowledge_k": 4,
    "product_k": 3,
    "faq_k": 3,
    "admin_k": 3,
    "admin_distance_threshold": 0.6,
    "knowledge_distance_threshold": 0.60,
}


def _knob(key: str):
    """One Brain-Map setting, with the pre-existing hardcoded/env value as the
    fallback. Never raises — retrieval must survive a missing/corrupt store."""
    try:
        from services import brain_settings
        value = brain_settings.get(key)
        if value is not None:
            return value
    except Exception as exc:
        logger.debug("brain_settings unavailable for %s (%s) — using fallback", key, exc)
    return _ENV_KNOB_FALLBACK[key]


def _rule(block_id: str, **subs) -> str:
    """One Customer-Memory rule, as the admin currently has it (Brain Map →
    Customer Memory). "" when it is switched off, so the line it belongs to
    degrades to the bare fact instead of disappearing.

    The FACTS in this module — names, order ids, addresses, lifetime value — stay
    in code and cannot be edited. Everything that tells the model what to DO with
    them is a block, so nothing reaches the customer from a rule nobody can see."""
    try:
        from services import core_rules
        return core_rules.text_for(block_id, **subs)
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("customer context rule %s unavailable (%s)", block_id, exc)
        return ""


# Saved business category → the pitch rule that goes with it.
_CATEGORY_RULE = {
    "Wholesaler": "cm_cat_wholesaler",
    "Retailer": "cm_cat_retailer",
    "Consumer": "cm_cat_consumer",
}


def _join_fact(fact: str, rule: str) -> str:
    """'<fact>. <rule>' — or just the fact when the rule is switched off (no
    trailing space left behind)."""
    return f"{fact} {rule}" if rule else fact


# Keyword-fallback knowledge (only used when semantic search is unavailable) —
# built from the stored memories themselves, see _load_chunks().
_chunks: list[str] = []
_chunks_sig: tuple = ()


# ─────────────────────────────────────────────────────────────────────────────
# Layer 4 — Customer relationship context (MySQL)
# ─────────────────────────────────────────────────────────────────────────────

def _phone_tail(phone: str) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


_FRESH_PAID_DAYS = 3
_SHIPPED_STATES = {"shipped", "intransit", "delivered", "completed"}


def _is_fresh_paid_order(order, now=None) -> bool:
    """A paid order is still 'just bought' only while it is recent and not shipped."""
    if str(order.get("delivery_status") or "").strip().lower() in _SHIPPED_STATES:
        return False
    created = order.get("created_at")
    if not created:
        return False
    return (now or datetime.now()) - created <= timedelta(days=_FRESH_PAID_DAYS)


def get_customer_context(db: Session, phone: str) -> str:
    digits = _phone_tail(phone)
    if len(digits) < 7:
        return ""
    tail = f"%{digits}"
    try:
        row = db.execute(
            text(f"""
                SELECT
                    COALESCE(MAX(NULLIF(c.name,'')), MAX(NULLIF(oc.name,''))) AS name,
                    COUNT(o.order_id)  AS orders_n,
                    MIN(o.created_at)  AS first_at,
                    MAX(o.created_at)  AS last_at,
                    SUM(LOWER(o.payment_status) IN {_PAID_SQL}) AS paid_n,
                    SUM(CASE WHEN LOWER(o.payment_status) IN {_PAID_SQL}
                             THEN o.total_amount ELSE 0 END) AS ltv
                FROM orders o
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c          ON c.customer_id  = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
            """),
            {"t": tail},
        ).mappings().first()
        pend = db.execute(
            text(f"""
                SELECT o.order_id, o.total_amount, o.payment_status
                FROM orders o
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c          ON c.customer_id  = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                  AND LOWER(o.payment_status) NOT IN ('paid','success','accepted')
                ORDER BY o.created_at DESC LIMIT 1
            """),
            {"t": tail},
        ).mappings().first()
        # Latest order overall (paid or not) + its UTR — so the AI knows the real
        # payment state and never re-asks for payment on an already-paid order.
        # Rejected orders are skipped: their pending payment must never be nudged.
        latest = db.execute(
            text(f"""
                SELECT o.order_id, o.total_amount, o.payment_status, o.utr_number,
                       o.created_at, o.delivery_status
                FROM orders o
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c          ON c.customer_id  = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                ORDER BY o.created_at DESC LIMIT 1
            """),
            {"t": tail},
        ).mappings().first()
    except Exception as exc:
        logger.warning("customer context lookup failed: %s", exc)
        return ""

    if not row or not (row.get("orders_n") or 0):
        return _join_fact("CUSTOMER CONTEXT: New customer / first-time visitor (no previous orders).",
                          _rule("cm_new_customer"))

    name = row.get("name") or "the customer"
    orders_n = int(row.get("orders_n") or 0)
    paid_n = int(row.get("paid_n") or 0)
    ltv = float(row.get("ltv") or 0)
    since = row["first_at"].strftime("%b %Y") if row.get("first_at") else "?"

    products, max_qty = _purchased_products_and_qty(db, tail)
    tags = _customer_tags(orders_n, paid_n, ltv, max_qty, row.get("last_at"))
    last_addr = _last_order_address(db, tail)

    lines = [
        _rule("cm_header") or "CUSTOMER CONTEXT:",
        f"- {name} — {', '.join(tags)}.",
        f"- With us since {since}; {orders_n} order(s), {paid_n} paid"
        + (f", lifetime value ~₹{ltv:,.0f}." if ltv else "."),
    ]
    # Saved business category (1=Wholesaler 2=Retailer 3=Consumer) — set by the
    # AI on order placement or by the admin. Shapes the pitch: wholesalers get
    # bulk-pricing framing, consumers get simple single-unit guidance.
    wholesaler = False
    try:
        from services.customer_category import WHOLESALER, get_customer_record
        _rec = get_customer_record(db, digits)
        wholesaler = bool(_rec and int(_rec.get("category") or 0) == WHOLESALER)
        if wholesaler:
            # The wholesale rule says "collect the GST number" — without the one on
            # file the model asked a repeat buyer for it on every order (Grace).
            _gst = db.execute(text(
                "SELECT gst_number, name FROM offline_customer WHERE mobile LIKE :t "
                "AND COALESCE(gst_number,'') <> '' ORDER BY customer_id DESC LIMIT 1"),
                {"t": tail}).first()
            if _gst:
                lines.append(f"- GST number on file: {_gst[0]} (firm: {_gst[1]}). Use it on the "
                             "order — do NOT ask for the GST number or firm name again.")
        if _rec and _rec.get("category_label"):
            lines.append(_join_fact(
                f"- Customer category: {_rec['category_label']}.",
                _rule(_CATEGORY_RULE.get(_rec["category_label"], "cm_cat_consumer")),
            ))
    except Exception:
        pass
    if products:
        lines.append(f"- Previously bought: {', '.join(products[:5])}.")
    # Saved name/email/address from the customer's most recent order. The AI can
    # REUSE these when the customer says "same address", "same as last order",
    # "details aapke paas hain" — so it never re-asks a returning buyer for them.
    if last_addr:
        if last_addr.get("email"):
            lines.append(f"- Email on file: {last_addr['email']}.")
        if last_addr.get("full_address"):
            lines.append(_join_fact(
                f"- Last delivery address on file: {last_addr['full_address']}.",
                _rule("cm_saved_address"),
            ))
    if "High-Value Customer" in tags or "Wholesale Buyer" in tags:
        _priority = _rule("cm_priority")
        if _priority:
            lines.append(f"- {_priority}")
    if "Returning After Long Gap" in tags:
        _long_gap = _rule("cm_long_gap")
        if _long_gap:
            lines.append(f"- {_long_gap}")
    # Latest order's true payment state (source of truth = orders row).
    # All-channel order items — covers AI, Wix, offline, mTm-store so the AI can
    # answer "what did I order?" regardless of which channel the order came from.
    all_items_ctx = _all_order_items_context(db, tail)
    if all_items_ctx:
        _history_rule = _rule("cm_order_history")
        lines.append(
            "- Order history (all channels — AI/Wix/offline/mTm-store):\n"
            + all_items_ctx
            + (f"\n  {_history_rule}" if _history_rule else "")
        )

    if latest:
        lpay = str(latest.get("payment_status") or "").strip().lower()
        lutr = (latest.get("utr_number") or "").strip()
        loid = latest.get("order_id")
        if lpay in ("paid", "success", "accepted"):
            # Only a fresh, unshipped order gets the "just bought — don't re-sell"
            # rule. Live 4 Nov: a Sept order that had long shipped kept telling the
            # model "do NOT place a new order", and a 10-piece re-order died on it.
            if _is_fresh_paid_order(latest):
                lines.append(_join_fact(
                    f"- Latest order {loid} is ALREADY PAID and CONFIRMED"
                    + (f" (UTR/Ref: {lutr})" if lutr else "") + ".",
                    _rule("cm_latest_paid"),
                ))
        else:
            lines.append(_join_fact(
                f"- Latest order {loid} payment is PENDING"
                + (f", but a UTR/Ref ({lutr}) is on record — payment is under verification" if lutr else "")
                + ".",
                _rule("cm_latest_pending"),
            ))
    # Wholesalers re-order daily with older orders still on credit — an unpaid
    # order must never stop the next one (see place_ai_order's dedup). Without
    # this line chat_service also never sees a pending order or an unpaid item.
    if pend and not wholesaler:
        _pay_url = _stored_payment_url(db, tail, pend["order_id"])
        lines.append(_join_fact(
            f"- HAS A PENDING ORDER {pend['order_id']} (payment pending)."
            + (f" Payment link for this order: {_pay_url}" if _pay_url else ""),
            _rule("cm_pending_order"),
        ))
        # …and WHAT is in it. Without the item list the model could not tell that
        # the product being discussed is the one already ordered, so it re-collected
        # the details and placed the same order again.
        lines.extend(_unpaid_order_lines(unpaid_orders(db, phone)))
    # Admin-authored Customer-Memory rules, appended last so they are the final
    # thing said about this customer — same contract as a custom core rule.
    try:
        from services import core_rules
        for extra in core_rules.custom_texts(core_rules.GROUP_CUSTOMER):
            lines.append(f"- {extra}")
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("custom customer-memory rules unavailable (%s)", exc)
    return "\n".join(lines)


def unpaid_orders(db: Session, phone: str, limit: int = 3) -> list[dict]:
    """The customer's orders that are placed but NOT paid, newest first, WITH their
    items and SKUs.

    This is a FACT lookup, not a rule: it exists because "HAS A PENDING ORDER
    00042#00007" told the model an order existed but not WHAT was in it — so a
    customer asking for the very item they had already ordered read as a fresh
    enquiry, and the whole name/address collection ran again. chat_service uses the
    SKUs to detect that overlap deterministically; the text below puts the same
    facts in front of the model. Rejected orders stay invisible here, exactly as
    they are everywhere else in this module.

    Returns [] on any error — a failed lookup must never block a reply."""
    digits = _phone_tail(phone)
    if len(digits) < 7:
        return []
    try:
        rows = db.execute(
            text(f"""
                SELECT o.order_id, o.total_amount, o.created_at,
                       COALESCE(p.sku_id, '') AS sku,
                       COALESCE(p.name, 'Item') AS pname,
                       oi.quantity AS qty
                FROM orders o
                JOIN order_items oi ON oi.order_id = o.order_id
                LEFT JOIN products p ON p.product_id = oi.product_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c ON c.customer_id = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                  AND LOWER(COALESCE(o.payment_status,'')) NOT IN {_PAID_SQL}
                ORDER BY o.created_at DESC
                LIMIT 30
            """),
            {"t": f"%{digits}"},
        ).mappings().all()
    except Exception as exc:
        logger.warning("unpaid-order lookup failed: %s", exc)
        return []

    from collections import OrderedDict
    by_order: "OrderedDict[str, dict]" = OrderedDict()
    for r in rows:
        oid = r["order_id"]
        if oid not in by_order:
            if len(by_order) >= limit:
                continue
            by_order[oid] = {
                "order_id": oid,
                "total": float(r["total_amount"] or 0),
                "created_at": r["created_at"],
                "items": [],
            }
        by_order[oid]["items"].append({
            "sku": (r["sku"] or "").strip(),
            "name": (r["pname"] or "Item").strip(),
            "qty": int(r["qty"] or 0),
        })
    return list(by_order.values())


def _stored_payment_url(db: Session, tail: str, order_id: str) -> str:
    """The Razorpay link we already sent for this order (saved on the
    payment_pending_template / payment_link message meta), or "".

    Without it the model was told an order is unpaid but given no link, and wrote
    one itself — `rzp.io/l/your_payment_link` reached 36 customers in a month.
    A DB read, never a Razorpay call: this runs on every message."""
    try:
        row = db.execute(
            text("""
                SELECT JSON_UNQUOTE(JSON_EXTRACT(m.meta, '$.payment_url'))
                FROM chat_messages m
                JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.phone_number LIKE :t
                  AND JSON_UNQUOTE(JSON_EXTRACT(m.meta, '$.order_id')) = :oid
                  AND JSON_UNQUOTE(JSON_EXTRACT(m.meta, '$.payment_url')) LIKE 'http%'
                ORDER BY m.id DESC LIMIT 1
            """),
            {"t": tail, "oid": order_id},
        ).first()
        return (row[0] or "").strip() if row else ""
    except Exception as exc:
        logger.debug("stored payment url lookup failed for %s: %s", order_id, exc)
        return ""


def _unpaid_order_lines(orders: list[dict]) -> list[str]:
    """The itemised unpaid-order facts, one line per order, closed by the rule that
    says how to read them."""
    if not orders:
        return []
    lines = []
    for o in orders:
        items = ", ".join(
            f"{it['qty']}× {it['name']}" + (f" [SKU {it['sku']}]" if it["sku"] else "")
            for it in o["items"]
        )
        when = o["created_at"].strftime("%d %b %Y") if o.get("created_at") else "?"
        lines.append(
            f"- UNPAID ORDER {o['order_id']} (placed {when}, ₹{o['total']:,.0f}, payment PENDING) "
            f"contains: {items}."
        )
    rule = _rule("cm_unpaid_items")
    if rule:
        lines.append(f"  {rule}")
    return lines


def _purchased_products_and_qty(db: Session, tail: str) -> tuple[list[str], int]:
    """Best-effort: distinct product names bought (most recent first) + the max
    single-line quantity (for wholesale detection). Degrades to ([],0) on error."""
    try:
        rows = db.execute(
            text(f"""
                SELECT p.name AS pname, oi.quantity AS qty, o.created_at AS created_at
                FROM orders o
                JOIN order_items oi ON oi.order_id = o.order_id
                LEFT JOIN products p ON p.product_id = oi.product_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c          ON c.customer_id  = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                ORDER BY o.created_at DESC
                LIMIT 25
            """),
            {"t": tail},
        ).mappings().all()
    except Exception as exc:
        logger.debug("purchased-products lookup failed: %s", exc)
        return [], 0

    names: list[str] = []
    max_qty = 0
    for r in rows:
        nm = (r.get("pname") or "").strip()
        if nm and nm not in names:
            names.append(nm)
        try:
            max_qty = max(max_qty, int(r.get("qty") or 0))
        except (TypeError, ValueError):
            pass
    return names, max_qty


def _order_items_text(db: Session, order_id: str) -> str:
    """'2× Mantra MFS110, 1× DaSh GeoNova GPS' for one order. '' on error/empty."""
    if not order_id:
        return ""
    try:
        rows = db.execute(
            text("""
                SELECT COALESCE(p.name, 'Item') AS pname, oi.quantity AS qty
                FROM order_items oi
                LEFT JOIN products p ON p.product_id = oi.product_id
                WHERE oi.order_id = :oid
            """),
            {"oid": order_id},
        ).mappings().all()
    except Exception as exc:
        logger.debug("order-items lookup failed for %s: %s", order_id, exc)
        return ""
    parts = []
    for r in rows:
        nm = (r.get("pname") or "Item").strip()
        try:
            q = int(r.get("qty") or 0)
        except (TypeError, ValueError):
            q = 0
        parts.append(f"{q}× {nm}" if q else nm)
    return ", ".join(p for p in parts if p)


def _all_order_items_context(db: Session, tail: str) -> str:
    """Summarise items from the last 5 orders across ALL channels (AI, Wix, offline,
    mTm-store). The AI uses this to answer 'what did I order?' for any channel.
    Returns '' on error or empty."""
    try:
        rows = db.execute(
            text(f"""
                SELECT o.order_id, o.channel, COALESCE(p.name,'Item') AS pname,
                       oi.quantity, o.payment_status
                FROM orders o
                JOIN order_items oi ON oi.order_id = o.order_id
                LEFT JOIN products p ON p.product_id = oi.product_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c ON c.customer_id = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                ORDER BY o.created_at DESC
                LIMIT 30
            """),
            {"t": tail},
        ).mappings().all()
    except Exception as exc:
        logger.debug("all-order-items lookup failed: %s", exc)
        return ""
    if not rows:
        return ""
    from collections import OrderedDict
    by_order: dict = OrderedDict()
    for r in rows:
        oid = r["order_id"]
        if oid not in by_order:
            by_order[oid] = {"ch": r["channel"] or "?", "pay": r["payment_status"] or "pending", "items": []}
        by_order[oid]["items"].append(f"{r['quantity']}× {(r['pname'] or 'Item').strip()}")
    lines = []
    for oid, info in list(by_order.items())[:5]:
        lines.append(f"  {oid} [{info['ch']}] {info['pay']}: {', '.join(info['items'])}")
    return "\n".join(lines)


def _last_order_address(db: Session, tail: str) -> dict:
    """Name / email / full shipping address from the customer's most recent order.
    Lets the AI honour "same address"/"same as last order" instead of re-asking.
    Degrades to {} on any error or if no saved address exists."""
    try:
        row = db.execute(
            text(f"""
                SELECT a.name AS name, a.email AS email, a.mobile AS mobile,
                       a.address_line, a.locality, a.landmark, a.city, a.pincode,
                       s.name AS state_name, oc.email AS oc_email
                FROM orders o
                LEFT JOIN address a ON a.address_id = o.address_id
                LEFT JOIN state s   ON s.state_id = a.state_id
                LEFT JOIN offline_customer oc ON oc.customer_id = o.offline_customer_id
                LEFT JOIN customer c          ON c.customer_id  = o.customer_id
                WHERE (oc.mobile LIKE :t OR c.mobile LIKE :t)
                  AND {_NOT_REJECTED}
                ORDER BY o.created_at DESC
                LIMIT 1
            """),
            {"t": tail},
        ).mappings().first()
    except Exception as exc:
        logger.debug("last-order-address lookup failed: %s", exc)
        return {}
    if not row:
        return {}
    parts = [
        row.get("address_line"), row.get("locality"), row.get("landmark"),
        row.get("city"), row.get("state_name"),
        (str(row.get("pincode")) if row.get("pincode") else None),
    ]
    full = ", ".join(p.strip() for p in parts if p and str(p).strip())
    return {
        "name": (row.get("name") or "").strip(),
        "email": (row.get("email") or row.get("oc_email") or "").strip(),
        "full_address": full,
    }


def _customer_tags(orders_n: int, paid_n: int, ltv: float, max_qty: int, last_at) -> list[str]:
    tags: list[str] = ["Existing Customer"]
    if paid_n >= 2 or orders_n >= 2:
        tags.append("Repeat Buyer")
    if ltv >= _knob("high_value_ltv"):
        tags.append("High-Value Customer")
    if max_qty >= _knob("wholesale_qty"):
        tags.append("Wholesale Buyer")
    if last_at is not None:
        try:
            from datetime import datetime
            gap_days = (datetime.now() - last_at).days
            if gap_days >= _knob("long_gap_days"):
                tags.append("Returning After Long Gap")
        except Exception:
            pass
    return tags


# ─────────────────────────────────────────────────────────────────────────────
# Layer 2 — Product + FAQ knowledge retrieval (MySQL vectors, keyword fallback)
# ─────────────────────────────────────────────────────────────────────────────

# How much the model should trust the memories beneath each header is a RULE, so
# both headers are Brain-Map blocks (Core Rules → Retrieved knowledge). They can be
# reworded but not switched off: an unlabelled list of specs invites exactly the
# invention the header exists to prevent, hence the literal fallback.
_KNOWLEDGE_HEADER_DEFAULT = "RELEVANT KNOWLEDGE (use for the answer; never invent specs/prices):"
_ADMIN_HEADER_DEFAULT = ("TEAM-CURATED ANSWERS (written by our own team for questions like this — "
                         "trust these over your own guesses; keep the facts exactly as stated):")


def _knowledge_header() -> str:
    return (_rule("ret_knowledge_header") or _KNOWLEDGE_HEADER_DEFAULT) + "\n- "


def _admin_header() -> str:
    return (_rule("ret_admin_header") or _ADMIN_HEADER_DEFAULT) + "\n- "


def _rank_knowledge(query: str, k: int) -> list[dict]:
    """Every Product + FAQ candidate the vector search returned for `query`, in the
    order retrieval considers them, each marked `kept` (it reaches Aria's prompt)
    or not, with the reason it was dropped.

    This IS the selection logic — retrieve_knowledge() only formats what comes back
    — so the Brain-Map trace and the live bot can never disagree about which memory
    actually fired."""
    hits: list[dict] = []
    for collection, region, knob in (
        (vs.PRODUCT_KNOWLEDGE, "product_knowledge", "product_k"),
        (vs.FAQ_POLICY, "faq_policy", "faq_k"),
    ):
        for hit in vs.query(collection, query, k=max(2, int(_knob(knob)))):
            hits.append({**hit, "collection": collection, "region": region})

    hits = [h for h in hits if (h.get("document") or "").strip()]
    # Closest first (lower cosine distance = closer); missing distances sort last.
    hits.sort(key=lambda h: h.get("distance") if h.get("distance") is not None else 1e9)

    # Weak matches are DROPPED, not merely ranked lower. Without this floor the
    # closest few were injected no matter how unrelated, under a header that tells
    # the model they are relevant — a customer answering "201301" to "aapka pincode
    # kya hai?" had 4kB about cash-counting machines pasted into the prompt as
    # RELEVANT KNOWLEDGE, mid order-collection. Team Answers already worked this way.
    threshold = float(_knob("knowledge_distance_threshold"))

    kept, seen = 0, set()
    for h in hits:
        sig = h["document"].strip()[:60].lower()
        dist = h.get("distance")
        if dist is not None and dist > threshold:
            h["kept"], h["reason"] = False, f"Match {dist:.2f} is weaker than the {threshold:.2f} threshold."
        elif sig in seen:
            h["kept"], h["reason"] = False, "Duplicate of a closer memory above."
        elif kept >= k:
            h["kept"], h["reason"] = False, f"Ranked below the top {k} — didn't fit the context budget."
        else:
            seen.add(sig)
            kept += 1
            h["kept"], h["reason"], h["rank"] = True, "Injected into the prompt.", kept
    return hits


def _rank_admin_answers(query: str, k: int, threshold: float) -> list[dict]:
    """Team-Answer candidates with the same kept/dropped annotation as
    _rank_knowledge(). A curated answer only fires when it is closer than
    `threshold` AND actually has an answer saved on it."""
    out: list[dict] = []
    kept = 0
    for hit in vs.query(vs.ADMIN_KNOWLEDGE, query, k=k):
        meta = hit.get("metadata") or {}
        answer = (meta.get("answer") or "").strip()
        dist = hit.get("distance")
        h = {**hit, "collection": vs.ADMIN_KNOWLEDGE, "region": "admin_knowledge"}
        if dist is not None and dist > threshold:
            h["kept"], h["reason"] = False, f"Match {dist:.2f} is weaker than the {threshold:.2f} threshold."
        elif not answer:
            h["kept"], h["reason"] = False, "No answer saved on this Q→A pair."
        else:
            kept += 1
            h["kept"], h["reason"], h["rank"] = True, "Injected into the prompt.", kept
        out.append(h)
    return out


def _admin_line(hit: dict) -> str:
    meta = hit.get("metadata") or {}
    q = (meta.get("question") or hit.get("document") or "").strip()
    a = (meta.get("answer") or "").strip()
    return f'Q: "{q[:160]}" → A: "{a[:400]}"'


def retrieve_knowledge(query: str, k: Optional[int] = None) -> str:
    """Top relevant product + FAQ/policy chunks for the message. Vector search via
    exact cosine search over the stored vectors; falls back to keyword overlap over
    the same memories when the embedder is unavailable. `k` defaults to the Brain-Map "knowledge chunks injected" setting."""
    query = (query or "").strip()
    if not query:
        return ""
    k = int(k if k is not None else _knob("knowledge_k"))

    if vs.is_available():
        lines = [h["document"].strip() for h in _rank_knowledge(query, k) if h["kept"]]
        if lines:
            return _knowledge_header() + "\n- ".join(lines)
        # Store up but empty (not yet seeded) → fall through to keyword fallback.

    return _keyword_knowledge(query, k)


def retrieve_admin_answers(query: str, k: Optional[int] = None) -> str:
    """Closest admin-curated Q→A answers (Layer 3). These are written by the team
    when resolving knowledge gaps on the dashboard — the most trusted source after
    the live catalogue, live from the moment the admin saves them."""
    query = (query or "").strip()
    if not query or not vs.is_available():
        return ""
    k = int(k if k is not None else _knob("admin_k"))
    lines = [_admin_line(h) for h in _rank_admin_answers(query, k, float(_knob("admin_distance_threshold")))
             if h["kept"]]
    return (_admin_header() + "\n- ".join(lines)) if lines else ""


# ── Trace: what a given customer message would actually retrieve ──────────────

def _trace_row(hit: dict) -> dict:
    """One candidate, flattened for the Brain-Map (ids match the graph's leaves)."""
    meta = hit.get("metadata") or {}
    return {
        "id": hit.get("id"),
        "region": hit.get("region"),
        "document": (hit.get("document") or "")[:600],
        "metadata": meta,
        "distance": hit.get("distance"),
        "kept": bool(hit.get("kept")),
        "rank": hit.get("rank"),
        "reason": hit.get("reason") or "",
    }


def trace_retrieval(query: str, product_hint: str = "") -> dict:
    """Exactly what this customer message would pull out of the brain — run through
    the same ranking the live reply uses, so the map highlights the real path.

    `product_hint` mirrors chat_service._assemble_rag_context(): when the chat
    already has a product in focus, its name is prefixed onto the KNOWLEDGE query
    (so "iski warranty kitni hai?" can still reach that product's chunks) while the
    Team-Answer search stays on the raw message."""
    query = (query or "").strip()
    product_hint = (product_hint or "").strip()
    knowledge_query = f"{product_hint} {query}".strip() if product_hint else query

    knowledge_k = int(_knob("knowledge_k"))
    admin_k = int(_knob("admin_k"))
    threshold = float(_knob("admin_distance_threshold"))
    available = vs.is_available()

    knowledge_hits = _rank_knowledge(knowledge_query, knowledge_k) if (available and knowledge_query) else []
    admin_hits = _rank_admin_answers(query, admin_k, threshold) if (available and query) else []

    # Mirror retrieve_knowledge()'s own branch off the already-ranked hits rather
    # than calling it (a second identical vector query would only cost latency).
    kept_docs = [h["document"].strip() for h in knowledge_hits if h["kept"]]
    keyword_fallback = False
    if kept_docs:
        knowledge_text = _knowledge_header() + "\n- ".join(kept_docs)
    elif knowledge_query:
        knowledge_text = _keyword_knowledge(knowledge_query, knowledge_k)
        keyword_fallback = bool(knowledge_text)
    else:
        knowledge_text = ""

    admin_lines = [_admin_line(h) for h in admin_hits if h["kept"]]

    return {
        "query": query,
        "knowledge_query": knowledge_query,
        "product_hint": product_hint,
        "available": available,
        "keyword_fallback": keyword_fallback,
        "knobs": {"knowledge_k": knowledge_k, "admin_k": admin_k,
                  "admin_distance_threshold": threshold,
                  "product_k": int(_knob("product_k")), "faq_k": int(_knob("faq_k"))},
        "candidates": [_trace_row(h) for h in knowledge_hits] + [_trace_row(h) for h in admin_hits],
        "injected": {
            "knowledge": knowledge_text,
            "admin": (_admin_header() + "\n- ".join(admin_lines)) if admin_lines else "",
        },
    }


# ── Keyword fallback (only when semantic search is unavailable) ───────────────

_STOP = {"the", "and", "for", "you", "your", "are", "with", "what", "kya", "hai",
         "ka", "ki", "ke", "me", "is", "of", "to", "a"}


def _keyword_knowledge(query: str, k: int) -> str:
    chunks = _load_chunks()
    if not chunks:
        return ""
    q = {w for w in re.sub(r"[^0-9a-zA-Z]+", " ", query.lower()).split()
         if len(w) > 2 and w not in _STOP}
    if not q:
        return ""
    scored = []
    for ch in chunks:
        words = set(re.sub(r"[^0-9a-zA-Z]+", " ", ch.lower()).split())
        hits = len(q & words)
        if hits:
            scored.append((hits, ch))
    scored.sort(key=lambda x: -x[0])
    top = [c for _, c in scored[:k]]
    return ("RELEVANT KNOWLEDGE (use for the answer):\n- " + "\n- ".join(top)) if top else ""


def _load_chunks() -> list[str]:
    """Plain-text chunks for the keyword fallback — the stored Product and FAQ
    memories themselves.

    This used to read the training document and any files in RAG_KB_DIR. Those are
    gone: policy lives in Core Rules (always injected, so the fallback does not
    need to carry it) and product facts live in the brain. Reading the stored
    documents means the fallback covers exactly what semantic search covers, minus
    the ranking — which is the right degradation when the embedder is down.
    Re-read whenever the brain version moves."""
    global _chunks, _chunks_sig
    from services import brain_db

    sig = (brain_db.current_version(),)
    if sig == _chunks_sig and _chunks:
        return _chunks

    chunks: list[str] = []
    try:
        for collection in (vs.PRODUCT_KNOWLEDGE, vs.FAQ_POLICY):
            for entry in vs.list_entries(collection, limit=1000):
                value = re.sub(r"\s+", " ", entry.get("document") or "").strip()
                if len(value) > 40:
                    chunks.append(value[:600])
    except Exception as exc:
        logger.warning("RAG keyword fallback load failed: %s", exc)
        return _chunks

    _chunks, _chunks_sig = chunks, sig
    return chunks


# ─────────────────────────────────────────────────────────────────────────────
# Assembled RAG context (injected via generate_reply(extra_context=...))
# ─────────────────────────────────────────────────────────────────────────────

def build_rag_context(db: Session, phone: str, query: str) -> str:
    parts = [
        get_customer_context(db, phone),
        retrieve_knowledge(query),
        retrieve_admin_answers(query),
    ]
    return "\n\n".join(p for p in parts if p)
