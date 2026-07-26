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
  • Stored as a small JSON file OUTSIDE the repo (default:
    <RAG_CHROMA_DIR>/brain_settings.json), so a `git clean`/`reset` on deploy
    never wipes admin edits.
  • Every value is clamped to a sane range on both write and read, and any
    IO/parse error degrades to the defaults — retrieval must never break because
    an admin typed something odd or the file went missing.
  • Defaults come from the environment first (the vars that already tuned these),
    so an untouched install behaves exactly as it did before this module existed.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Lives next to the Chroma data and core_rules.json (survives deploys).
_SETTINGS_PATH = Path(
    os.getenv("RAG_BRAIN_SETTINGS_PATH")
    or str(Path(os.getenv("RAG_CHROMA_DIR", "data/chroma")) / "brain_settings.json")
)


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
        "key": "long_gap_days", "kind": "int", "default": _env_int("RAG_LONG_GAP_DAYS", 120),
        "min": 1, "max": 3650,
        "group": "Customer tags", "label": "Returning After Long Gap (days idle)",
        "help": "Days since the last order at or above this tags the customer as returning after a gap.",
    },
]

_FIELD_BY_KEY = {f["key"]: f for f in _FIELDS}

# ── Cache ─────────────────────────────────────────────────────────────────────
_lock = threading.Lock()
_cache: Optional[dict] = None
_cache_mtime: float = -1.0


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
    """The stored overrides only ({} when the file is missing), mtime-cached."""
    global _cache, _cache_mtime
    try:
        if not _SETTINGS_PATH.exists():
            _cache, _cache_mtime = {}, -1.0
            return {}
        mtime = _SETTINGS_PATH.stat().st_mtime
        if mtime == _cache_mtime and _cache is not None:
            return _cache
        data = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8") or "{}")
        _cache = data if isinstance(data, dict) else {}
        _cache_mtime = mtime
        return _cache
    except Exception as exc:
        logger.warning("brain_settings: read failed (%s) — using defaults", exc)
        return _cache or {}


def _write_raw(data: dict) -> None:
    global _cache, _cache_mtime
    _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _cache = data
    try:
        _cache_mtime = _SETTINGS_PATH.stat().st_mtime
    except Exception:
        _cache_mtime = time.time()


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
        "path": str(_SETTINGS_PATH),
    }
