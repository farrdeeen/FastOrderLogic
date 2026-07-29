"""
services/brain_db.py
────────────────────
The foundation of Aria's brain: TWO MySQL tables and one version stamp.

Why this exists
  • The brain used to live in four places at once — an embedded ChromaDB whose
    vector index sat in each gunicorn worker's OWN memory, plus three JSON/text
    files on disk. With `--workers 2` an admin edit reached only the worker that
    served the save request; the other kept answering from the old brain until a
    restart. The Brain Map showed the edit as saved (its list/count read SQLite
    directly) while the bot ignored it (its search read the stale in-process
    index). Nothing about that was visible from the outside.
  • Now every byte the AI reads lives in MySQL — the same database the rest of the
    app already talks to — and every mutation bumps a single monotonic version.
    Any worker, any process, any thread sees an edit on the next message.

The two tables (self-provisioning — no migration step, see ensure_schema)
  • brain_entries — everything that used to be a Chroma collection: products, FAQ
    chunks, team answers, knowledge gaps. One row per memory, embedding inline.
  • brain_config  — everything that used to be a file: core-rule overrides,
    brain settings, the training document, and the version stamp itself.

The version stamp
  • bump() after every write; current() before every read that caches anything.
  • current() is probed at most once per _PROBE_TTL seconds (default 1s) so a
    chatty request path costs one cheap primary-key lookup, not dozens. An edit is
    therefore live within a second everywhere — "instant" in human terms, with a
    bounded, predictable load on MySQL.
  • bump() updates this process's probe immediately, so the worker that served the
    edit never even has that one-second window.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Optional

from sqlalchemy import text

from database import SessionLocal

logger = logging.getLogger(__name__)

VERSION_KEY = "version"
# The store policy / training document — one row, edited from the Knowledge page.
TRAINING_DOC_KEY = "training_doc"

# How long a read of the version stamp is reused before re-probing MySQL.
_PROBE_TTL = 1.0

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS brain_entries (
        id          VARCHAR(64)       NOT NULL,
        collection  VARCHAR(32)       NOT NULL,
        document    MEDIUMTEXT        NOT NULL,
        meta        LONGTEXT          NULL,
        embedding   MEDIUMBLOB        NULL,
        dim         SMALLINT UNSIGNED NOT NULL DEFAULT 0,
        updated_at  TIMESTAMP         NOT NULL DEFAULT CURRENT_TIMESTAMP
                                      ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (collection, id),
        KEY ix_brain_entries_collection (collection)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS brain_config (
        k          VARCHAR(64) NOT NULL,
        v          LONGTEXT    NULL,
        updated_at TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
                               ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (k)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
)

_schema_lock = threading.Lock()
_schema_ready = False

_probe_lock = threading.Lock()
_probe_value: int = -1
_probe_at: float = 0.0


# ── Schema ────────────────────────────────────────────────────────────────────

def ensure_schema() -> bool:
    """Create the two tables if they don't exist (idempotent, once per process).

    Called lazily from every entry point rather than only at startup, so a
    background thread that runs before/without the startup hook still works.
    Returns False (and logs) if the database is unreachable — the caller degrades
    instead of crashing the bot."""
    global _schema_ready
    if _schema_ready:
        return True
    with _schema_lock:
        if _schema_ready:
            return True
        try:
            db = SessionLocal()
            try:
                for ddl in _DDL:
                    db.execute(text(ddl))
                db.commit()
            finally:
                db.close()
            _schema_ready = True
            logger.info("brain_db: schema ready (brain_entries, brain_config)")
            return True
        except Exception as exc:
            logger.error("brain_db: schema provisioning failed: %s", exc)
            return False


def is_available() -> bool:
    """True when the brain's MySQL tables are usable."""
    return ensure_schema()


# ── Version stamp ─────────────────────────────────────────────────────────────

def current_version() -> int:
    """The brain's current version, re-probed at most once per _PROBE_TTL seconds.

    Never raises: on a database hiccup it returns the last value it saw (or 0), so
    retrieval keeps working with whatever it already has cached."""
    global _probe_value, _probe_at
    now = time.monotonic()
    if _probe_value >= 0 and (now - _probe_at) < _PROBE_TTL:
        return _probe_value
    if not ensure_schema():
        return max(_probe_value, 0)
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT v FROM brain_config WHERE k = :k"), {"k": VERSION_KEY}
            ).first()
        finally:
            db.close()
        value = int(row[0]) if row and str(row[0] or "").strip().isdigit() else 0
    except Exception as exc:
        logger.debug("brain_db: version probe failed (%s) — reusing last", exc)
        return max(_probe_value, 0)
    with _probe_lock:
        _probe_value, _probe_at = value, now
    return value


def bump_version() -> int:
    """Record that the brain changed. Every write path calls this exactly once.

    The new value is pushed straight into this process's probe cache, so the
    worker that served the edit is current immediately and every other worker
    within _PROBE_TTL."""
    global _probe_value, _probe_at
    if not ensure_schema():
        return max(_probe_value, 0)
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "INSERT INTO brain_config (k, v) VALUES (:k, '1') "
                    "ON DUPLICATE KEY UPDATE v = CAST(v AS UNSIGNED) + 1"
                ),
                {"k": VERSION_KEY},
            )
            db.commit()
            row = db.execute(
                text("SELECT v FROM brain_config WHERE k = :k"), {"k": VERSION_KEY}
            ).first()
        finally:
            db.close()
        value = int(row[0]) if row and str(row[0] or "").strip().isdigit() else 0
    except Exception as exc:
        logger.warning("brain_db: version bump failed: %s", exc)
        return max(_probe_value, 0)
    with _probe_lock:
        _probe_value, _probe_at = value, time.monotonic()
    return value


# ── Config store (replaces core_rules.json / brain_settings.json / the doc file) ─

def get_config(key: str, default: str = "") -> str:
    """One raw config value. Never raises — returns `default` on any failure."""
    if not ensure_schema():
        return default
    try:
        db = SessionLocal()
        try:
            row = db.execute(
                text("SELECT v FROM brain_config WHERE k = :k"), {"k": key}
            ).first()
        finally:
            db.close()
        return default if row is None or row[0] is None else str(row[0])
    except Exception as exc:
        logger.warning("brain_db: get_config(%s) failed: %s", key, exc)
        return default


def set_config(key: str, value: str, bump: bool = True) -> bool:
    """Write one config value and (by default) bump the brain version."""
    if not ensure_schema():
        return False
    try:
        db = SessionLocal()
        try:
            db.execute(
                text(
                    "INSERT INTO brain_config (k, v) VALUES (:k, :v) "
                    "ON DUPLICATE KEY UPDATE v = VALUES(v)"
                ),
                {"k": key, "v": value},
            )
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("brain_db: set_config(%s) failed: %s", key, exc)
        return False
    if bump:
        bump_version()
    return True


def get_json(key: str, default=None):
    """A config value parsed as JSON, falling back to `default` on absence or on
    anything unparseable — a hand-mangled row must never break the live bot."""
    raw = get_config(key, "").strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception as exc:
        logger.warning("brain_db: %s is not valid JSON (%s) — using default", key, exc)
        return default


def set_json(key: str, value, bump: bool = True) -> bool:
    return set_config(key, json.dumps(value, ensure_ascii=False), bump=bump)
