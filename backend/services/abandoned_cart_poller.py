"""
services/abandoned_cart_poller.py
─────────────────────────────────
Sends the approved 'abandoned_cart' WhatsApp template to a customer who left
items in their cart and did not order, then logs the send into their chat thread
so a reply lands in the normal conversation.

    Header : Your product awaits you in your cart
    Body   : Hello, {{1}},
             You have left {{2}} in your cart, proceed with checkout and get
             your product within 4-5 Days.
             Please feel free to message here if you have any queries.
    Button : View Cart → https://mtm-store.com/cart?ct={{1}}

Claim/mark pattern mirrors affiliate_lead_poller.py, with one difference that
matters: affiliate leads carry their own whatsapp_status column, but `carts` is
the storefront's table and we do not write to it. The send ledger is our own
`cart_reminders` table instead (see migrations/2026-08-21_add_cart_reminders.sql
for why its primary key is (cart_id, cart_updated_at)).

WHAT "ABANDONED" MEANS HERE
──────────────────────────
Identical to the dashboard's drop-off funnel (routes/dashboard.py
_abandoned_cart_cte), so the reminder and the KPI can never disagree: a cart
that still holds cart_items and whose customer placed no order at or after the
cart's last activity. The store empties a cart when it converts, so leftover
items are exactly the unconverted ones.

THREE WINDOWS, ALL LOAD-BEARING
───────────────────────────────
1. DELAY (30 min). Measured against live data, 524 of 796 converting customers
   ordered within 30 minutes of their last cart activity — so at +30min the
   conversion curve has flattened and a reminder is no longer premature. It has
   NOT gone to zero (3 more converted in the 30-60min bucket), which is why
   eligibility is re-checked again at send time and not only at selection.

2. FLOOR (24 h). Without a lower bound the first run would message the entire
   historical backlog: 372 carts qualify as abandoned right now and 223 of them
   are over 30 days old. Those are stale — the product may have been repriced or
   delisted — and 372 marketing templates in one burst is exactly what trips
   Meta's 131049 pacing cap. The floor keeps each cycle to the ~3-5 carts that
   were actually abandoned today.

3. COOLDOWN (7 d). The composite primary key already makes one abandonment
   un-resendable, but a customer who edits their cart moves updated_at and
   becomes a new, legitimately claimable row. The cooldown stops an indecisive
   shopper from collecting a reminder per edit.
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal

logger = logging.getLogger(__name__)

_POLLER_TASK: Optional[asyncio.Task] = None
_TABLE_READY = False

# Meta error code for "recipient phone number is not a WhatsApp user" — same
# meaning as in affiliate_lead_poller.
_NOT_ON_WHATSAPP_CODES = {131026}


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


# ── schema ───────────────────────────────────────────────────────────────────

_CREATE_LEDGER = """
CREATE TABLE IF NOT EXISTS cart_reminders (
  cart_id          INT NOT NULL,
  cart_updated_at  DATETIME NOT NULL,
  customer_id      INT NULL,
  phone            VARCHAR(20) NULL,
  status           VARCHAR(20) NOT NULL DEFAULT 'sending',
  product_label    VARCHAR(255) NULL,
  wa_message_id    VARCHAR(128) NULL,
  error            VARCHAR(500) NULL,
  claimed_at       DATETIME NOT NULL,
  sent_at          DATETIME NULL,
  PRIMARY KEY (cart_id, cart_updated_at),
  KEY idx_cart_reminders_claimed (claimed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


def ensure_cart_reminders_table(db: Session) -> bool:
    """Self-provision the send ledger. Safe to race — CREATE TABLE IF NOT EXISTS
    is idempotent, which is what every Gunicorn worker calling it needs."""
    global _TABLE_READY
    if _TABLE_READY:
        return True
    try:
        db.execute(text(_CREATE_LEDGER))
        db.commit()
        _TABLE_READY = True
        return True
    except Exception as exc:
        db.rollback()
        logger.warning("Could not ensure cart_reminders table: %s", exc)
        return False


# ── eligibility ──────────────────────────────────────────────────────────────

# Kept as a module constant so tests execute the real SQL rather than a
# paraphrase of it (tests/test_abandoned_cart.py).
#
# JOIN customer, not LEFT JOIN: 5 of the 372 abandoned carts have no customer
# row at all and 131 more have no mobile. Neither can be messaged, so they are
# filtered in SQL rather than fetched and discarded.
ELIGIBLE_CARTS_SQL = """
SELECT c.cart_id,
       c.customer_id,
       COALESCE(c.updated_at, c.created_at) AS cart_at,
       NULLIF(TRIM(cu.name), '')   AS cust_name,
       NULLIF(TRIM(cu.mobile), '') AS cust_mobile
FROM carts c
JOIN customer cu ON cu.customer_id = c.customer_id
WHERE COALESCE(c.updated_at, c.created_at) <= :delay_cutoff
  AND COALESCE(c.updated_at, c.created_at) >= :floor_cutoff
  AND NULLIF(TRIM(cu.mobile), '') IS NOT NULL
  AND EXISTS (
        SELECT 1 FROM cart_items ci WHERE ci.cart_id = c.cart_id
      )
  AND NOT EXISTS (
        SELECT 1 FROM orders o
        WHERE o.customer_id = c.customer_id
          AND o.created_at >= COALESCE(c.updated_at, c.created_at)
      )
  AND NOT EXISTS (
        SELECT 1 FROM cart_reminders r
        WHERE r.cart_id = c.cart_id
          AND r.claimed_at >= :cooldown_cutoff
      )
ORDER BY cart_at ASC
LIMIT :lim
"""

# The same abandonment test for ONE cart, re-run immediately before the send.
# `cart_updated_at = :cart_at` is the important half: if the customer touched
# their cart between selection and send they are active right now, and this
# cycle's watermark is stale — skipping lets the next cycle pick up the new one.
STILL_ABANDONED_SQL = """
SELECT 1
FROM carts c
WHERE c.cart_id = :cart_id
  AND COALESCE(c.updated_at, c.created_at) = :cart_at
  AND EXISTS (
        SELECT 1 FROM cart_items ci WHERE ci.cart_id = c.cart_id
      )
  AND NOT EXISTS (
        SELECT 1 FROM orders o
        WHERE o.customer_id = c.customer_id
          AND o.created_at >= COALESCE(c.updated_at, c.created_at)
      )
"""

# Newest line first — that is the item the customer was looking at when they
# left, so it is the one worth naming in the message.
CART_ITEMS_SQL = """
SELECT COALESCE(p.name, 'your item') AS name,
       pm.name AS model_name,
       pc.name AS color_name
FROM cart_items ci
LEFT JOIN products p        ON p.product_id = ci.product_id
LEFT JOIN product_models pm ON pm.model_id  = ci.model_id
LEFT JOIN product_colors pc ON pc.color_id  = ci.color_id
WHERE ci.cart_id = :cart_id
ORDER BY ci.added_at DESC, ci.item_id DESC
"""


# ── template parameter hygiene ───────────────────────────────────────────────

def _wa_param(value: str, limit: int) -> str:
    """Collapse to a single clean line and truncate.

    Meta rejects a template parameter containing a newline, a tab, or 4+
    consecutive spaces. Product names are staff-editable free text, so this is a
    trust boundary and not a formality — one pasted newline would otherwise fail
    every send for that product with a 132000-class error.
    """
    text_ = re.sub(r"\s+", " ", str(value or "")).strip()
    return text_[: limit - 1].rstrip() + "…" if len(text_) > limit else text_


def build_product_label(items: list[dict], limit: int = 90) -> str:
    """Template {{2}} — reads inside "You have left ___ in your cart".

    21 of 372 abandoned carts hold more than one line and the template has a
    single slot, so extra lines become a count rather than being dropped
    silently.
    """
    if not items:
        return "an item"

    first = items[0]
    variant = " · ".join(
        v for v in (first.get("model_name"), first.get("color_name"))
        if v and str(v).strip() and str(v).strip().upper() != "DEFAULT"
    )
    name = f"{first.get('name')} ({variant})" if variant else str(first.get("name") or "")

    extra = len(items) - 1
    if extra:
        suffix = f" and {extra} more item" + ("s" if extra > 1 else "")
        # Truncate the NAME so the count survives — "and 2 more items" is the
        # part that stops the message from being wrong.
        return _wa_param(name, limit - len(suffix)) + suffix
    return _wa_param(name, limit)


def build_greeting_name(raw_name: str, limit: int = 60) -> str:
    """Template {{1}}. Business names ("JANTA CYBER CAFE") are common and fine
    as-is; only the 5 carts with no name at all need the fallback."""
    return _wa_param(raw_name, limit) or "there"


def is_sendable_phone(phone: str) -> bool:
    """Strict check on chat_service.normalize_phone's output.

    normalize_phone does NOT guarantee a valid number — given '123' it logs a
    warning and returns '123', which is truthy and would be handed to Meta as a
    recipient. Live `customer.mobile` really does contain such rows (two 4-digit
    values, one 6-digit, six 9-digit), so the guard fires on real data.
    """
    return bool(re.fullmatch(r"91[6-9]\d{9}", phone or ""))


# ── cart link token ──────────────────────────────────────────────────────────

def build_cart_token(customer_id: int) -> str:
    """The `ct` value for the View Cart button — https://mtm-store.com/cart?ct={{1}}

    Same 24h HS256 login JWT the storefront already issues; mtm-store's
    useBootstrap reads ?ct=, writes it to localStorage as mtm_token and hydrates
    the session, which is what makes the link open THAT customer's cart.

    The token is not optional. WhatsApp opens links in its own in-app browser,
    which does not share storage with the browser the cart was built in — so an
    untokenised /cart link shows an empty cart to nearly every recipient. A
    reminder pointing at an empty cart is worse than no reminder, which is why a
    missing secret fails the send instead of degrading to a plain link.
    """
    secret = os.getenv("STORE_JWT_SECRET", "").strip()
    if not secret:
        return ""
    from jose import jwt

    hours = _env_int("ABANDONED_CART_TOKEN_HOURS", 24, minimum=1)
    return jwt.encode(
        {
            "sub": str(customer_id),
            "exp": datetime.now(timezone.utc) + timedelta(hours=hours),
        },
        secret,
        algorithm=os.getenv("STORE_JWT_ALGORITHM", "HS256"),
    )


# ── ledger ───────────────────────────────────────────────────────────────────

def _claim_cart(db: Session, cart: dict, phone: str) -> bool:
    """Atomically claim one (cart, watermark) for sending.

    INSERT IGNORE against the composite primary key IS the lock: schedulers run
    in every Gunicorn worker, and exactly one of them gets rowcount 1.
    """
    result = db.execute(
        text("""
            INSERT IGNORE INTO cart_reminders
                (cart_id, cart_updated_at, customer_id, phone, status, claimed_at)
            VALUES (:cart_id, :cart_at, :customer_id, :phone, 'sending', :now)
        """),
        {
            "cart_id": cart["cart_id"],
            "cart_at": cart["cart_at"],
            "customer_id": cart["customer_id"],
            "phone": phone,
            "now": datetime.now(),
        },
    )
    db.commit()
    return result.rowcount == 1


def _mark(db: Session, cart: dict, status: str, *, label: str = "",
          wa_message_id: str = "", error: str = "") -> None:
    db.execute(
        text("""
            UPDATE cart_reminders
            SET status = :status,
                product_label = COALESCE(NULLIF(:label, ''), product_label),
                wa_message_id = COALESCE(NULLIF(:wa_id, ''), wa_message_id),
                error = NULLIF(:error, ''),
                sent_at = CASE WHEN :status = 'sent' THEN :now ELSE sent_at END
            WHERE cart_id = :cart_id AND cart_updated_at = :cart_at
        """),
        {
            "status": status, "label": label[:255], "wa_id": wa_message_id[:128],
            "error": error[:500], "now": datetime.now(),
            "cart_id": cart["cart_id"], "cart_at": cart["cart_at"],
        },
    )
    db.commit()


def _looks_like_not_on_whatsapp(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if response is None:
        return False
    try:
        code = ((response.json() or {}).get("error") or {}).get("code")
        return int(code) in _NOT_ON_WHATSAPP_CODES
    except Exception:
        return False


def _extract_error_detail(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            error = ((response.json() or {}).get("error") or {})
            parts = [
                str(p) for p in (
                    f"code={error.get('code')}" if error.get("code") else "",
                    error.get("message") or "",
                    (error.get("error_data") or {}).get("details") or "",
                ) if p
            ]
            if parts:
                return " | ".join(parts)
        except Exception:
            pass
    return str(exc)[:500]


# ── send ─────────────────────────────────────────────────────────────────────

async def remind_cart(cart: dict) -> dict:
    """Claim one cart, re-verify, send the template, log it, mark the result."""
    from services.chat_service import normalize_phone

    db = SessionLocal()
    try:
        phone = normalize_phone(cart.get("cust_mobile") or "")
        if not is_sendable_phone(phone):
            # Claim it anyway: the number will not fix itself, and an unclaimed
            # cart would be re-selected and re-logged on every single cycle.
            if _claim_cart(db, cart, phone):
                _mark(db, cart, "skipped",
                      error=f"unusable mobile {cart.get('cust_mobile')!r}")
            return {"cart_id": cart["cart_id"], "skipped": "invalid_phone"}

        if not _claim_cart(db, cart, phone):
            return {"cart_id": cart["cart_id"], "skipped": "already_claimed"}

        # Between selection and now the customer may have ordered or gone back
        # to the cart — at +30min the conversion curve is flat but not zero.
        if not db.execute(
            text(STILL_ABANDONED_SQL),
            {"cart_id": cart["cart_id"], "cart_at": cart["cart_at"]},
        ).fetchone():
            _mark(db, cart, "skipped", error="converted or cart changed before send")
            logger.info("Abandoned-cart reminder skipped for cart %s — no longer abandoned",
                        cart["cart_id"])
            return {"cart_id": cart["cart_id"], "skipped": "no_longer_abandoned"}

        items = [dict(r) for r in db.execute(
            text(CART_ITEMS_SQL), {"cart_id": cart["cart_id"]}
        ).mappings().all()]
        product_label = build_product_label(items)
        greeting = build_greeting_name(cart.get("cust_name") or "")

        token = build_cart_token(cart["customer_id"])
        if not token:
            detail = "STORE_JWT_SECRET is not set — cannot build the View Cart link"
            logger.error("Abandoned-cart reminder for cart %s: %s", cart["cart_id"], detail)
            _mark(db, cart, "failed", label=product_label, error=detail)
            return {"cart_id": cart["cart_id"], "skipped": "no_cart_token"}

        from services.whatsapp_service import send_abandoned_cart_template

        try:
            wa_resp = await send_abandoned_cart_template(
                to=phone,
                customer_name=greeting,
                product_name=product_label,
                cart_token=token,
            )
        except Exception as exc:
            status = "not_on_whatsapp" if _looks_like_not_on_whatsapp(exc) else "failed"
            detail = _extract_error_detail(exc)
            logger.warning("abandoned_cart template send failed for cart %s (%s): %s",
                           cart["cart_id"], status, detail)
            _mark(db, cart, status, label=product_label, error=detail)
            return {"cart_id": cart["cart_id"], "status": status, "errors": [detail]}

        # send_template_message() returns {"status": "skipped"} instead of
        # raising when WA credentials are missing — marking that 'sent' would
        # burn the cart's only reminder on a message nobody received.
        if (wa_resp or {}).get("status") == "skipped":
            detail = f"WhatsApp send skipped: {(wa_resp or {}).get('reason', 'unknown')}"
            logger.warning("abandoned_cart send skipped for cart %s: %s", cart["cart_id"], detail)
            _mark(db, cart, "failed", label=product_label, error=detail)
            return {"cart_id": cart["cart_id"], "status": "failed", "errors": [detail]}

        wa_id = (wa_resp or {}).get("messages", [{}])[0].get("id") or ""

        from services.chat_service import (
            ensure_chat_session_columns, get_or_create_session, save_message,
        )

        ensure_chat_session_columns(db)
        session = get_or_create_session(db, phone, cart.get("cust_name") or "")
        # Link the thread to the store customer (none of these sessions had a
        # customer_id, so a reply would otherwise arrive with no order history)
        # and tag lead_source — same column + badge mechanism 'affiliate' and
        # 'indiamart' already use, so ConversationsList shows staff why this
        # chat exists without a new field.
        db.execute(
            text("""
                UPDATE chat_sessions
                SET customer_id = COALESCE(customer_id, :cid),
                    lead_source = COALESCE(NULLIF(lead_source, ''), 'abandoned_cart'),
                    updated_at = :now
                WHERE id = :sid
            """),
            {"cid": cart["customer_id"], "now": datetime.now(), "sid": session["id"]},
        )
        db.commit()

        save_message(
            db, session["id"], "system",
            f"[template:abandoned_cart] {product_label}",
            wa_message_id=wa_id,
            meta={
                "flow": "abandoned_cart",
                "cart_id": cart["cart_id"],
                "customer_id": cart["customer_id"],
            },
        )

        _mark(db, cart, "sent", label=product_label, wa_message_id=wa_id)
        logger.info("abandoned_cart reminder sent for cart %s to %s (%s)",
                    cart["cart_id"], phone, product_label)
        return {"cart_id": cart["cart_id"], "status": "sent", "wa_message_id": wa_id}

    except Exception as exc:
        logger.exception("Abandoned-cart reminder failed for cart %s: %s",
                         cart.get("cart_id"), exc)
        try:
            _mark(db, cart, "failed", error=str(exc)[:500])
        except Exception:
            logger.debug("Could not mark cart_reminders row for %s", cart.get("cart_id"),
                         exc_info=True)
        return {"cart_id": cart.get("cart_id"), "errors": [str(exc)]}
    finally:
        db.close()


def _eligible_carts(db: Session, limit: int) -> list[dict]:
    now = datetime.now()
    return [dict(r) for r in db.execute(
        text(ELIGIBLE_CARTS_SQL),
        {
            "delay_cutoff": now - timedelta(minutes=_env_int("ABANDONED_CART_DELAY_MINUTES", 30, minimum=1)),
            "floor_cutoff": now - timedelta(hours=_env_int("ABANDONED_CART_MAX_AGE_HOURS", 24, minimum=1)),
            "cooldown_cutoff": now - timedelta(days=_env_int("ABANDONED_CART_COOLDOWN_DAYS", 7, minimum=0)),
            "lim": limit,
        },
    ).mappings().all()]


async def run_abandoned_cart_poll_once() -> int:
    """One cycle. Returns the number of carts acted on."""
    limit = _env_int("ABANDONED_CART_BATCH", 20, minimum=1)
    db = SessionLocal()
    try:
        if not ensure_cart_reminders_table(db):
            return 0
        carts = _eligible_carts(db, limit)
    except Exception:
        logger.exception("Abandoned-cart candidate query failed")
        return 0
    finally:
        db.close()

    if not carts:
        return 0

    # Dry run writes NO ledger row on purpose — a rehearsal that claimed carts
    # would silently consume the very sends it was rehearsing.
    if _env_bool("ABANDONED_CART_DRY_RUN", False):
        for cart in carts:
            logger.info("[dry-run] abandoned_cart → cart=%s customer=%s mobile=%s at=%s",
                        cart["cart_id"], cart["customer_id"], cart["cust_mobile"], cart["cart_at"])
        return len(carts)

    logger.info("Abandoned-cart reminder candidates=%d", len(carts))
    for cart in carts:
        await remind_cart(cart)
    return len(carts)


async def _abandoned_cart_loop() -> None:
    interval = _env_int("ABANDONED_CART_POLL_SECONDS", 300, minimum=30)
    while True:
        try:
            await run_abandoned_cart_poll_once()
        except Exception:
            logger.exception("Abandoned-cart reminder cycle failed")
        await asyncio.sleep(interval)


def start_abandoned_cart_poller() -> Optional[asyncio.Task]:
    global _POLLER_TASK
    if not _env_bool("ABANDONED_CART_POLLER_ENABLED", False):
        logger.info("Abandoned-cart reminder poller disabled by ABANDONED_CART_POLLER_ENABLED")
        return None

    if _POLLER_TASK and not _POLLER_TASK.done():
        return _POLLER_TASK

    _POLLER_TASK = asyncio.create_task(_abandoned_cart_loop())
    logger.info(
        "Abandoned-cart reminder poller started interval=%ss delay=%smin max_age=%sh "
        "cooldown=%sd batch=%s dry_run=%s",
        _env_int("ABANDONED_CART_POLL_SECONDS", 300, minimum=30),
        _env_int("ABANDONED_CART_DELAY_MINUTES", 30, minimum=1),
        _env_int("ABANDONED_CART_MAX_AGE_HOURS", 24, minimum=1),
        _env_int("ABANDONED_CART_COOLDOWN_DAYS", 7, minimum=0),
        _env_int("ABANDONED_CART_BATCH", 20, minimum=1),
        _env_bool("ABANDONED_CART_DRY_RUN", False),
    )
    return _POLLER_TASK
