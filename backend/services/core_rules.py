"""
services/core_rules.py
──────────────────────
Turns the sales agent's hardcoded core system prompt (Layer 1 — Aria's persona
and selling rules, defined verbatim as `_BASE_SYSTEM_PROMPT` in ai_service.py)
into a set of NAMED, EDITABLE blocks that power the Brain-Map admin interface.

Why this exists
  • The Brain-Map page needs to show every core rule as its own node ("where did
    the AI get X?") and let a super-admin edit or switch one off — live, without a
    code deploy or restart.
  • The default text is NOT duplicated here: the blocks are derived by splitting
    the real `_BASE_SYSTEM_PROMPT` on its section headings (lazy import to avoid a
    circular import). So the defaults can never drift out of sync with the code.

Persistence
  • Admin edits/toggles are stored as a small JSON override file OUTSIDE the repo
    (default: <RAG_CHROMA_DIR>/core_rules.json) so a `git clean`/`reset` on deploy
    never wipes them — same rule as the Chroma data and labeled docs.

Safety
  • assemble_core_prompt() returns the DEFAULT prompt verbatim whenever there are
    no overrides at all — so until an admin actually changes something, the live
    agent behaves byte-for-byte as before.
  • Any parsing/IO error degrades to a single "Full System Prompt" block and the
    verbatim default prompt — the live agent must never break because of this.
"""

from __future__ import annotations

import json
import uuid
import logging
import os
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Override store lives next to the Chroma data (survives deploys).
_OVERRIDES_PATH = Path(
    os.getenv("RAG_CORE_RULES_PATH")
    or str(Path(os.getenv("RAG_CHROMA_DIR", "data/chroma")) / "core_rules.json")
)

# ── Block specification ───────────────────────────────────────────────────────
# (id, human title, group, unique heading marker that STARTS the block).
# `marker=None` means "from the start of the prompt". The em-dash / colon suffix
# on each marker keeps it unique against in-text mentions ("see ORDER COLLECTION").
# Order matters — it is the order the blocks are re-joined into the prompt.
_BLOCK_SPECS: list[dict] = [
    {"id": "identity",          "title": "Identity & Persona",        "group": "Who Aria is",   "marker": None},
    {"id": "strict_rules",      "title": "Strict Rules",              "group": "Guardrails",    "marker": "STRICT RULES:"},
    {"id": "sell_like_a_pro",   "title": "Sell Like a Pro",           "group": "Selling",       "marker": "SELL LIKE A PRO:"},
    {"id": "existing_customer", "title": "Existing / Pending Order",  "group": "Selling",       "marker": "EXISTING CUSTOMER / PENDING ORDER RULES (CRITICAL):"},
    {"id": "order_facts",       "title": "Order Facts (ground truth)","group": "Orders",        "marker": "ORDER FACTS (when present"},
    {"id": "what_you_can_do",   "title": "What You Can Do",           "group": "Scope",         "marker": "WHAT YOU CAN DO:"},
    {"id": "sales_dispatch",    "title": "Sales / Dispatch Handoff",  "group": "Scope",         "marker": "SALES/DISPATCH CONTACT"},
    {"id": "faq_after_sales",   "title": "FAQ / After-Sales",         "group": "Scope",         "marker": "FAQ / AFTER-SALES"},
    {"id": "sku_privacy",       "title": "Never Show the SKU",        "group": "Guardrails",    "marker": "NEVER show the SKU"},
    {"id": "order_collection",  "title": "Order Collection",          "group": "Orders",        "marker": "ORDER COLLECTION —"},
    {"id": "multiple_items",    "title": "Multiple Items per Order",  "group": "Orders",        "marker": "MULTIPLE ITEMS IN ONE ORDER"},
    {"id": "confirm_once",      "title": "Confirm Once, Then Place",  "group": "Orders",        "marker": "CONFIRM ONCE, THEN PLACE"},
    {"id": "payment_policy",    "title": "Payment Policy",            "group": "Payment",       "marker": "PAYMENT POLICY —"},
    {"id": "cod_handling",      "title": "COD Objection Handling",    "group": "Payment",       "marker": "COD OBJECTION HANDLING"},
]

_SPEC_BY_ID = {s["id"]: s for s in _BLOCK_SPECS}

# Admin-authored rules live under a reserved key in the same override store, as an
# ordered list of {id, title, text, enabled}. They are appended AFTER the built-in
# blocks, so a custom rule is the last instruction Aria reads.
_CUSTOM_KEY = "__custom__"
_CUSTOM_PREFIX = "custom:"

