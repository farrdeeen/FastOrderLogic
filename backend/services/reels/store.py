"""
services/reels/store.py
───────────────────────
MySQL persistence for reels. Tables self-provision via CREATE TABLE IF NOT
EXISTS on first use — the same pattern services/chat_summary_service.py uses — so
a fresh deploy needs no manual migration step (the .sql file in backend/migrations
is documentation only).

Three tables:
    reels           — one row per generated reel (status, final URL, ₹ spend)
    reel_segments   — one row per middle segment (source photo, template, drift
                      score, per-segment status + cost) — the unit of regeneration
    reel_assets     — the fixed intro/outro clips (never AI-generated per request)

Raw SQL (not ORM) to match how the pollers in this codebase talk to the DB and to
keep the feature's schema fully self-contained here.
"""

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from database import SessionLocal

from . import config

logger = logging.getLogger(__name__)

_PROVISIONED = False

_DDL = [
    """
    CREATE TABLE IF NOT EXISTS reels (
        id                VARCHAR(36) PRIMARY KEY,
        user_id           VARCHAR(64) NULL,
        title             VARCHAR(200) NULL,
        script            TEXT NULL,
        status            VARCHAR(24) NOT NULL DEFAULT 'pending',
        pre_overlay_url   VARCHAR(500) NULL,
        final_video_url   VARCHAR(500) NULL,
        total_cost        DECIMAL(10,4) NOT NULL DEFAULT 0,
        budget_ceiling    DECIMAL(10,2) NULL,
        over_budget       TINYINT(1) NOT NULL DEFAULT 0,
        error             TEXT NULL,
        created_at        DATETIME NOT NULL,
        updated_at        DATETIME NOT NULL,
        INDEX idx_reels_user (user_id),
        INDEX idx_reels_status (status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS reel_segments (
        id                   VARCHAR(36) PRIMARY KEY,
        reel_id              VARCHAR(36) NOT NULL,
        seg_order            INT NOT NULL,
        raw_photo_url        VARCHAR(500) NULL,
        source_photo_url     VARCHAR(500) NULL,
        prompt_template      VARCHAR(50) NULL,
        prompt_flavor        VARCHAR(500) NULL,
        script_line          TEXT NULL,
        generated_video_url  VARCHAR(500) NULL,
        audio_url            VARCHAR(500) NULL,
        muxed_video_url      VARCHAR(500) NULL,
        drift_score          DECIMAL(6,4) NULL,
        duration_seconds     INT NULL,
        status               VARCHAR(24) NOT NULL DEFAULT 'pending',
        cost                 DECIMAL(10,4) NOT NULL DEFAULT 0,
        retry_count          INT NOT NULL DEFAULT 0,
        error                TEXT NULL,
        created_at           DATETIME NOT NULL,
        updated_at           DATETIME NOT NULL,
        INDEX idx_seg_reel (reel_id, seg_order)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS reel_assets (
        id          VARCHAR(36) PRIMARY KEY,
        asset_type  VARCHAR(10) NOT NULL,
        video_url   VARCHAR(500) NOT NULL,
        is_active   TINYINT(1) NOT NULL DEFAULT 1,
        created_at  DATETIME NOT NULL,
        INDEX idx_asset_type (asset_type, is_active)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # Single-row runtime settings: the spend kill switch + user-set ceiling.
    """
    CREATE TABLE IF NOT EXISTS reel_settings (
        id                INT PRIMARY KEY,
        kill_switch       TINYINT(1) NOT NULL DEFAULT 0,
        kill_reason       VARCHAR(255) NULL,
        spend_ceiling_inr DECIMAL(12,2) NULL,
        updated_by        VARCHAR(64) NULL,
        updated_at        DATETIME NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # Immutable ledger of every REAL OpenRouter charge. Text-overlay edits never
    # write here — that's the proof the compositing layer is free (Addendum 8.4).
    """
    CREATE TABLE IF NOT EXISTS reel_billing_events (
        id          VARCHAR(36) PRIMARY KEY,
        reel_id     VARCHAR(36) NULL,
        segment_id  VARCHAR(36) NULL,
        kind        VARCHAR(16) NOT NULL,
        model       VARCHAR(80) NULL,
        cost_inr    DECIMAL(10,4) NOT NULL DEFAULT 0,
        created_at  DATETIME NOT NULL,
        INDEX idx_billing_reel (reel_id),
        INDEX idx_billing_created (created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # Reusable text styles (brand consistency across reels).
    """
    CREATE TABLE IF NOT EXISTS overlay_styles (
        id               VARCHAR(36) PRIMARY KEY,
        name             VARCHAR(80) NOT NULL,
        font_family      VARCHAR(80) NULL,
        font_size        INT NOT NULL DEFAULT 48,
        color            VARCHAR(24) NOT NULL DEFAULT 'white',
        background_color VARCHAR(24) NULL,
        animation        VARCHAR(24) NULL,
        is_active        TINYINT(1) NOT NULL DEFAULT 1,
        created_at       DATETIME NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # Editable on-screen text, tied to the reel timeline (spans segments), burned
    # in by the compositing step. Soft-deleted (status) so edits are undoable.
    """
    CREATE TABLE IF NOT EXISTS text_overlays (
        id            VARCHAR(36) PRIMARY KEY,
        reel_id       VARCHAR(36) NOT NULL,
        text_content  VARCHAR(400) NOT NULL,
        style_id      VARCHAR(36) NULL,
        start_time_ms INT NOT NULL DEFAULT 0,
        end_time_ms   INT NOT NULL DEFAULT 0,
        position      VARCHAR(32) NOT NULL DEFAULT 'bottom-center',
        z_order       INT NOT NULL DEFAULT 0,
        status        VARCHAR(12) NOT NULL DEFAULT 'active',
        created_at    DATETIME NOT NULL,
        updated_at    DATETIME NOT NULL,
        INDEX idx_overlay_reel (reel_id, status, z_order)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]

# Forward-compat columns added to tables that may already exist from an earlier
# provisioning (CREATE TABLE IF NOT EXISTS won't add columns to a live table).
_COLUMN_GUARDS = [
    ("reels", "pre_overlay_url", "VARCHAR(500) NULL AFTER final_video_url"),
]


def ensure_tables() -> None:
    """Create the reel tables if they don't exist, run forward-compat column
    guards, and seed the settings row. Idempotent + cheap."""
    global _PROVISIONED
    if _PROVISIONED:
        return
    db = SessionLocal()
    try:
        for ddl in _DDL:
            db.execute(text(ddl))
        # Add any columns missing on a pre-existing table (MySQL has no
        # ADD COLUMN IF NOT EXISTS, so check information_schema first).
        for table, column, definition in _COLUMN_GUARDS:
            exists = db.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema = DATABASE() AND table_name = :t "
                    "AND column_name = :c"
                ),
                {"t": table, "c": column},
            ).scalar()
            if not exists:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
        # Seed the single settings row (id=1) with the env default ceiling.
        db.execute(
            text(
                "INSERT INTO reel_settings (id, kill_switch, spend_ceiling_inr, updated_at) "
                "SELECT 1, 0, :ceiling, :now FROM DUAL "
                "WHERE NOT EXISTS (SELECT 1 FROM reel_settings WHERE id = 1)"
            ),
            {"ceiling": config.DEFAULT_SPEND_CEILING_INR, "now": _now()},
        )
        db.commit()
        _PROVISIONED = True
    except Exception as exc:  # pragma: no cover - provisioning is best-effort
        db.rollback()
        logger.warning("reels: table provisioning failed: %s", exc)
    finally:
        db.close()


def _now() -> datetime:
    return datetime.utcnow()


def new_id() -> str:
    return uuid.uuid4().hex


# ── Reels ─────────────────────────────────────────────────────────────────────

def create_reel(
    user_id: Optional[str],
    title: Optional[str],
    script: Optional[str],
    budget_ceiling: Optional[float],
) -> str:
    ensure_tables()
    reel_id = new_id()
    now = _now()
    db = SessionLocal()
    try:
        db.execute(
            text(
                """
                INSERT INTO reels (id, user_id, title, script, status,
                                   total_cost, budget_ceiling, created_at, updated_at)
                VALUES (:id, :user_id, :title, :script, 'pending',
                        0, :budget_ceiling, :created_at, :updated_at)
                """
            ),
            {
                "id": reel_id,
                "user_id": user_id,
                "title": title,
                "script": script,
                "budget_ceiling": budget_ceiling,
                "created_at": now,
                "updated_at": now,
            },
        )
        db.commit()
        return reel_id
    finally:
        db.close()


def update_reel(reel_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    params = dict(fields)
    params["id"] = reel_id
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE reels SET {sets} WHERE id = :id"), params)
        db.commit()
    finally:
        db.close()


def get_reel(reel_id: str) -> Optional[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT * FROM reels WHERE id = :id"), {"id": reel_id}
        ).mappings().first()
        return dict(row) if row else None
    finally:
        db.close()


def list_reels(user_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        if user_id:
            rows = db.execute(
                text(
                    "SELECT * FROM reels WHERE user_id = :user_id "
                    "ORDER BY created_at DESC LIMIT :limit"
                ),
                {"user_id": user_id, "limit": limit},
            ).mappings().all()
        else:
            rows = db.execute(
                text("SELECT * FROM reels ORDER BY created_at DESC LIMIT :limit"),
                {"limit": limit},
            ).mappings().all()
        return [dict(r) for r in rows]
    finally:
        db.close()


def recompute_reel_cost(reel_id: str) -> float:
    """Sum segment costs into the reel total and flag if over the ₹ ceiling."""
    db = SessionLocal()
    try:
        total = db.execute(
            text("SELECT COALESCE(SUM(cost), 0) FROM reel_segments WHERE reel_id = :id"),
            {"id": reel_id},
        ).scalar() or 0
        ceiling = db.execute(
            text("SELECT budget_ceiling FROM reels WHERE id = :id"), {"id": reel_id}
        ).scalar()
        over = 1 if (ceiling is not None and float(total) > float(ceiling)) else 0
        db.execute(
            text(
                "UPDATE reels SET total_cost = :total, over_budget = :over, "
                "updated_at = :now WHERE id = :id"
            ),
            {"total": total, "over": over, "now": _now(), "id": reel_id},
        )
        db.commit()
        return float(total)
    finally:
        db.close()


# ── Segments ──────────────────────────────────────────────────────────────────

def create_segment(reel_id: str, seg_order: int, **fields: Any) -> str:
    ensure_tables()
    seg_id = new_id()
    now = _now()
    cols = {
        "id": seg_id,
        "reel_id": reel_id,
        "seg_order": seg_order,
        "status": fields.pop("status", "pending"),
        "created_at": now,
        "updated_at": now,
    }
    cols.update(fields)
    col_names = ", ".join(cols.keys())
    placeholders = ", ".join(f":{k}" for k in cols)
    db = SessionLocal()
    try:
        db.execute(
            text(f"INSERT INTO reel_segments ({col_names}) VALUES ({placeholders})"),
            cols,
        )
        db.commit()
        return seg_id
    finally:
        db.close()


def update_segment(seg_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    params = dict(fields)
    params["id"] = seg_id
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE reel_segments SET {sets} WHERE id = :id"), params)
        db.commit()
    finally:
        db.close()


def get_segment(seg_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT * FROM reel_segments WHERE id = :id"), {"id": seg_id}
        ).mappings().first()
        return dict(row) if row else None
    finally:
        db.close()


def list_segments(reel_id: str) -> List[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                "SELECT * FROM reel_segments WHERE reel_id = :id ORDER BY seg_order ASC"
            ),
            {"id": reel_id},
        ).mappings().all()
        return [dict(r) for r in rows]
    finally:
        db.close()


# ── Fixed intro/outro assets ──────────────────────────────────────────────────

def upsert_asset(asset_type: str, video_url: str) -> str:
    """Register (and activate) a fixed intro/outro clip, deactivating older ones
    of the same type so there is exactly one active intro and one active outro."""
    ensure_tables()
    now = _now()
    asset_id = new_id()
    db = SessionLocal()
    try:
        db.execute(
            text("UPDATE reel_assets SET is_active = 0 WHERE asset_type = :t"),
            {"t": asset_type},
        )
        db.execute(
            text(
                "INSERT INTO reel_assets (id, asset_type, video_url, is_active, created_at) "
                "VALUES (:id, :t, :url, 1, :now)"
            ),
            {"id": asset_id, "t": asset_type, "url": video_url, "now": now},
        )
        db.commit()
        return asset_id
    finally:
        db.close()


def get_active_asset(asset_type: str) -> Optional[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        row = db.execute(
            text(
                "SELECT * FROM reel_assets WHERE asset_type = :t AND is_active = 1 "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"t": asset_type},
        ).mappings().first()
        return dict(row) if row else None
    finally:
        db.close()


# ── Kill-switch settings (single row, id=1) ───────────────────────────────────

def get_settings() -> Dict[str, Any]:
    ensure_tables()
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT * FROM reel_settings WHERE id = 1")
        ).mappings().first()
        if row:
            return dict(row)
    finally:
        db.close()
    return {"id": 1, "kill_switch": 0, "kill_reason": None,
            "spend_ceiling_inr": config.DEFAULT_SPEND_CEILING_INR}


def update_settings(
    kill_switch: Optional[bool] = None,
    kill_reason: Optional[str] = None,
    spend_ceiling_inr: Optional[float] = None,
    updated_by: Optional[str] = None,
) -> Dict[str, Any]:
    ensure_tables()
    fields: Dict[str, Any] = {"updated_at": _now(), "updated_by": updated_by}
    if kill_switch is not None:
        fields["kill_switch"] = 1 if kill_switch else 0
        # Clearing the switch clears the reason unless a new one is given.
        fields["kill_reason"] = kill_reason if kill_switch else None
    elif kill_reason is not None:
        fields["kill_reason"] = kill_reason
    if spend_ceiling_inr is not None:
        fields["spend_ceiling_inr"] = spend_ceiling_inr
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    params = dict(fields)
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE reel_settings SET {sets} WHERE id = 1"), params)
        db.commit()
    finally:
        db.close()
    return get_settings()


def engage_kill_switch(reason: str) -> None:
    """Auto-trip the switch (e.g. the spend ceiling was reached)."""
    update_settings(kill_switch=True, kill_reason=reason, updated_by="system")


# ── Billing ledger ────────────────────────────────────────────────────────────

def record_billing_event(
    reel_id: Optional[str],
    segment_id: Optional[str],
    kind: str,
    model: Optional[str],
    cost_inr: float,
) -> None:
    """Append one real OpenRouter charge. Overlay/compositing NEVER calls this."""
    ensure_tables()
    db = SessionLocal()
    try:
        db.execute(
            text(
                "INSERT INTO reel_billing_events (id, reel_id, segment_id, kind, model, cost_inr, created_at) "
                "VALUES (:id, :reel_id, :segment_id, :kind, :model, :cost, :now)"
            ),
            {
                "id": new_id(), "reel_id": reel_id, "segment_id": segment_id,
                "kind": kind, "model": model, "cost": cost_inr, "now": _now(),
            },
        )
        db.commit()
    finally:
        db.close()

    # Mirror into the shared AI wallet (services/marketing/wallet.py) so reel
    # spend shows up alongside chat and agent spend in one ledger. Done here
    # rather than at the two pipeline call sites so a future billable step can't
    # forget to. reel_billing_events stays the reel-local source of truth.
    try:
        from services.marketing import wallet as _mkt_wallet
        from services.marketing import config as _mkt_config

        _mkt_wallet.record(
            agent=_mkt_config.SPENDER_REELS,
            kind=kind,
            cost_inr=float(cost_inr or 0),
            model=model,
            external_ref=reel_id,
        )
    except Exception as exc:  # accounting must never fail the generation
        logger.debug("reels: wallet mirror skipped (%s)", exc)


def total_spend_inr() -> float:
    ensure_tables()
    db = SessionLocal()
    try:
        total = db.execute(
            text("SELECT COALESCE(SUM(cost_inr), 0) FROM reel_billing_events")
        ).scalar()
        return float(total or 0)
    finally:
        db.close()


def billing_event_count(reel_id: Optional[str] = None) -> int:
    ensure_tables()
    db = SessionLocal()
    try:
        if reel_id:
            n = db.execute(
                text("SELECT COUNT(*) FROM reel_billing_events WHERE reel_id = :id"),
                {"id": reel_id},
            ).scalar()
        else:
            n = db.execute(text("SELECT COUNT(*) FROM reel_billing_events")).scalar()
        return int(n or 0)
    finally:
        db.close()


# ── Overlay styles ────────────────────────────────────────────────────────────

def create_style(**fields: Any) -> str:
    ensure_tables()
    style_id = new_id()
    cols = {"id": style_id, "created_at": _now()}
    cols.update(fields)
    names = ", ".join(cols.keys())
    placeholders = ", ".join(f":{k}" for k in cols)
    db = SessionLocal()
    try:
        db.execute(
            text(f"INSERT INTO overlay_styles ({names}) VALUES ({placeholders})"), cols
        )
        db.commit()
        return style_id
    finally:
        db.close()


def list_styles() -> List[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT * FROM overlay_styles WHERE is_active = 1 ORDER BY created_at ASC")
        ).mappings().all()
        return [dict(r) for r in rows]
    finally:
        db.close()


def get_style(style_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT * FROM overlay_styles WHERE id = :id"), {"id": style_id}
        ).mappings().first()
        return dict(row) if row else None
    finally:
        db.close()


# ── Text overlays ─────────────────────────────────────────────────────────────

def create_overlay(reel_id: str, **fields: Any) -> str:
    ensure_tables()
    oid = new_id()
    now = _now()
    cols = {"id": oid, "reel_id": reel_id, "status": "active",
            "created_at": now, "updated_at": now}
    cols.update(fields)
    names = ", ".join(cols.keys())
    placeholders = ", ".join(f":{k}" for k in cols)
    db = SessionLocal()
    try:
        db.execute(
            text(f"INSERT INTO text_overlays ({names}) VALUES ({placeholders})"), cols
        )
        db.commit()
        return oid
    finally:
        db.close()


def update_overlay(overlay_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    params = dict(fields)
    params["id"] = overlay_id
    db = SessionLocal()
    try:
        db.execute(text(f"UPDATE text_overlays SET {sets} WHERE id = :id"), params)
        db.commit()
    finally:
        db.close()


def get_overlay(overlay_id: str) -> Optional[Dict[str, Any]]:
    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT * FROM text_overlays WHERE id = :id"), {"id": overlay_id}
        ).mappings().first()
        return dict(row) if row else None
    finally:
        db.close()


def list_overlays(reel_id: str, only_active: bool = True) -> List[Dict[str, Any]]:
    ensure_tables()
    db = SessionLocal()
    try:
        sql = "SELECT * FROM text_overlays WHERE reel_id = :id"
        if only_active:
            sql += " AND status = 'active'"
        sql += " ORDER BY z_order ASC, created_at ASC"
        rows = db.execute(text(sql), {"id": reel_id}).mappings().all()
        return [dict(r) for r in rows]
    finally:
        db.close()
