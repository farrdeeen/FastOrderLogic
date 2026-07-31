"""
services/brain_settings.py
──────────────────────────
The Brain-Map's SETTINGS store — the retrieval + customer-tag knobs that decide
how much of the brain reaches Aria on each message.

Why this exists
  • These numbers used to live in two places: the real ones as literals inside
    `customer_rag.py`, and a hand-copied display-only dict inside
    `routes/knowledge.py` that the Brain-Map rendered. The two could (and did)
    drift — the map advertised "product_k: 4" while retrieval actually asked for
    3. Now there is ONE source of truth that both the live bot and the map read.
  • It also makes them editable from the Brain-Map, so tuning how many memories
    Aria sees no longer needs a deploy or an env change + restart.

Persistence & safety — same contract as services/core_rules.py:
  • Stored in MySQL (`brain_config` key `brain_settings`), so a deploy never wipes
    admin edits AND every gunicorn worker sees a change on the next customer
    message rather than after a restart.
  • Every value is clamped to a sane range on both write and read, and any
    IO/parse error degrades to the defaults — retrieval must never break because
    an admin typed something odd or the row went missing.
  • Defaults come from the environment first (the vars that already tuned these),
    so an untouched install behaves exactly as it did before this module existed.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Optional

from services import brain_db

logger = logging.getLogger(__name__)

# Where the knobs live (a JSON blob in the brain_config table).
CONFIG_KEY = "brain_settings"
STORAGE = f"mysql:brain_config/{CONFIG_KEY}"


def _env_float(name: str, fallback: float) -> float:
    try:
        return float(os.getenv(name, str(fallback)))
    except (TypeError, ValueError):
        return fallback


def _env_int(name: str, fallback: int) -> int:
    try:
        return int(os.getenv(name, str(fallback)))
    except (TypeError, ValueError):
        return fallback


# ── Field specification ───────────────────────────────────────────────────────
# (key, kind, default, min, max, group, label, help). The defaults are the values
# the code used before this store existed — an empty settings file is a no-op.
_FIELDS: list[dict] = [
    {
        "key": "knowledge_k", "kind": "int", "default": 4, "min": 1, "max": 12,
        "group": "Retrieval", "label": "Knowledge chunks injected",
        "help": "How many Product + FAQ memories (combined, closest first) are pasted into Aria's "
                "prompt for one message. Higher = more context but a longer, costlier prompt.",
    },
    {
        "key": "product_k", "kind": "int", "default": 3, "min": 1, "max": 12,
        "group": "Retrieval", "label": "Product candidates searched",
        "help": "How many Product memories the vector search pulls before the combined list is "
                "trimmed to the number above.",
    },
    {
        "key": "faq_k", "kind": "int", "default": 3, "min": 1, "max": 12,
        "group": "Retrieval", "label": "FAQ candidates searched",
        "help": "How many FAQ & Policy chunks the vector search pulls before the combined list is "
                "trimmed to the number above.",
    },
    {
        "key": "admin_k", "kind": "int", "default": 3, "min": 1, "max": 12,
        "group": "Retrieval", "label": "Team Answers searched",
        "help": "How many curated Q→A pairs are considered. Only those closer than the match "
                "threshold below are actually used.",
    },
    {
        "key": "admin_distance_threshold", "kind": "float", "default": 0.6, "min": 0.05, "max": 1.5,
        "group": "Retrieval", "label": "Team Answer match threshold",
        "help": "Cosine distance cut-off for a curated answer (lower = stricter). A Team Answer "
                "further than this is ignored, so Aria never reuses a loosely-related answer.",
    },
    {
        "key": "knowledge_distance_threshold", "kind": "float", "default": 0.60, "min": 0.05, "max": 1.5,
        "group": "Retrieval", "label": "Product / FAQ match threshold",
        "help": "Cosine distance cut-off for a Product or FAQ memory (lower = stricter). Without "
                "one, the closest few were injected however weak the match — a customer typing "
                "their pincode got 4,000 characters about cash-counting machines pasted in as "
                "\"RELEVANT KNOWLEDGE\". Raise it if Aria starts missing real answers.",
    },
    {
        "key": "high_value_ltv", "kind": "float", "default": _env_float("RAG_HIGH_VALUE_LTV", 15000.0),
        "min": 0.0, "max": 10_000_000.0,
        "group": "Customer tags", "label": "High-Value Customer (₹ lifetime)",
        "help": "Lifetime spend at or above this tags the customer High-Value in Aria's context.",
    },
    {
        "key": "wholesale_qty", "kind": "int", "default": _env_int("RAG_WHOLESALE_QTY", 5),
        "min": 1, "max": 10_000,
        "group": "Customer tags", "label": "Wholesale Buyer (units in one line)",
        "help": "Any single order line at or above this quantity tags the customer Wholesale.",
    },
    {
        "key": "wholesale_agent_qty", "kind": "int", "default": _env_int("WHOLESALE_AGENT_QTY", 10),
        "min": 2, "max": 10_000,
        "group": "Wholesale Agent", "label": "Wholesale negotiation starts at (pieces)",
        "help": "Ask for this many pieces or more of a product that has a wholesale price slab and "
                "the Wholesale Agent takes over: the customer is tagged a Wholesaler, Aria "
                "negotiates down the price ladder, and the order also collects a GST number. "
                "Below this, the normal retail flow answers.",
    },
    {
        "key": "unpaid_reorder_block_days", "kind": "int",
        "default": _env_int("UNPAID_REORDER_BLOCK_DAYS", 7),
        "min": 0, "max": 365,
        "group": "Orders", "label": "Same item re-order block (days, unpaid)",
        "help": "How long an UNPAID order for a product stops a second order for that same "
                "product being created. Inside this window the customer is pushed to complete "
                "the payment on the order they already have instead. A PAID order always "
                "blocks for 24 hours only — buying the same thing again later is a normal "
                "repeat sale. Set to 0 to drop back to that same 24-hour rule for unpaid "
                "orders too.",
    },
    {
        "key": "long_gap_days", "kind": "int", "default": _env_int("RAG_LONG_GAP_DAYS", 120),
        "min": 1, "max": 3650,
        "group": "Customer tags", "label": "Returning After Long Gap (days idle)",
        "help": "Days since the last order at or above this tags the customer as returning after a gap.",
    },
]

_FIELD_BY_KEY = {f["key"]: f for f in _FIELDS}

# ── Cache ─────────────────────────────────────────────────────────────────────
# REENTRANT: update_settings holds this across a read-modify-write and _read_raw
# takes it again to publish the refreshed cache. See services/core_rules.py.
_lock = threading.RLock()
_cache: dict = {}
_cache_version: int = -1


def defaults() -> dict:
    return {f["key"]: f["default"] for f in _FIELDS}


def _coerce(field: dict, value) -> Optional[float | int]:
    """One raw value → a clamped number of the right kind, or None if unusable."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):   # NaN / inf
        return None
    num = max(float(field["min"]), min(float(field["max"]), num))
    return int(round(num)) if field["kind"] == "int" else round(num, 4)


