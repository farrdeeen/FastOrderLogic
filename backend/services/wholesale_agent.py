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
import re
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

# A negotiation untouched this long is over: the next enquiry starts at the
# opening quote again. Without an end, one that ran on Sep 25 was still "in
# progress" on Oct 4 (session 271): it pinned every message to that product and
# quoted its floor as the price of a different one. Orders an operator places by
# hand never call reset(), so this is the only thing that ends those.
_NEGOTIATION_TTL_HOURS = 72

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
        # The price actually QUOTED on the last turn, and whether delivery was
        # thrown in with it. Recorded rather than re-derived: a qty change or a
        # mis-entered slab clamp can move the price off the raw rung, and this
        # number is what the customer is agreeing to pay.
        "wholesale_unit_price": "DECIMAL(12,2) NULL",
        "wholesale_free_delivery": "TINYINT(1) NOT NULL DEFAULT 0",
        # Last time the ladder was touched. A negotiation idle longer than
        # _NEGOTIATION_TTL_HOURS is over (see get_state); NULL counts as over.
        "wholesale_at": "DATETIME NULL",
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
REASON_NO_PRICE_BOOK = "no_price_book"

REASON_TEXT = {
    REASON_MARKED: "customer is marked a Wholesaler",
    REASON_BULK_QTY: "asked for a bulk quantity",
    REASON_QTY_ANSWER: "answered the quantity question with a bulk number",
    REASON_IN_PROGRESS: "negotiation already in progress",
    REASON_NO_PRICE_BOOK: "bulk quantity but this product has NO wholesale price slab",
}

# Words that mark a number as a PIECE COUNT. A bare number is never read as a
# quantity: a message carries pincodes, phone numbers, prices and order ids, and
# reading "2250" in "mujhe 2250 mai mil raha hai" as 2,250 pieces would route a
# haggling retail buyer into a bulk negotiation.
_QTY_UNIT_WORDS = (
    "pcs", "pc", "pces", "piece", "pieces", "peice", "peices", "nos", "no's",
    "qty", "quantity", "unit", "units", "adad", "nag", "पीस", "नग", "पीसेस",
)
_QTY_UNITS_RE = "|".join(sorted(_QTY_UNIT_WORDS, key=len, reverse=True))
# "20 pcs" / "20pcs" / "pcs 20" / "qty: 20"
_QTY_AFTER_RE = re.compile(rf"(\d{{1,6}})\s*(?:{_QTY_UNITS_RE})\b", re.IGNORECASE)
_QTY_BEFORE_RE = re.compile(rf"\b(?:{_QTY_UNITS_RE})\s*[:=-]?\s*(\d{{1,6}})\b", re.IGNORECASE)


def quantity_in_text(message: str) -> Optional[int]:
    """A piece count stated in this message, found WITHOUT the LLM — or None.

    `understand_message` is the primary source of `quantity`, but it is one LLM
    call: a timeout, a 429 or a malformed JSON body makes it return None, and the
    bulk buyer then falls silently back to the retail flow at single-unit prices.
    Nothing else in the pipeline was watching the quantity, so the biggest order
    of the day depended on one helper call succeeding. This is the floor under it.

    Deliberately conservative — a number only counts when a unit word sits next to
    it. Missing a bulk enquiry costs one turn (the customer restates it); reading
    a pincode as a quantity quotes wholesale rates to a retail buyer."""
    text_value = str(message or "")
    if not text_value:
        return None
    found = [m.group(1) for m in _QTY_AFTER_RE.finditer(text_value)]
    found += [m.group(1) for m in _QTY_BEFORE_RE.finditer(text_value)]
    best = None
    for raw in found:
        try:
            n = int(raw)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= 1_000_000 and (best is None or n > best):
            best = n
    return best


