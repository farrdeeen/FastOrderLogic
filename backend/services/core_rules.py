"""
services/core_rules.py
──────────────────────
THE register of every instruction that reaches a language model, as NAMED,
EDITABLE blocks powering the Brain-Map admin interface.

What lives here
  • Layer-1 prompt blocks — Aria's persona and selling rules, derived by splitting
    the real `_BASE_SYSTEM_PROMPT` in ai_service.py on its section headings.
  • Situational directives — the per-situation instructions that used to be
    hardcoded string literals inside services/chat_service.py, appended AFTER the
    whole brain and therefore silently outranking it.
  • Machinery prompts — the system prompts of the helper LLM calls (intent
    classifier, message understander, policy checker). These decide WHICH code
    path runs, so a rule edit that never fires was often really one of these.
  • Customer-visible messages composed in code (the AI-handoff fallback, the
    support contact footer).

Why all four kinds are here
  The Brain Map used to show ~14 blocks and call itself the whole brain, while a
  dozen more instructions lived as literals scattered across two service modules.
  An admin editing "Payment Policy" could not see that a separate hardcoded policy
  checker still judged replies against the ORIGINAL wording, or that a handoff
  directive appended after their edit contradicted it. Every one of those strings
  is now a block with the same edit/disable/reset contract.

Defaults vs. overrides
  • The default text is NEVER duplicated: prompt blocks are split out of the live
    `_BASE_SYSTEM_PROMPT`, and machinery blocks are read from the constant they
    belong to (lazy import, to avoid a circular import). Defaults therefore cannot
    drift out of sync with the code, and a deploy can still improve them.
  • Only admin EDITS are stored, in MySQL (`brain_config` key `core_rules`), so
    a deploy never wipes them and every gunicorn worker sees a change on the next
    message — see services/brain_db.py for the version stamp that makes that work.

Safety
  • assemble_core_prompt() returns the DEFAULT prompt verbatim whenever there are
    no overrides at all — until an admin edits, the live agent is byte-identical.
  • Any parse/IO error degrades to a single "Full System Prompt" block and the
    verbatim default — the live agent must never break because of this module.
  • Machinery blocks are `required`: they can be edited but not switched off, so
    an empty classifier prompt can never take the bot down.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Optional

from services import brain_db

logger = logging.getLogger(__name__)

# Where admin edits are stored (a JSON blob in the brain_config table).
CONFIG_KEY = "core_rules"
STORAGE = f"mysql:brain_config/{CONFIG_KEY}"

# Block kinds — where a block fires.
KIND_PROMPT = "prompt"        # joined into Aria's system prompt on every message
KIND_DIRECTIVE = "directive"  # appended for one specific situation
KIND_MACHINERY = "machinery"  # the system prompt of a helper LLM call
KIND_MESSAGE = "message"      # customer-visible text composed in code

# Groups that the Brain Map draws as their own BRANCH rather than as rows under
# Core Rules. A branch is still an ordinary set of blocks — it just fires only in
# its own situation, so showing it beside the always-on rules would mislead.
GROUP_WHOLESALE = "Wholesale Agent"
BRANCH_GROUPS = (GROUP_WHOLESALE,)

# ── Layer-1 prompt blocks ─────────────────────────────────────────────────────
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

# ── Everything that used to be an invisible literal ───────────────────────────
# `default` is either the verbatim text, or a ("module", "attribute") pair read
# lazily from the constant it belongs to (so the code stays the single source).
# `where` tells the admin exactly when the block fires.
_LOOSE_SPECS: list[dict] = [
    # ── Situational directives (services/chat_service.py) ─────────────────────
    {
        "id": "dir_support_handoff", "title": "Handoff — Support menu",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer picks 'Support / Help' from the menu.",
        "default": (
            "The customer selected 'Support / Help' from the menu. You are handing this off to a human "
            "teammate — acknowledge warmly in the customer's language and ask them to briefly describe "
            "their issue here in the meantime (any words/photos are fine). Do NOT try to solve it "
            "yourself, and do NOT mention office hours, phone numbers, or links — the official contact "
            "block is appended automatically."
        ),
    },
    {
        "id": "dir_cancel_handoff", "title": "Handoff — Cancellation",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer asks to cancel or stop an order.",
        "default": (
            "The customer wants to cancel/stop their order or purchase. You are handing this off to a "
            "human teammate who will confirm and process it — acknowledge warmly, in the customer's own "
            "language and style, and reassure them the team will follow up here. Do NOT ask further "
            "questions, do NOT continue selling, do NOT claim the cancellation is already done, and do "
            "NOT mention office hours, phone numbers, or links — the contact block is appended automatically."
        ),
    },
    {
        "id": "dir_service_handoff", "title": "Handoff — Service / complaint",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "A device fault, repair, replacement or after-sales complaint.",
        "default": (
            "The customer has a service issue, complaint, or repair/replacement request that needs a "
            "human agent. You are handing this off to a human teammate — acknowledge warmly, in the "
            "customer's own language and style, and reassure them someone will help. Do NOT try to "
            "diagnose or solve the technical issue yourself, do NOT continue selling, and do NOT mention "
            "office hours, phone numbers, or links — the official contact block is appended automatically."
        ),
    },
    {
        "id": "dir_order_start", "title": "Order — Start collection",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer picks 'Place order' for the product in focus.",
        "default": (
            "The customer selected 'Place order' for the CURRENT PRODUCT from a menu. Begin ORDER "
            "COLLECTION now: check the CUSTOMER CONTEXT for saved details first (returning-customer "
            "shortcut), then ask for exactly ONE missing field in the simplest words."
        ),
    },
    {
        "id": "dir_dispatch_ack", "title": "Order — Confirmed / dispatching",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer says yes when their order is already confirmed and dispatching.",
        "default": (
            "The customer's order is already placed and confirmed. Reassure them warmly, in their own "
            "language and style, that their order is CONFIRMED and DISPATCH IS UNDER PROCESS — tracking "
            "details will follow here. Do NOT ask for payment, do NOT try to place or collect a new "
            "order, do NOT ask further questions, and do NOT suggest new products."
        ),
    },
    {
        "id": "dir_payment_nudge", "title": "Order — Payment still pending",
        "group": "Situational directives", "kind": KIND_DIRECTIVE,
        "where": "The customer says yes when their order is placed but unpaid.",
        "default": (
            "The customer's order is already placed but payment is still pending. Gently remind them, "
            "warmly and in their own language and style, to complete the payment via the secure pay "
            "link so the order can be dispatched. Do NOT ask any further questions or suggest new products."
        ),
    },
    # ── Style, appended to EVERY reply (services/ai_service.py) ───────────────
    {
        "id": "dir_language", "title": "Reply language",
        "group": "Style", "kind": KIND_DIRECTIVE,
        "where": "Every reply, when the customer is not writing in English. "
                 "Use {language} where the detected language name should go.",
        "placeholders": ["{language}"],
        "default": (
            "The customer's language is {language}. Reply in {language} "
            "(keep product names, model numbers and links in English)."
        ),
    },
    {
        "id": "dir_style_mirroring", "title": "Mirror the customer's style",
        "group": "Style", "kind": KIND_DIRECTIVE,
        "where": "Appended to EVERY reply — the last thing the model reads.",
        "default": (
            "ALWAYS mirror the customer's exact style: if they write Hinglish/romanized, "
            "reply in Hinglish (Latin script); never switch to formal English on your own. Understand typos."
        ),
    },
    # ── Wholesale Agent: the negotiating branch for bulk buyers ───────────────
    # These fire ONLY inside a wholesale negotiation, which is why they are a
    # branch and not part of the always-on prompt: a retail buyer must never be
    # told about slabs or bulk concessions. The PRICE itself is never in a block —
    # services/wholesale_agent.py computes the one number Aria may quote and puts
    # it in the context, so the floor cannot be talked out of the model.
    {
        "id": "ws_negotiation", "title": "Wholesale — How to negotiate",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "Every reply inside a wholesale negotiation, alongside the "
                 "computed quote for the current step.",
        "default": (
            "You are negotiating a bulk order. Be warm, confident and businesslike — this is a "
            "trade buyer who compares quotes, not a retail shopper. Keep replies short.\n"
            "- Quote ONLY the price you are given for this step. Never invent a price, never go "
            "lower than the one given, and never ask the customer to name their price.\n"
            "- Concede in this order and one step at a time: first the delivery charge, only then "
            "the per-piece price. Never give both away at once.\n"
            "- Never reveal or hint at a minimum, a maximum, a margin, a price band, a slab table, "
            "or that a system decides the price. The price is simply your price.\n"
            "- Sell the value at every step: genuine stock, manufacturer warranty, GST invoice, "
            "after-sales support, and reliable supply for repeat orders.\n"
            "- Always state the per-piece price AND the total order value, so the buyer can "
            "compare like for like."
        ),
    },
    {
        "id": "ws_order_collection", "title": "Wholesale — Order collection (GST)",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "When a wholesale buyer agrees and the order is being collected.",
        "default": (
            "WHOLESALE ORDER COLLECTION — this buyer is a wholesaler, so collect the GST NUMBER "
            "in ADDITION to the usual fields (full name, mobile, email, complete address with "
            "city, state and 6-digit pincode, product and quantity).\n"
            "- Ask for the GST number in the same simple one-field-at-a-time way: "
            "\"Aapka GST number bata dijiye — invoice usi par banega.\"\n"
            "- A GST number is 15 characters, e.g. 07AAOCM9338C1Z7. If what they send is clearly "
            "not one, ask once more politely.\n"
            "- If the buyer says they do not have GST, accept it and continue — say the invoice "
            "will be made without GST. Never block the order over it.\n"
            "- Include \"gst_number\" in the order JSON when you have it."
        ),
    },
    {
        "id": "ws_escalation", "title": "Wholesale — When to involve the team",
        "group": "Wholesale Agent", "kind": KIND_DIRECTIVE,
        "where": "A wholesale buyer who will not close at the final price, or wants "
                 "terms you cannot give.",
        "default": (
            "If the buyer will not close at your final price, or asks for something you cannot "
            "decide — credit terms, an even larger quantity than the slab covers, a custom "
            "specification, or an ongoing supply contract — hand over warmly to the Sales team "
            "instead of inventing an answer. Do NOT keep dropping the price, and do NOT promise "
            "anything about credit, exclusivity or dispatch dates."
        ),
    },
    # ── Machinery: the helper LLM calls that decide what happens ──────────────
    {
        "id": "sys_classifier", "title": "Intent classifier",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Runs before every reply and picks the code path (order / service / "
                 "product / general). A rule that 'never fires' is often decided here.",
        "default": ("services.ai_service", "_CLASSIFIER_SYSTEM"),
    },
    {
        "id": "sys_understand", "title": "Message understanding",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Extracts intent, the product meant, yes/no, and which order field "
                 "the customer just answered.",
        "default": ("services.ai_service", "_UNDERSTAND_SYSTEM"),
    },
    {
        "id": "sys_policy_check", "title": "Policy compliance check",
        "group": "AI machinery", "kind": KIND_MACHINERY, "required": True,
        "where": "Reviews a composed reply and flags it for human review. Keep this in "
                 "step with the Payment Policy block — it is a SECOND statement of the "
                 "same policy, and it only flags, it never blocks or rewrites a reply.",
        "default": ("services.ai_service", "_POLICY_CHECK_PROMPT"),
    },
    # ── Customer-visible text composed in code ────────────────────────────────
    {
        "id": "msg_ai_handoff", "title": "Message — AI unavailable",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Sent verbatim when the AI provider fails, so the chat is never silent.",
        "default": ("services.ai_service", "_AI_HANDOFF_MESSAGE"),
    },
    {
        "id": "msg_support_footer_en", "title": "Message — Contact block (English)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "Appended in code to every handoff reply. The phone numbers come from "
                 "the server environment and are added on the line below this one.",
        "default": "📞 Please contact our Sales/Dispatch team during office hours, Monday to Saturday (11:00 AM to 8:00 PM):",
    },
    {
        "id": "msg_support_footer_hi", "title": "Message — Contact block (Hinglish)",
        "group": "Fixed messages", "kind": KIND_MESSAGE,
        "where": "The same contact block for non-English chats.",
        "default": "📞 Sales/Dispatch team se office hours me baat karein — Monday se Saturday (11:00 AM to 8:00 PM):",
    },
]

_SPEC_BY_ID = {s["id"]: s for s in _BLOCK_SPECS}
_LOOSE_BY_ID = {s["id"]: s for s in _LOOSE_SPECS}

# Admin-authored rules live under a reserved key in the same override store, as an
# ordered list of {id, title, text, enabled}. They are appended AFTER the built-in
# blocks, so a custom rule is the last instruction Aria reads.
_CUSTOM_KEY = "__custom__"
_CUSTOM_PREFIX = "custom:"

# ── Caches ────────────────────────────────────────────────────────────────────
# REENTRANT on purpose: every writer holds this across a read-modify-write, and
# the read half (_read_overrides) takes it again to publish the refreshed cache.
# A plain Lock deadlocks there — and only on the cache-miss path, i.e. exactly
# when another worker has changed the brain, which is the normal case with more
# than one worker.
_lock = threading.RLock()
_default_blocks_cache: Optional[list[dict]] = None   # [{id,title,group,text}]
_overrides_cache: dict = {}
_overrides_version: int = -1


def _load_default_prompt() -> str:
    """Lazy import of the verbatim default prompt (avoids a circular import)."""
    from services.ai_service import _BASE_SYSTEM_PROMPT
    return _BASE_SYSTEM_PROMPT


def _loose_default(spec: dict) -> str:
    """The default text of a non-split block: either a literal, or the constant it
    belongs to, read lazily from its home module."""
    default = spec.get("default") or ""
    if isinstance(default, tuple):
        module_name, attr = default
        try:
            import importlib
            return str(getattr(importlib.import_module(module_name), attr) or "")
        except Exception as exc:
            logger.warning("core_rules: default for %s unreadable (%s)", spec["id"], exc)
            return ""
    return str(default)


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


# ── Override IO (MySQL, version-cached) ───────────────────────────────────────

def _read_overrides() -> dict:
    """Admin edits only. Shape: {block_id: {text?, enabled?}, __custom__: [...]}.

    Re-read whenever the brain version moves, so an edit made on ANY worker is
    live here on the next customer message."""
    global _overrides_cache, _overrides_version
    version = brain_db.current_version()
    if version == _overrides_version:
        return _overrides_cache
    data = brain_db.get_json(CONFIG_KEY, default={})
    if not isinstance(data, dict):
        data = {}
    with _lock:
        _overrides_cache, _overrides_version = data, version
    return data


def _write_overrides(data: dict) -> None:
    global _overrides_cache, _overrides_version
    brain_db.set_json(CONFIG_KEY, data)
    _overrides_cache = data
    _overrides_version = brain_db.current_version()


# ── Public API ────────────────────────────────────────────────────────────────

def _block_from_spec(spec: dict, default_text: str, overrides: dict, kind: str) -> dict:
    ov = overrides.get(spec["id"]) or {}
    edited = isinstance(ov.get("text"), str) and ov["text"].strip() != ""
    required = bool(spec.get("required"))
    enabled = True if required else bool(ov.get("enabled", True))
    return {
        "id": spec["id"],
        "title": spec["title"],
        "group": spec["group"],
        "kind": kind,
        "where": spec.get("where", ""),
        "placeholders": spec.get("placeholders", []),
        "required": required,
        "text": ov["text"] if edited else default_text,
        "default_text": default_text,
        "enabled": enabled,
        "overridden": bool(edited or (not required and ov.get("enabled") is False)),
        "custom": False,
    }


def get_blocks() -> list[dict]:
    """Every block with its effective + default text and override state.

    Each item: {id, title, group, kind, where, required, text (effective),
    default_text, enabled, overridden, custom}. `text` is what actually reaches
    the model."""
    overrides = _read_overrides()
    out: list[dict] = []

    for b in _split_default_blocks():
        spec = _SPEC_BY_ID.get(b["id"], b)
        out.append(_block_from_spec({**spec, "title": b["title"], "group": b["group"]},
                                    b["text"], overrides, KIND_PROMPT))

    # Admin-authored rules, appended last (no default text to revert to — they are
    # deleted rather than reset).
    for c in (overrides.get(_CUSTOM_KEY) or []):
        if not isinstance(c, dict) or not c.get("id"):
            continue
        out.append({
            "id": c["id"],
            "title": (c.get("title") or "Custom rule"),
            "group": "Custom",
            "kind": KIND_PROMPT,
            "where": "Appended after the built-in rules — the last thing Aria reads.",
            "placeholders": [],
            "required": False,
            "text": c.get("text") or "",
            "default_text": "",
            "enabled": bool(c.get("enabled", True)),
            "overridden": True,
            "custom": True,
        })

    for spec in _LOOSE_SPECS:
        out.append(_block_from_spec(spec, _loose_default(spec), overrides,
                                    spec.get("kind", KIND_DIRECTIVE)))
    return out


def get_block(block_id: str) -> Optional[dict]:
    return next((b for b in get_blocks() if b["id"] == block_id), None)


def text_for(block_id: str, **substitutions) -> str:
    """The EFFECTIVE text of one block — what the call site should actually use.

    Returns "" when the block is switched off, so a disabled directive simply
    isn't appended. Never raises: on any failure it falls back to the block's
    default text, because a chat reply must not depend on this store."""
    try:
        block = get_block(block_id)
        if block is None:
            logger.warning("core_rules.text_for: unknown block %r", block_id)
            return ""
        if not block["enabled"]:
            return ""
        value = block["text"] or ""
    except Exception as exc:
        spec = _LOOSE_BY_ID.get(block_id)
        logger.warning("core_rules.text_for(%s) failed (%s) — using default", block_id, exc)
        value = _loose_default(spec) if spec else ""
    if substitutions:
        try:
            return value.format(**substitutions)
        except Exception:
            return value            # an admin typo in a placeholder must not crash
    return value


def set_block(block_id: str, text: Optional[str] = None, enabled: Optional[bool] = None) -> Optional[dict]:
    """Create/update the override for a block. `text=""` clears the text override
    (reverts to default text) while keeping any enabled flag. Returns the updated
    block dict, or None if the id is unknown."""
    if block_id.startswith(_CUSTOM_PREFIX):
        return _set_custom_block(block_id, text=text, enabled=enabled)
    known = block_id in _SPEC_BY_ID or block_id in _LOOSE_BY_ID or block_id == "full"
    if not known:
        return None
    # Required blocks (the helper-LLM prompts) can be edited but never switched off.
    if enabled is False and bool((_LOOSE_BY_ID.get(block_id) or {}).get("required")):
        enabled = None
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
    return get_block(block_id)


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
    return get_block(block_id)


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
    return get_block(block_id)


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
    """The effective core prompt = enabled Layer-1 blocks (with overrides applied),
    joined like the original. Returns the DEFAULT prompt verbatim when there are no
    overrides at all — so the live agent is unchanged until an admin edits.

    Directives, machinery and message blocks are deliberately NOT joined here:
    each fires at its own call site."""
    overrides = _read_overrides()
    if not overrides:
        return _load_default_prompt()
    parts = [b["text"] for b in get_blocks()
             if b["kind"] == KIND_PROMPT and b["enabled"] and (b["text"] or "").strip()]
    return "\n\n".join(parts) if parts else _load_default_prompt()


def stats() -> dict:
    blocks = get_blocks()
    by_kind: dict[str, int] = {}
    by_group: dict[str, int] = {}
    for b in blocks:
        by_kind[b["kind"]] = by_kind.get(b["kind"], 0) + 1
        by_group[b["group"]] = by_group.get(b["group"], 0) + 1
    main = [b for b in blocks if b["group"] not in BRANCH_GROUPS]
    return {
        # `count` is what the Core Rules hub shows, so it excludes the blocks the
        # map draws as their own branch — otherwise they'd be counted twice.
        "count": len(main),
        "total": len(blocks),
        "overridden": sum(1 for b in main if b["overridden"]),
        "disabled": sum(1 for b in main if not b["enabled"]),
        "custom": sum(1 for b in main if b.get("custom")),
        "by_kind": by_kind,
        "by_group": by_group,
        "storage": STORAGE,
    }
