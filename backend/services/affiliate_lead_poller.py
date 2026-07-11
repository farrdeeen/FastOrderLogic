"""
services/affiliate_lead_poller.py
──────────────────────────────────
Sends the approved 'shop_now' WhatsApp template as soon as an affiliate logs a
new lead in the shared `affiliate_leads` table (same DB as mtm-store.com,
n_mtm_store_db), then tags the resulting chat session so the dashboard can
identify + filter affiliate-sourced conversations.

Primary trigger is the push webhook (routes/affiliate_webhook.py — mtm-store
POSTs the lead_id right after INSERT). The poll loop in this file is only a
slow BACKSTOP for leads the webhook missed (network blip, FastOrderLogic
mid-deploy, etc.) — default interval is minutes, not seconds, since it's not
the primary path. notify_lead_created_and_mark() is the shared entry point
both the webhook and the poller call.

Claim/mark pattern mirrors order_notification_poller.py. Status contract (see
mtm-store's affiliate-program-plan): affiliate_leads.whatsapp_status starts
'pending' (set by mtm-store on insert) and this writes back 'sent' /
'not_on_whatsapp' / 'failed' (+ whatsapp_sent_at). A 'failed' or
'not_on_whatsapp' result is the flag that tells the affiliate to go correct
the lead's phone number — no separate notification needed here.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from database import SessionLocal

logger = logging.getLogger(__name__)

_POLLER_TASK: Optional[asyncio.Task] = None

# Meta error code for "recipient phone number is not a WhatsApp user" —
# https://developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes
_NOT_ON_WHATSAPP_CODES = {131026}


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


# mtm-store fires the affiliate-lead-created webhook on EVERY create_lead call,
# including the "augment an existing open lead" path — and that path resets
# whatsapp_status back to 'pending' unconditionally, even if a shop_now was
# already sent moments earlier (e.g. affiliate adds a 2nd product to the same
# lead within seconds/minutes of the 1st). Without this cooldown, that reset
# makes the lead immediately re-claimable and triggers a 2nd marketing-template
# send to the same recipient in a burst — exactly what trips Meta's 131049
# "healthy ecosystem engagement" pacing cap. Since one lead_token always
# resolves the lead's CURRENT full cart (mtm-store's checkout.guest_lead_prefill
# reads it live at click time), there's no need to re-send just because the
# cart changed — the customer's existing link already covers it. So: skip
# reclaiming if a message went out (or was attempted) too recently; the
# backstop poller's normal ~5min cycle naturally becomes the delayed resend
# once the cooldown has passed.
_RESEND_COOLDOWN_SECONDS = _env_int("AFFILIATE_SHOP_NOW_RESEND_COOLDOWN_SECONDS", 180, minimum=0)


def _claim_lead(db: Session, lead_id: int) -> bool:
    # Re-read whatsapp_status fresh from the DB on every call (webhook resend or
    # poller pass) instead of trusting any earlier in-process result — a lead is
    # claimable whenever it isn't already 'sent' or mid-flight ('sending'), AND
    # whatsapp_sent_at is either unset or outside the resend cooldown (see
    # _RESEND_COOLDOWN_SECONDS above). This is what makes affiliate resends
    # (mtm-store resets the row to 'pending' and re-fires the webhook for the
    # same lead_id) actually go back out — just not in an immediate burst.
    cutoff = datetime.now() - timedelta(seconds=_RESEND_COOLDOWN_SECONDS)
    result = db.execute(
        text("""
            UPDATE affiliate_leads
            SET whatsapp_status = 'sending'
            WHERE id = :lid
              AND whatsapp_status NOT IN ('sent', 'sending')
              AND (whatsapp_sent_at IS NULL OR whatsapp_sent_at < :cutoff)
        """),
        {"lid": lead_id, "cutoff": cutoff},
    )
    db.commit()
    return result.rowcount == 1


def _mark_lead(db: Session, lead_id: int, status: str) -> None:
    db.execute(
        text("""
            UPDATE affiliate_leads
            SET whatsapp_status = :status, whatsapp_sent_at = :now
            WHERE id = :lid
        """),
        {"lid": lead_id, "status": status, "now": datetime.now()},
    )
    db.commit()


def _release_lead_claim(db: Session, lead_id: int) -> None:
    db.execute(
        text("""
            UPDATE affiliate_leads
            SET whatsapp_status = 'pending'
            WHERE id = :lid AND whatsapp_status = 'sending'
        """),
        {"lid": lead_id},
    )
    db.commit()


def _load_lead_context(db: Session, lead_id: int) -> Optional[dict]:
    row = db.execute(
        text("""
            SELECT
                al.id, al.affiliate_id, al.product_id, al.lead_phone,
                al.lead_name, al.lead_token,
                p.name AS product_name, p.slug AS product_slug, p.sku_id AS product_sku,
                a.full_name AS affiliate_full_name
            FROM affiliate_leads al
            JOIN products p ON p.product_id = al.product_id
            LEFT JOIN affiliates a ON a.id = al.affiliate_id
            WHERE al.id = :lid
            LIMIT 1
        """),
        {"lid": lead_id},
    ).mappings().first()
    return dict(row) if row else None


def _parse_combo_product_ids(raw) -> list[int]:
    """affiliate_leads.combo_product_ids is a JSON text column (e.g. '[12,45]'),
    pending on the live DB as of writing — see _load_combo_product_ids."""
    if not raw:
        return []
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    ids = []
    for value in values:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def _load_combo_product_ids(db: Session, lead_id: int) -> list[int]:
    """Read affiliate_leads.combo_product_ids for one lead, fetched separately
    from _load_lead_context (not joined into its core query) so that if this
    column is missing on whichever DB we're pointed at — it wasn't live yet as
    of the last schema check — only combo items are skipped, not every
    affiliate lead notification (single-product ones included). Auto-activates
    with zero further changes once the column lands. Mirrors the same
    defensive pattern already used for affiliate_lead_products below."""
    try:
        row = db.execute(
            text("SELECT combo_product_ids FROM affiliate_leads WHERE id = :lid"),
            {"lid": lead_id},
        ).first()
    except Exception:
        logger.debug(
            "Affiliate lead %s: combo_product_ids column not available yet — treating as no combo items",
            lead_id,
        )
        db.rollback()
        return []
    return _parse_combo_product_ids(row[0] if row else None)


def _load_lead_products(
    db: Session,
    lead_id: int,
    primary_product_id: int,
    combo_product_ids: Optional[list[int]] = None,
) -> list[dict]:
    """Full product set for a lead: the primary (affiliate_leads.product_id),
    any extras added via the affiliate_lead_products table, and any combo
    items from affiliate_leads.combo_product_ids (multi-product leads).
    Primary is always first in the returned list. Header image / button URLs
    still only use the primary product — this is purely for the body-text
    product name and the summed price.

    Defensive on the affiliate_lead_products lookup specifically: this table is
    a recent addition on mtm-store's side, so if it's missing/renamed/out of
    sync in any environment, every single-product lead would otherwise fail
    outright (whole function raises, lead gets silently released back to
    'pending', nothing ever sent) instead of just falling back to the primary
    product like before multi-product support existed.
    """
    product_ids = [primary_product_id]
    try:
        extra_rows = db.execute(
            text("""
                SELECT DISTINCT product_id
                FROM affiliate_lead_products
                WHERE lead_id = :lid AND product_id != :primary_id
            """),
            {"lid": lead_id, "primary_id": primary_product_id},
        ).fetchall()
        product_ids += [row[0] for row in extra_rows]
    except Exception:
        logger.warning(
            "Affiliate lead %s: could not read affiliate_lead_products (missing table/schema mismatch?) "
            "— falling back to primary product only", lead_id, exc_info=True,
        )
        db.rollback()

    for combo_id in (combo_product_ids or []):
        if combo_id not in product_ids:
            product_ids.append(combo_id)

    placeholders = ", ".join(f":pid_{i}" for i in range(len(product_ids)))
    params = {f"pid_{i}": pid for i, pid in enumerate(product_ids)}
    try:
        rows = db.execute(
            text(f"""
                SELECT
                    p.product_id,
                    p.name,
                    COALESCE(p.delivery_cost, 0) AS delivery_cost,
                    (
                        SELECT pc.price FROM product_colors pc
                        WHERE pc.product_id = p.product_id
                        ORDER BY pc.color_id ASC LIMIT 1
                    ) AS price
                FROM products p
                WHERE p.product_id IN ({placeholders})
            """),
            params,
        ).mappings().all()
    except Exception:
        logger.warning(
            "Affiliate lead %s: could not load product price/delivery for ids=%s",
            lead_id, product_ids, exc_info=True,
        )
        db.rollback()
        return []

    by_id = {row["product_id"]: dict(row) for row in rows}
    return [by_id[pid] for pid in product_ids if pid in by_id]


async def _match_catalogue_product(product_id: int, sku_hint: str, name_hint: str) -> Optional[dict]:
    """Reuse the same live mtm-store catalogue already used by the AI product-share
    flow (services/product_catalogue.py) — its `id` field is products.product_id,
    so this is a direct, reliable match for effective price + header image."""
    from services.product_catalogue import get_catalogue, search_products

    catalogue = await get_catalogue()
    match = next((p for p in catalogue if str(p.get("id")) == str(product_id)), None)
    if not match and sku_hint:
        match = next(
            (p for p in catalogue if (p.get("sku") or "").strip().lower() == sku_hint.strip().lower()),
            None,
        )
    if not match and name_hint:
        results = await search_products(name_hint, limit=3)
        match = results[0] if results else None
    return match


def _looks_like_not_on_whatsapp(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if response is None:
        return False
    try:
        body = response.json()
    except Exception:
        return False
    error = (body or {}).get("error") or {}
    return error.get("code") in _NOT_ON_WHATSAPP_CODES


def _extract_error_detail(exc: Exception) -> str:
    """Pull Meta's actual error message/code out of the API response when
    possible, instead of just the generic httpx exception string — this is
    what ends up in affiliate_leads.notes, since there's no server-log access
    from outside the VM."""
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            error = (response.json() or {}).get("error") or {}
            code = error.get("code")
            message = error.get("message") or error.get("error_user_msg") or ""
            details = (error.get("error_data") or {}).get("details") or ""
            parts = [p for p in (f"code={code}" if code else "", message, details) if p]
            if parts:
                return " | ".join(str(p) for p in parts)
        except Exception:
            pass
    return str(exc)[:500]


def _append_lead_note(db: Session, lead_id: int, note: str) -> None:
    try:
        db.execute(
            text("""
                UPDATE affiliate_leads
                SET notes = CONCAT(COALESCE(notes, ''), CASE WHEN notes IS NULL OR notes = '' THEN '' ELSE '\n' END, :note)
                WHERE id = :lid
            """),
            {"lid": lead_id, "note": note},
        )
        db.commit()
    except Exception:
        logger.debug("Could not append note to affiliate_leads %s", lead_id, exc_info=True)
        db.rollback()


async def notify_lead_created_and_mark(lead_id: int, source: str = "poller") -> dict:
    """Claim a lead, send the shop_now template, tag the chat, mark the result."""
    db = SessionLocal()
    try:
        if not _claim_lead(db, lead_id):
            # Either already sent/in-flight, or a message went out within the
            # resend cooldown (e.g. a rapid-fire augment) — the backstop poller
            # will pick this lead back up once whatsapp_sent_at clears the
            # cooldown, so no action needed here beyond logging.
            logger.info(
                "Affiliate lead notify skipped for %s from %s — already claimed/notified or within resend cooldown",
                lead_id, source,
            )
            return {"lead_id": lead_id, "skipped": "already_claimed_or_notified_or_cooldown"}

        ctx = _load_lead_context(db, lead_id)
        if not ctx:
            logger.warning("Affiliate lead %s: missing lead/product context", lead_id)
            _release_lead_claim(db, lead_id)
            return {"lead_id": lead_id, "skipped": "missing_context"}

        from services.chat_service import normalize_phone

        phone = normalize_phone(ctx["lead_phone"] or "")
        if not phone:
            logger.warning("Affiliate lead %s: invalid lead_phone %r", lead_id, ctx.get("lead_phone"))
            _mark_lead(db, lead_id, "failed")
            _append_lead_note(db, lead_id, f"[whatsapp_error {datetime.now():%Y-%m-%d %H:%M}] Invalid phone number: {ctx.get('lead_phone')!r}")
            return {"lead_id": lead_id, "skipped": "invalid_phone"}

        from services.product_catalogue import format_price

        # Header image + "View Details"/"Order Now" button URLs always use the
        # PRIMARY product only — mtm-store's checkout resolves the full product
        # set from the lead_token regardless of which single product's slug is
        # in the URL, so no change needed there for multi-product leads.
        product = await _match_catalogue_product(
            ctx["product_id"], ctx.get("product_sku") or "", ctx.get("product_name") or "",
        )
        image_url = (product or {}).get("image_url") or ""
        slug = (product or {}).get("slug") or ctx.get("product_slug") or ""

        # Body text (name + price) reflects the FULL product set — a lead can now
        # have more than one product via affiliate_lead_products and/or
        # combo_product_ids. Kept to ONE shop_now send per lead regardless of
        # cart size (see notify_lead_created_and_mark docstring and
        # _RESEND_COOLDOWN_SECONDS above) — Meta's 131049 "healthy ecosystem
        # engagement" pacing cap is per-recipient/per-marketing-template, so
        # multiple sends for the same lead would only make it worse.
        combo_product_ids = _load_combo_product_ids(db, lead_id)
        lead_products = _load_lead_products(db, lead_id, ctx["product_id"], combo_product_ids)

        primary_name = (
            (product or {}).get("name")
            or (lead_products[0]["name"] if lead_products else None)
            or ctx.get("product_name")
            or "this product"
        )
        item_count = len(lead_products) if lead_products else 1
        # Single line, no newlines/tabs/4+ consecutive spaces — Meta rejects
        # template params that don't meet this. Both branches already satisfy
        # it: primary_name is a plain product name, and the multi-item phrase
        # below is a fixed, always-compliant format.
        product_name = (
            f"Multiple products ({item_count} items)" if item_count > 1 else primary_name
        )

        if lead_products:
            total_amount = sum(
                float(p.get("price") or 0) + float(p.get("delivery_cost") or 0)
                for p in lead_products
            )
            offer_price = format_price(total_amount, "INR") or ""
        else:
            offer_price = ""

        if not image_url or not offer_price or not slug:
            logger.warning(
                "Affiliate lead %s: could not resolve product data (image=%s price=%s slug=%s)",
                lead_id, bool(image_url), bool(offer_price), bool(slug),
            )
            _mark_lead(db, lead_id, "failed")
            _append_lead_note(
                db, lead_id,
                f"[whatsapp_error {datetime.now():%Y-%m-%d %H:%M}] Could not resolve product data "
                f"(image={bool(image_url)} price={bool(offer_price)} slug={bool(slug)})",
            )
            return {"lead_id": lead_id, "skipped": "missing_product_data"}

        lt = ctx["lead_token"]
        view_details_suffix = f"{slug}?lt={lt}"
        order_now_suffix = f"{slug}?lt={lt}&buy=1"

        from services.whatsapp_service import send_shop_now_template

        try:
            wa_resp = await send_shop_now_template(
                to=phone,
                image_url=image_url,
                product_name=product_name,
                offer_price=offer_price,
                order_now_suffix=order_now_suffix,
                view_details_suffix=view_details_suffix,
            )
        except Exception as exc:
            status = "not_on_whatsapp" if _looks_like_not_on_whatsapp(exc) else "failed"
            detail = _extract_error_detail(exc)
            logger.warning("shop_now template send failed for lead %s (%s): %s", lead_id, status, detail)
            _mark_lead(db, lead_id, status)
            _append_lead_note(db, lead_id, f"[whatsapp_error {datetime.now():%Y-%m-%d %H:%M}] {detail}")
            return {"lead_id": lead_id, "whatsapp_status": status, "errors": [detail]}

        # send_template_message() doesn't raise when WA credentials are missing —
        # it returns {"status": "skipped", ...} instead. Treat that as a failure
        # too, otherwise a config gap would silently get marked 'sent'.
        if (wa_resp or {}).get("status") == "skipped":
            detail = f"WhatsApp send skipped: {(wa_resp or {}).get('reason', 'unknown')}"
            logger.warning("shop_now template send skipped for lead %s: %s", lead_id, detail)
            _mark_lead(db, lead_id, "failed")
            _append_lead_note(db, lead_id, f"[whatsapp_error {datetime.now():%Y-%m-%d %H:%M}] {detail}")
            return {"lead_id": lead_id, "whatsapp_status": "failed", "errors": [detail]}

        wa_id = (wa_resp or {}).get("messages", [{}])[0].get("id")

        from services.chat_service import ensure_chat_session_columns, get_or_create_session, save_message

        ensure_chat_session_columns(db)
        session = get_or_create_session(db, phone, ctx.get("lead_name") or "")
        affiliate_label = ctx.get("affiliate_full_name") or f"Affiliate #{ctx['affiliate_id']}"
        db.execute(
            text("""
                UPDATE chat_sessions
                SET lead_source = 'affiliate', affiliate_name = :aname,
                    affiliate_lead_id = :lid, updated_at = :now
                WHERE id = :sid
            """),
            {"aname": affiliate_label, "lid": lead_id, "now": datetime.now(), "sid": session["id"]},
        )
        db.commit()

        save_message(
            db, session["id"], "system",
            f"[template:shop_now] {product_name} / {offer_price} (via {affiliate_label})",
            wa_message_id=wa_id,
            meta={
                "flow": "affiliate_shop_now",
                "affiliate_lead_id": lead_id,
                "affiliate_id": ctx["affiliate_id"],
            },
        )

        _mark_lead(db, lead_id, "sent")
        logger.info("shop_now template sent for lead %s to %s (affiliate=%s)", lead_id, phone, affiliate_label)
        return {"lead_id": lead_id, "whatsapp_status": "sent", "wa_message_id": wa_id}
    except Exception as exc:
        logger.exception("Affiliate lead notify exception for %s from %s: %s", lead_id, source, exc)
        try:
            _release_lead_claim(db, lead_id)
        except Exception:
            logger.debug("Could not release affiliate lead claim for %s", lead_id, exc_info=True)
        return {"lead_id": lead_id, "errors": [str(exc)]}
    finally:
        db.close()


def _candidate_lead_ids(db: Session, batch_size: int) -> list[int]:
    rows = db.execute(
        text("""
            SELECT id FROM affiliate_leads
            WHERE whatsapp_status = 'pending'
            ORDER BY created_at ASC
            LIMIT :lim
        """),
        {"lim": batch_size},
    ).fetchall()
    return [row[0] for row in rows]


async def run_affiliate_lead_poll_once() -> int:
    batch_size = _env_int("AFFILIATE_LEAD_NOTIFY_BATCH", 20)
    db = SessionLocal()
    try:
        lead_ids = _candidate_lead_ids(db, batch_size)
    finally:
        db.close()

    if lead_ids:
        logger.info("Affiliate lead WhatsApp notify poll candidates=%d", len(lead_ids))
    for lead_id in lead_ids:
        await notify_lead_created_and_mark(lead_id, source="poller")
    return len(lead_ids)


async def _affiliate_lead_notify_loop() -> None:
    # Backstop only — the webhook (routes/affiliate_webhook.py) is the primary,
    # instant trigger. This just mops up anything the webhook call missed, so a
    # long interval is fine and keeps this loop's DB/CPU footprint negligible.
    interval = _env_int("AFFILIATE_LEAD_POLL_SECONDS", 300)
    while True:
        try:
            await run_affiliate_lead_poll_once()
        except Exception:
            logger.exception("Affiliate lead WhatsApp notify poll cycle failed")
        await asyncio.sleep(interval)


def start_affiliate_lead_poller() -> Optional[asyncio.Task]:
    global _POLLER_TASK
    if not _env_bool("AFFILIATE_LEAD_POLLER_ENABLED", True):
        logger.info("Affiliate lead WhatsApp notify poller disabled by AFFILIATE_LEAD_POLLER_ENABLED")
        return None

    if _POLLER_TASK and not _POLLER_TASK.done():
        return _POLLER_TASK

    _POLLER_TASK = asyncio.create_task(_affiliate_lead_notify_loop())
    logger.info(
        "Affiliate lead WhatsApp backstop poller started interval=%ss batch=%s (primary trigger is the webhook)",
        _env_int("AFFILIATE_LEAD_POLL_SECONDS", 300),
        _env_int("AFFILIATE_LEAD_NOTIFY_BATCH", 20),
    )
    return _POLLER_TASK