def evaluate_entry(db: Session, session_id: int, phone: str, sku: str,
                   msg_qty: Optional[int] = None,
                   qty_is_field_answer: bool = False) -> dict:
    """Should this turn be answered by the Wholesale Agent, and for what quantity?

    Returns {"enter", "qty", "reason", "handover"}.

    `enter` is True only when there is a real price slab to negotiate from.
    `handover` is True when the customer HAS stated a bulk quantity but this
    product has no wholesale price at all: the agent cannot negotiate without a
    server-side floor, and the one thing it must never do is let the model invent
    a bulk discount. That case belongs to a human, and it used to fall through to
    the retail flow — a 50-piece enquiry answered at single-unit price with nobody
    alerted. Both flags false = an ordinary retail turn.

    Four ways in, checked in this order:
      1. the message states a bulk quantity;
      2. a bulk quantity arrives as the ANSWER to "kitne pieces chahiye?";
      3. the negotiation is already running for this product;
      4. the customer is MARKED a wholesaler — then no quantity is needed at all
         and we quote from the entry slab.
    A stated quantity under the threshold shuts all four: that turn is retail.
    """
    out = {"enter": False, "qty": 0, "reason": "", "handover": False}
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
    elif msg_qty:
        # A quantity under the threshold is a retail order, even from a marked
        # wholesaler or mid-negotiation. "2 pc antina bhej dijiye" used to enter
        # at the entry slab and quote a 10-piece price for two pieces.
        return out
    elif state["sku"] == sku and state["qty"]:
        qty, reason = state["qty"], REASON_IN_PROGRESS
    elif is_marked_wholesaler(db, phone):
        qty, reason = entry_moq(db, sku), REASON_MARKED

    if qty < 1:
        return out
    if not price_band(db, sku, qty):
        # Only a STATED quantity earns the handover. A marked wholesaler who has
        # named no quantity gets `qty` from entry_moq(), which is 0 when there is
        # no price book — so they never reach here. In-progress can't reach here
        # either: a running negotiation has a slab by definition. That leaves
        # exactly the case a human should see — someone asking for real bulk of a
        # product we have no bulk price for.
        if reason in (REASON_BULK_QTY, REASON_QTY_ANSWER):
            logger.info("wholesale: %s pcs of %s requested but there is NO price slab — handing to a human",
                        qty, sku)
            return {"enter": False, "qty": qty, "reason": REASON_NO_PRICE_BOOK, "handover": True}
        return out
    return {"enter": True, "qty": qty, "reason": reason, "handover": False}


def switches_product(negotiating: bool, msg_qty: Optional[int],
                     refers_current: bool, pushback: bool) -> bool:
    """May the product named in this message replace the one being negotiated?

    resolve_product_semantic() is a similarity search that always returns its
    closest match, so a bare haggle ("mujhe 2250 mai mil raha hai") re-resolved to
    another product and quoted off its price book (session 38). That turn is a
    push-back, so it keeps the deal. But pinning EVERY unquantified message did
    the opposite damage: "Mantra L1 price ??" stayed on the antenna, and the next
    "10 pc dealer price" quoted the antenna's ₹600 floor as Mantra's (session 271).
    A message that names something new and is not haggling is about that thing."""
    return not negotiating or bool(msg_qty) or not (refers_current or pushback)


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

_EMPTY_STATE = {"sku": "", "qty": 0, "stage": 0, "unit_price": 0.0, "free_delivery": False}


def get_state(db: Session, session_id: int) -> dict:
    ensure_columns(db)
    try:
        row = db.execute(
            text("SELECT wholesale_sku, wholesale_qty, wholesale_stage, "
                 "wholesale_unit_price, wholesale_free_delivery, "
                 "(wholesale_at IS NOT NULL AND wholesale_at > "
                 f"NOW() - INTERVAL {_NEGOTIATION_TTL_HOURS} HOUR) AS fresh "
                 "FROM chat_sessions WHERE id = :sid"),
            {"sid": session_id},
        ).mappings().first()
    except Exception as exc:
        # The two price columns are newer than the other three. If provisioning
        # them ever fails, read the rung anyway rather than losing the whole
        # negotiation: the ladder keeps working and only the billing hand-off
        # falls back to the catalogue price — the behaviour before they existed.
        logger.warning("wholesale_agent: price columns unreadable (%s) — falling back "
                       "to rung-only state; run scripts/migrate_wholesale_agent.py", exc)
        db.rollback()
        try:
            row = db.execute(
                text("SELECT wholesale_sku, wholesale_qty, wholesale_stage "
                     "FROM chat_sessions WHERE id = :sid"),
                {"sid": session_id},
            ).mappings().first()
        except Exception as exc2:
            logger.debug("wholesale_agent: state read failed: %s", exc2)
            return dict(_EMPTY_STATE)
        if not row:
            return dict(_EMPTY_STATE)
        return {**_EMPTY_STATE,
                "sku": (row["wholesale_sku"] or "").strip(),
                "qty": int(row["wholesale_qty"] or 0),
                "stage": int(row["wholesale_stage"] or 0)}
    if not row or not row["fresh"]:
        return dict(_EMPTY_STATE)
    return {
        "sku": (row["wholesale_sku"] or "").strip(),
        "qty": int(row["wholesale_qty"] or 0),
        "stage": int(row["wholesale_stage"] or 0),
        "unit_price": float(row["wholesale_unit_price"] or 0),
        "free_delivery": bool(row["wholesale_free_delivery"]),
    }


