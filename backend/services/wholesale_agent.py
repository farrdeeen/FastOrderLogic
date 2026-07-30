"""
services/wholesale_agent.py
───────────────────────────
The Wholesale Agent — Aria's negotiating branch for bulk buyers.

When a customer asks for more than the wholesale threshold (default 10 pieces) of
a product that has a price slab in `wholesale_price`, the reply is composed by
this branch instead of the normal retail flow: the customer is tagged a
Wholesaler, and Aria negotiates down a fixed ladder.

The ladder (one rung per push-back, never skipping)
  Stage 0 — the MAX price per unit, plus the real delivery charge.
  Stage 1 — the same MAX price, but delivery free. Give the cheap thing away first.
  Stage 2+ — real price concessions, walking from MAX toward the floor in
             `_CONCESSION_STEPS` steps. The last rung IS the floor, and the ladder
             stops there for good.

Why the floor never enters the prompt
  `min_price` is the number that decides whether the deal makes money. A prompt
  cannot keep a secret: any instruction of the form "the minimum is X, never quote
  below it" puts X one clever question away from the customer, and models leak
  exactly this kind of anchor under pressure ("what's the best you can do?").
  So the model is never told the band at all. This module computes the ONE price
  Aria is allowed to say next, and the prompt carries only that number. The floor
  stays server-side, which also means a jailbreak cannot move it.

State
  Three columns on `chat_sessions` (self-provisioning, same pattern as the rest of
  that table): which SKU is being negotiated, for what quantity, and which rung we
  are on. Keeping it on the session — rather than inferring it from the transcript
  — means a reworded haggle ("aur kam karo", "bhai last price") advances the rung
  exactly once, and a new product resets it.
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# How many real price concessions there are between the max and the floor. The
# final one lands exactly on the floor.
_CONCESSION_STEPS = 3

# Stage numbers, for readability at the call sites.
STAGE_OPENING = 0        # max price + real delivery
STAGE_FREE_DELIVERY = 1  # max price, delivery waived
STAGE_FIRST_CUT = 2      # first actual price concession

_COLUMNS_READY = False

# The two lines that frame the computed quote. They are Brain-Map blocks like every
# other rule, but they are also structural: without them the model receives a bare
# list of rupee figures and no instruction to hold them. Marked `required` in the
# block store (un-switchable) and backed by these literals in case the store itself
# is unreachable — a negotiation must never quote a naked number.
_FRAME_FALLBACK = "WHOLESALE NEGOTIATION — this customer is a bulk buyer and you are the wholesale agent."
_QUOTE_HEADER_FALLBACK = "QUOTE EXACTLY THIS, and nothing else:"


def _rule(block_id: str, fallback: str = "") -> str:
    """One Wholesale-Agent rule as the admin currently has it (Brain Map →
    Wholesale Agent). Never raises: the PRICE is computed server-side and must
    still reach the model even if the rule store is down."""
    try:
        from services import core_rules
        return core_rules.text_for(block_id) or fallback
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("wholesale rule %s unavailable (%s)", block_id, exc)
        return fallback


# ── Schema (self-provisioning; scripts/migrate_wholesale_agent.py does it too) ─

def ensure_columns(db: Session) -> None:
    """Add the wholesale negotiation columns to chat_sessions if missing."""
    global _COLUMNS_READY
    if _COLUMNS_READY:
        return
    columns = {
        "wholesale_sku": "VARCHAR(120) NULL",
        "wholesale_qty": "INT NULL",
        "wholesale_stage": "INT NOT NULL DEFAULT 0",
    }
    try:
        existing = {r[0] for r in db.execute(text("SHOW COLUMNS FROM chat_sessions")).fetchall()}
        for name, ddl in columns.items():
            if name not in existing:
                db.execute(text(f"ALTER TABLE chat_sessions ADD COLUMN {name} {ddl}"))
                logger.info("wholesale_agent: added chat_sessions.%s", name)
        db.commit()
    except Exception as exc:
        logger.warning("wholesale_agent: column provisioning failed: %s", exc)
        db.rollback()
    _COLUMNS_READY = True


# ── Settings ──────────────────────────────────────────────────────────────────

def qty_threshold() -> int:
    """Pieces at which a buyer becomes a wholesale negotiation. Tunable from the
    Brain Map (Brain settings → Wholesale Agent)."""
    try:
        from services import brain_settings
        value = brain_settings.get("wholesale_agent_qty")
        if value:
            return int(value)
    except Exception as exc:
        logger.debug("wholesale_agent: threshold lookup failed (%s)", exc)
    return 10


# ── Price book ────────────────────────────────────────────────────────────────

def price_band(db: Session, sku: str, qty: int) -> Optional[dict]:
    """The applicable slab for `qty` of `sku`: the highest MOQ at or below the
    quantity. None when the product has no wholesale pricing — in which case there
    is nothing to negotiate with and the caller must stay on the retail flow."""
    sku = (sku or "").strip()
    if not sku or qty < 1:
        return None
    try:
        row = db.execute(
            text("""
                SELECT w.moq, w.min_price, w.max_price, w.product_id,
                       COALESCE(p.delivery_cost, 0) AS delivery_cost,
                       p.name AS product_name
                FROM wholesale_price w
                LEFT JOIN products p ON p.product_id = w.product_id
                WHERE w.sku_id = :sku AND w.moq <= :qty
                ORDER BY w.moq DESC
                LIMIT 1
            """),
            {"sku": sku, "qty": qty},
        ).mappings().first()
    except Exception as exc:
        logger.warning("wholesale_agent: price_band lookup failed for %s: %s", sku, exc)
        return None
    if not row:
        return None
    try:
        min_price = float(row["min_price"] or 0)
        max_price = float(row["max_price"] or 0)
    except (TypeError, ValueError):
        return None
    if max_price <= 0 or min_price <= 0 or min_price > max_price:
        logger.warning("wholesale_agent: nonsensical band for %s (min=%s max=%s) — skipping",
                       sku, min_price, max_price)
        return None
    return {
        "moq": int(row["moq"] or 1),
        "min_price": min_price,
        "max_price": max_price,
        "product_id": row["product_id"],
        "product_name": (row["product_name"] or "").strip(),
        "delivery_cost": float(row["delivery_cost"] or 0),
    }


def entry_moq(db: Session, sku: str) -> int:
    """The smallest MOQ this product has a wholesale price for.

    Used when a customer is already MARKED a wholesaler but hasn't named a
    quantity: they still deserve the bulk price, so we quote the entry-level slab
    rather than the retail one."""
    try:
        row = db.execute(
            text("SELECT MIN(moq) FROM wholesale_price WHERE sku_id = :sku"), {"sku": sku},
        ).first()
        return int(row[0]) if row and row[0] else 0
    except Exception:
        return 0


def is_marked_wholesaler(db: Session, phone: str) -> bool:
    """Is this customer tagged a Wholesaler on their customer record?

    The tag can be set by the AI when a bulk order is placed OR by a human agent
    watching the chat, which is the case that matters here: an operator who marks
    someone a wholesaler mid-conversation expects the very next reply to be a
    wholesale reply, without the customer having to restate a quantity."""
    try:
        from services.customer_category import WHOLESALER, get_customer_record
        record = get_customer_record(db, phone)
        return bool(record and int(record.get("category") or 0) == WHOLESALER)
    except Exception as exc:
        logger.debug("wholesale_agent: category lookup failed: %s", exc)
        return False


# Why a session entered the branch — shown to admins in the handover notice.
REASON_MARKED = "marked_wholesaler"
REASON_BULK_QTY = "bulk_quantity"
REASON_QTY_ANSWER = "quantity_answer"
REASON_IN_PROGRESS = "in_progress"

REASON_TEXT = {
    REASON_MARKED: "customer is marked a Wholesaler",
    REASON_BULK_QTY: "asked for a bulk quantity",
    REASON_QTY_ANSWER: "answered the quantity question with a bulk number",
    REASON_IN_PROGRESS: "negotiation already in progress",
}


def evaluate_entry(db: Session, session_id: int, phone: str, sku: str,
                   msg_qty: Optional[int] = None,
                   qty_is_field_answer: bool = False) -> dict:
    """Should this turn be answered by the Wholesale Agent, and for what quantity?

    Returns {"enter", "qty", "reason"}. `enter` is False when the product has no
    wholesale price for that quantity — there is nothing to negotiate with, so the
    retail flow must answer instead of inventing a discount.

    Four ways in, checked in this order:
      1. the negotiation is already running for this product;
      2. the message states a bulk quantity;
      3. a bulk quantity arrives as the ANSWER to "kitne pieces chahiye?";
      4. the customer is MARKED a wholesaler — then no quantity is needed at all
         and we quote from the entry slab.
    """
    out = {"enter": False, "qty": 0, "reason": ""}
    sku = (sku or "").strip()
    if not sku:
        return out

    threshold = qty_threshold()
    state = get_state(db, session_id)
    qty = 0
    reason = ""

    # A quantity STATED IN THIS MESSAGE wins over the one already being negotiated.
    # The other order round — in-progress first — meant that once a negotiation was
    # running, "40 pcs lelunga, kuch kam kijiye" was discarded and the buyer kept
    # being quoted for their original quantity. Raising the order is the strongest
    # buying signal there is; it must never be the one input we ignore.
    if msg_qty and int(msg_qty) >= threshold:
        qty = int(msg_qty)
        reason = REASON_QTY_ANSWER if qty_is_field_answer else REASON_BULK_QTY
    elif state["sku"] == sku and state["qty"]:
        qty, reason = state["qty"], REASON_IN_PROGRESS
    elif is_marked_wholesaler(db, phone):
        qty, reason = entry_moq(db, sku), REASON_MARKED

    if qty < 1 or not price_band(db, sku, qty):
        return out
    return {"enter": True, "qty": qty, "reason": reason}


def has_wholesale_pricing(db: Session, sku: str) -> bool:
    try:
        return bool(db.execute(
            text("SELECT 1 FROM wholesale_price WHERE sku_id = :sku LIMIT 1"), {"sku": sku},
        ).first())
    except Exception:
        return False


# ── The ladder ────────────────────────────────────────────────────────────────

def offer_for_stage(band: dict, stage: int) -> dict:
    """The single price Aria may quote at this rung.

    Never returns anything below `min_price`, whatever the stage — the floor is
    enforced here, not asked of the model."""
    max_price = band["max_price"]
    min_price = band["min_price"]
    stage = max(0, int(stage))

    if stage <= STAGE_OPENING:
        unit = max_price
        free_delivery = False
    elif stage == STAGE_FREE_DELIVERY:
        unit = max_price
        free_delivery = True
    else:
        step = min(stage - STAGE_FIRST_CUT + 1, _CONCESSION_STEPS)
        spread = max_price - min_price
        unit = max_price - (spread * step / _CONCESSION_STEPS)
        unit = round(unit)
        free_delivery = True

    unit = max(float(min_price), float(unit))
    at_floor = unit <= min_price + 0.5
    return {
        "stage": stage,
        "unit_price": round(unit, 2),
        "free_delivery": free_delivery,
        "delivery_cost": 0.0 if free_delivery else band["delivery_cost"],
        "is_final": at_floor,
    }


# ── Session state ─────────────────────────────────────────────────────────────

def get_state(db: Session, session_id: int) -> dict:
    ensure_columns(db)
    try:
        row = db.execute(
            text("SELECT wholesale_sku, wholesale_qty, wholesale_stage "
                 "FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).mappings().first()
    except Exception as exc:
        logger.debug("wholesale_agent: state read failed: %s", exc)
        return {"sku": "", "qty": 0, "stage": 0}
    if not row:
        return {"sku": "", "qty": 0, "stage": 0}
    return {
        "sku": (row["wholesale_sku"] or "").strip(),
        "qty": int(row["wholesale_qty"] or 0),
        "stage": int(row["wholesale_stage"] or 0),
    }


def set_state(db: Session, session_id: int, sku: str, qty: int, stage: int) -> bool:
    """Persist the rung. Returns False when nothing was written.

    An UPDATE that matches no row is the dangerous case: the ladder would silently
    never advance, so the customer haggles and the price never moves — which reads
    as a broken bot and kills the deal. It is logged as a warning rather than
    swallowed, because it can only mean the session row vanished."""
    ensure_columns(db)
    try:
        result = db.execute(
            text("UPDATE chat_sessions SET wholesale_sku = :sku, wholesale_qty = :qty, "
                 "wholesale_stage = :stage WHERE id = :sid"),
            {"sku": (sku or "")[:120], "qty": int(qty or 0), "stage": int(stage), "sid": session_id},
        )
        db.commit()
        if not result.rowcount:
            logger.warning("wholesale_agent: no chat_sessions row %s — negotiation state "
                           "cannot advance for this session", session_id)
            return False
        return True
    except Exception as exc:
        logger.warning("wholesale_agent: state write failed for session %s: %s", session_id, exc)
        db.rollback()
        return False


def reset(db: Session, session_id: int) -> None:
    """Drop the negotiation (product changed, or the order was placed)."""
    set_state(db, session_id, "", 0, 0)


# ── The context block handed to the model ─────────────────────────────────────

def build_context(db: Session, session_id: int, sku: str, qty: int,
                  product_name: str = "") -> Optional[str]:
    """The WHOLESALE NEGOTIATION block for generate_reply(extra_context=...), and
    the rung advance that goes with it.

    Returns None when this product has no wholesale slab for that quantity, which
    is the caller's signal to stay on the retail flow.

    Advancing here (rather than after the send) is deliberate: if the customer
    pushes back and the reply fails, the next attempt still moves the price. A
    repeated identical quote reads as a broken bot and kills the negotiation."""
    band = price_band(db, sku, qty)
    if not band:
        return None

    state = get_state(db, session_id)
    # Only a PRODUCT change starts a new negotiation. A QUANTITY change must not:
    # this used to require an exact qty match, so a buyer who said "40 pcs lelunga,
    # kuch kam kijiye" was thrown back to the opening price — every concession
    # already given silently retracted, mid-haggle. Live session 38 sat at the max
    # price for six turns that way, never touching the ₹63 the band allowed.
    same_product = state["sku"] == sku
    stage = state["stage"] if same_product else STAGE_OPENING
    offer = offer_for_stage(band, stage)

    # A bigger order should never carry a bigger per-piece price. With a sane price
    # book it cannot (a higher MOQ is a cheaper slab), so reaching the clamp below
    # means the slabs are mis-entered. When they are, the two rules collide and the
    # FLOOR wins: holding the smaller quantity's price would sell the bigger order
    # under its own floor, and losing money is worse than an awkward quote. We give
    # back as much of the difference as the floor allows and log the bad data.
    if same_product and 0 < state["qty"] < qty:
        prev_band = price_band(db, sku, state["qty"])
        if prev_band:
            prev_unit = offer_for_stage(prev_band, stage)["unit_price"]
            if prev_unit < offer["unit_price"]:
                held = max(prev_unit, float(band["min_price"]))
                if held > prev_unit:
                    logger.warning(
                        "wholesale price book: sku=%s slab for %s pcs (floor %s) is dearer than "
                        "the slab for %s pcs (quoted %s) — raising a quote on a BIGGER order",
                        sku, qty, band["min_price"], state["qty"], prev_unit,
                    )
                offer = {**offer, "unit_price": round(held, 2),
                         "is_final": held <= float(band["min_price"]) + 0.5}

    # Next push-back gets the next rung; once at the floor we stay there.
    set_state(db, session_id, sku, qty, stage if offer["is_final"] else stage + 1)

    name = product_name or band["product_name"] or "this product"
    unit = offer["unit_price"]
    total = unit * qty
    lines = [
        _rule("ws_frame", _FRAME_FALLBACK),
        # Deliberately avoids the word "slab": the rules forbid mentioning one, and
        # models parrot vocabulary they are handed.
        f"Product: {name} | Quantity: {qty} pieces (bulk pricing applies from {band['moq']} up).",
        "",
        _rule("ws_quote_header", _QUOTE_HEADER_FALLBACK),
        f"- Price: ₹{unit:,.0f} per piece.",
        f"- Order value: ₹{total:,.0f} for {qty} pieces.",
    ]
    if offer["free_delivery"]:
        lines.append("- Delivery: FREE (you are including it in this offer).")
    else:
        dc = offer["delivery_cost"]
        lines.append(f"- Delivery: {'free' if dc == 0 else f'₹{dc:,.0f} extra, charged at actual'}.")

    # This block used to carry its own "HOW TO NEGOTIATE" paragraph, which restated
    # the "Wholesale — How to negotiate" rule almost word for word. Editing that
    # rule in the Brain Map therefore changed nothing: the hardcoded copy arrived
    # right beside it and said the old thing. The paragraph is gone; the rule is
    # injected by the caller immediately before this block, and only the RUNG line
    # — the one thing that genuinely varies per step — is added here.
    #
    # Stage is tested BEFORE is_final, exactly as the old if/elif chain did: a slab
    # with no spread between max and min is "final" from its opening quote, and it
    # must still read as an opening quote, not as a last concession.
    if offer["stage"] == STAGE_OPENING:
        rung = _rule("ws_stage_opening")
    elif offer["stage"] == STAGE_FREE_DELIVERY:
        rung = _rule("ws_stage_free_delivery")
    elif offer["is_final"]:
        rung = _rule("ws_stage_final")
    else:
        rung = _rule("ws_stage_cut")
    if rung:
        lines.append(f"- {rung}")

    # Admin-authored Wholesale rules are appended by the caller, after the built-in
    # branch rules, so they are the last word on the negotiation.
    return "\n".join(lines)


def is_wholesale_session(db: Session, session_id: int) -> bool:
    return bool(get_state(db, session_id)["sku"])