# ── Caches ────────────────────────────────────────────────────────────────────
_lock = threading.Lock()
_default_blocks_cache: Optional[list[dict]] = None   # [{id,title,group,text}]
_overrides_cache: dict = {}
_overrides_mtime: float = -1.0


def _load_default_prompt() -> str:
    """Lazy import of the verbatim default prompt (avoids a circular import)."""
    from services.ai_service import _BASE_SYSTEM_PROMPT
    return _BASE_SYSTEM_PROMPT


def _split_default_blocks() -> list[dict]:
    """Split the default prompt into ordered blocks on their section headings.

    Sequential cursor search: each marker is found at/after the previous block's
    end, so an earlier in-text mention of a later heading can't be mismatched.
    On any failure, returns a single 'full' block so the graph still renders."""
    global _default_blocks_cache
    if _default_blocks_cache is not None:
        return _default_blocks_cache

    prompt = _load_default_prompt()
    try:
        # Locate each marker's start index (in spec order).
        starts: list[tuple[dict, int]] = []
        cursor = 0
        for spec in _BLOCK_SPECS:
            marker = spec["marker"]
            if marker is None:
                starts.append((spec, 0))
                continue
            idx = prompt.find(marker, cursor)
            if idx == -1:
                # Heading not found (prompt changed) — skip this block cleanly.
                logger.warning("core_rules: marker not found, skipping block %s", spec["id"])
                continue
            starts.append((spec, idx))
            cursor = idx + len(marker)

        blocks: list[dict] = []
        for i, (spec, start) in enumerate(starts):
            end = starts[i + 1][1] if i + 1 < len(starts) else len(prompt)
            text = prompt[start:end].strip()
            if text:
                blocks.append({"id": spec["id"], "title": spec["title"],
                               "group": spec["group"], "text": text})
        if not blocks:
            raise ValueError("no blocks parsed")
        _default_blocks_cache = blocks
        return blocks
    except Exception as exc:
        logger.warning("core_rules: prompt split failed (%s) — using single block", exc)
        _default_blocks_cache = [{"id": "full", "title": "Full System Prompt",
                                  "group": "Core", "text": prompt.strip()}]
        return _default_blocks_cache


# ── Override IO ───────────────────────────────────────────────────────────────

def _read_overrides() -> dict:
    """Overrides JSON, mtime-cached. Shape: {block_id: {text?, enabled?}}."""
    global _overrides_cache, _overrides_mtime
    try:
        if not _OVERRIDES_PATH.exists():
            _overrides_cache, _overrides_mtime = {}, -1.0
            return {}
        mtime = _OVERRIDES_PATH.stat().st_mtime
        if mtime == _overrides_mtime and _overrides_cache is not None:
            return _overrides_cache
        data = json.loads(_OVERRIDES_PATH.read_text(encoding="utf-8") or "{}")
        _overrides_cache = data if isinstance(data, dict) else {}
        _overrides_mtime = mtime
        return _overrides_cache
    except Exception as exc:
        logger.warning("core_rules: override read failed: %s", exc)
        return _overrides_cache or {}


def _write_overrides(data: dict) -> None:
    global _overrides_cache, _overrides_mtime
    _OVERRIDES_PATH.parent.mkdir(parents=True, exist_ok=True)
    _OVERRIDES_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _overrides_cache = data
    try:
        _overrides_mtime = _OVERRIDES_PATH.stat().st_mtime
    except Exception:
        _overrides_mtime = time.time()


# ── Public API ────────────────────────────────────────────────────────────────

def get_blocks() -> list[dict]:
    """Every core-rule block with its effective + default text and override state.

    Each item: {id, title, group, text (effective), default_text, enabled,
    overridden}. `text` is what actually goes into the live prompt."""
    overrides = _read_overrides()
    out: list[dict] = []
    for b in _split_default_blocks():
        ov = overrides.get(b["id"]) or {}
        edited = isinstance(ov.get("text"), str) and ov["text"].strip() != ""
        enabled = bool(ov.get("enabled", True))
        text = ov["text"] if edited else b["text"]
        out.append({
            "id": b["id"],
            "title": b["title"],
            "group": b["group"],
            "text": text,
            "default_text": b["text"],
            "enabled": enabled,
            "overridden": bool(edited or ov.get("enabled") is False),
            "custom": False,
        })
    # Admin-authored rules, appended last (no default text to revert to — they are
    # deleted rather than reset).
    for c in (overrides.get(_CUSTOM_KEY) or []):
        if not isinstance(c, dict) or not c.get("id"):
            continue
        out.append({
            "id": c["id"],
            "title": (c.get("title") or "Custom rule"),
            "group": "Custom",
            "text": c.get("text") or "",
            "default_text": "",
            "enabled": bool(c.get("enabled", True)),
            "overridden": True,
            "custom": True,
        })
    return out