def set_state(db: Session, session_id: int, sku: str, qty: int, stage: int,
              unit_price: float = 0.0, free_delivery: bool = False) -> bool:
    """Persist the rung AND the price just quoted. Returns False when nothing was
    written.

    An UPDATE that matches no row is the dangerous case: the ladder would silently
    never advance, so the customer haggles and the price never moves — which reads
    as a broken bot and kills the deal. It is logged as a warning rather than
    swallowed, because it can only mean the session row vanished."""
    ensure_columns(db)
    try:
        result = db.execute(
            text("UPDATE chat_sessions SET wholesale_sku = :sku, wholesale_qty = :qty, "
                 "wholesale_stage = :stage, wholesale_unit_price = :unit, "
                 "wholesale_free_delivery = :freedel, wholesale_at = NOW() WHERE id = :sid"),
            {"sku": (sku or "")[:120], "qty": int(qty or 0), "stage": int(stage),
             "unit": round(float(unit_price or 0), 2), "freedel": 1 if free_delivery else 0,
             "sid": session_id},
        )
        db.commit()
        if not result.rowcount:
            logger.warning("wholesale_agent: no chat_sessions row %s — negotiation state "
                           "cannot advance for this session", session_id)
            return False
        return True
    except Exception as exc:
        # Same fallback as get_state: if the price columns are missing, still
        # advance the rung. A frozen ladder is the worst failure this module has —
        # the customer haggles and the price never moves.
        logger.warning("wholesale_agent: state write failed for session %s (%s) — retrying "
                       "without the price columns", session_id, exc)
        db.rollback()
        try:
            result = db.execute(
                text("UPDATE chat_sessions SET wholesale_sku = :sku, wholesale_qty = :qty, "
                     "wholesale_stage = :stage WHERE id = :sid"),
                {"sku": (sku or "")[:120], "qty": int(qty or 0), "stage": int(stage),
                 "sid": session_id},
            )
            db.commit()
            return bool(result.rowcount)
        except Exception as exc2:
            logger.warning("wholesale_agent: rung write also failed for session %s: %s",
                           session_id, exc2)
            db.rollback()
            return False


def reset(db: Session, session_id: int) -> None:
    """Drop the negotiation (product changed, or the order was placed)."""
    set_state(db, session_id, "", 0, 0, 0.0, False)


def settled_price(db: Session, session_id: int, sku: str, qty: int) -> Optional[dict]:
    """The price this order must be billed at, or None to price it at retail.

    This is the whole point of the branch: the customer agreed to a number Aria
    worked down to, so the order has to charge THAT, not the shelf price. It is
    read from the session — never from the order JSON — because a price the model
    is allowed to state is a price the customer can talk down.

    Ordering FEWER pieces than were negotiated does not keep the negotiated price:
    the slab that applies to the smaller quantity is dearer, so the quote is lifted
    to that slab's floor. Otherwise "negotiate 100, order 10" is a standing
    discount anyone can farm."""
    if not sku or qty < 1:
        return None
    state = get_state(db, session_id)
    if state["sku"] != sku or state["unit_price"] <= 0:
        return None

    unit = state["unit_price"]
    band = price_band(db, sku, qty)
    if not band:
        # Below the smallest MOQ — there is no wholesale slab for what they are
        # actually buying, so this is an ordinary retail order.
        logger.info("wholesale: session %s ordered %s pcs of %s — below any slab, "
                    "billing at retail", session_id, qty, sku)
        return None
    floor = float(band["min_price"])
    if unit < floor:
        logger.info("wholesale: session %s negotiated ₹%s for %s pcs but is ordering %s pcs — "
                    "lifting to the ₹%s floor of the slab that applies",
                    session_id, unit, state["qty"], qty, floor)
        unit = floor
    return {"sku": sku, "unit_price": round(unit, 2),
            "free_delivery": bool(state["free_delivery"]), "negotiated_qty": state["qty"]}


# ── The context block handed to the model ─────────────────────────────────────

def build_context(db: Session, session_id: int, sku: str, qty: int,
                  product_name: str = "", advance: bool = False) -> Optional[str]:
    """The WHOLESALE NEGOTIATION block for generate_reply(extra_context=...).

    Returns None when this product has no wholesale slab for that quantity, which
    is the caller's signal to stay on the retail flow.

    `advance` is True only when the customer pushed back on price this turn. The
    rung used to move on EVERY wholesale turn, so "Usi par", a GST answer and two
    questions about other products walked session 271 to the floor without a
    single haggle. Any other turn re-quotes the rung already on the table."""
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
    if advance and same_product and not offer_for_stage(band, stage)["is_final"]:
        stage += 1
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

    # Store the rung quoted RIGHT NOW and its price — the number the customer is
    # being asked to agree to, and the one the order must be billed at.
    set_state(db, session_id, sku, qty, stage,
              unit_price=offer["unit_price"], free_delivery=offer["free_delivery"])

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