def _read_raw() -> dict:
    """The stored overrides only ({} when nothing has been tuned), re-read whenever
    the brain version moves so an edit on ANY worker is live on the next message."""
    global _cache, _cache_version
    version = brain_db.current_version()
    if version == _cache_version:
        return _cache
    data = brain_db.get_json(CONFIG_KEY, default={})
    if not isinstance(data, dict):
        data = {}
    with _lock:
        _cache, _cache_version = data, version
    return data


def _write_raw(data: dict) -> None:
    global _cache, _cache_version
    brain_db.set_json(CONFIG_KEY, data)
    _cache = data
    _cache_version = brain_db.current_version()


# ── Public API ────────────────────────────────────────────────────────────────

def get_settings() -> dict:
    """Every knob's EFFECTIVE value (default, overridden by the stored file and
    clamped). Always returns a complete dict — callers can index it blindly."""
    raw = _read_raw()
    out = defaults()
    for key, value in (raw or {}).items():
        field = _FIELD_BY_KEY.get(key)
        if not field:
            continue
        coerced = _coerce(field, value)
        if coerced is not None:
            out[key] = coerced
    return out


def get(key: str, fallback=None):
    """One knob, never raising — used on the hot retrieval path."""
    try:
        return get_settings().get(key, fallback)
    except Exception:
        return _FIELD_BY_KEY.get(key, {}).get("default", fallback)


def update_settings(patch: dict) -> dict:
    """Apply a partial edit. A key set to None (or to its default) drops the
    override. Unknown keys are ignored. Returns the new effective settings."""
    with _lock:
        raw = dict(_read_raw())
        for key, value in (patch or {}).items():
            field = _FIELD_BY_KEY.get(key)
            if not field:
                continue
            if value is None:
                raw.pop(key, None)
                continue
            coerced = _coerce(field, value)
            if coerced is None:
                continue
            if coerced == field["default"]:
                raw.pop(key, None)      # back at the default — store nothing
            else:
                raw[key] = coerced
        _write_raw(raw)
    return get_settings()


def reset_settings() -> dict:
    with _lock:
        _write_raw({})
    return get_settings()


def describe() -> dict:
    """Settings + their metadata, for the Brain-Map editor: each field's effective
    value, default, range and plain-English help, plus whether it was changed."""
    effective = get_settings()
    raw = _read_raw()
    fields = [{
        **{k: f[k] for k in ("key", "kind", "default", "min", "max", "group", "label", "help")},
        "value": effective[f["key"]],
        "overridden": f["key"] in raw,
    } for f in _FIELDS]
    return {
        "settings": effective,
        "fields": fields,
        "overridden": sum(1 for f in fields if f["overridden"]),
        "path": STORAGE,
    }