def set_block(block_id: str, text: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[dict]:
    """Create/update the override for a block. `text=""` clears the text override
    (reverts to default text) while keeping any enabled flag. Returns the updated
    block dict, or None if the id is unknown."""
    if block_id.startswith(_CUSTOM_PREFIX):
        return _set_custom_block(block_id, text=text, enabled=enabled)
    if block_id not in _SPEC_BY_ID and block_id != "full":
        return None
    with _lock:
        overrides = dict(_read_overrides())
        entry = dict(overrides.get(block_id) or {})
        if text is not None:
            if text.strip() == "":
                entry.pop("text", None)
            else:
                entry["text"] = text
        if enabled is not None:
            if enabled:
                entry.pop("enabled", None)   # default is enabled — store only the off state
            else:
                entry["enabled"] = False
        if entry:
            overrides[block_id] = entry
        else:
            overrides.pop(block_id, None)
        _write_overrides(overrides)
    return next((b for b in get_blocks() if b["id"] == block_id), None)


def _set_custom_block(block_id: str, text: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[dict]:
    """Update an admin-authored rule in place. Unlike the built-in blocks an empty
    `text` is NOT a 'revert to default' signal (there is no default), so it is
    ignored — clearing a custom rule is done by deleting it."""
    with _lock:
        overrides = dict(_read_overrides())
        customs = [dict(c) for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        hit = next((c for c in customs if c.get("id") == block_id), None)
        if hit is None:
            return None
        if text is not None and text.strip() != "":
            hit["text"] = text
        if enabled is not None:
            hit["enabled"] = bool(enabled)
        overrides[_CUSTOM_KEY] = customs
        _write_overrides(overrides)
    return next((b for b in get_blocks() if b["id"] == block_id), None)


def add_block(title: str, text: str) -> Optional[dict]:
    """Append a brand-new admin-authored rule to the core prompt. Returns the new
    block, or None when the text is empty."""
    text = (text or "").strip()
    if not text:
        return None
    title = (title or "").strip() or "Custom rule"
    block_id = f"{_CUSTOM_PREFIX}{uuid.uuid4().hex[:12]}"
    with _lock:
        overrides = dict(_read_overrides())
        customs = [dict(c) for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        customs.append({"id": block_id, "title": title[:80], "text": text, "enabled": True})
        overrides[_CUSTOM_KEY] = customs
        _write_overrides(overrides)
    return next((b for b in get_blocks() if b["id"] == block_id), None)


def delete_block(block_id: str) -> bool:
    """Remove an admin-authored rule. Built-in blocks can't be deleted (use
    `set_block(enabled=False)` to switch one off, or `reset_block` to revert it)."""
    if not block_id.startswith(_CUSTOM_PREFIX):
        return False
    with _lock:
        overrides = dict(_read_overrides())
        customs = [c for c in (overrides.get(_CUSTOM_KEY) or []) if isinstance(c, dict)]
        kept = [c for c in customs if c.get("id") != block_id]
        if len(kept) == len(customs):
            return False
        if kept:
            overrides[_CUSTOM_KEY] = kept
        else:
            overrides.pop(_CUSTOM_KEY, None)
        _write_overrides(overrides)
    return True


def reset_block(block_id: str) -> bool:
    """Drop any override for a block — revert to the hardcoded default."""
    with _lock:
        overrides = dict(_read_overrides())
        if block_id not in overrides:
            return False
        overrides.pop(block_id, None)
        _write_overrides(overrides)
    return True


def reset_all() -> None:
    with _lock:
        _write_overrides({})


def assemble_core_prompt() -> str:
    """The effective core prompt = enabled blocks (with overrides applied), joined
    like the original. Returns the DEFAULT prompt verbatim when there are no
    overrides at all — so the live agent is unchanged until an admin edits."""
    overrides = _read_overrides()
    if not overrides:
        return _load_default_prompt()
    parts = [b["text"] for b in get_blocks() if b["enabled"] and (b["text"] or "").strip()]
    return "\n\n".join(parts) if parts else _load_default_prompt()


def stats() -> dict:
    blocks = get_blocks()
    return {
        "count": len(blocks),
        "overridden": sum(1 for b in blocks if b["overridden"]),
        "disabled": sum(1 for b in blocks if not b["enabled"]),
        "custom": sum(1 for b in blocks if b.get("custom")),
    }
