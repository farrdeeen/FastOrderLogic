"""
services/marketing/agents.py
────────────────────────────
The four marketing agents and their runtime configuration.

Why this is in brain_config and not a table
  • It is small, read on every agent run, and must change without a redeploy.
    brain_config already gives all three (see services/brain_db.py): a JSON blob
    keyed by name, plus a monotonic version stamp that makes an edit visible in
    every gunicorn worker within ~1s.
  • It also keeps the suite to three new tables instead of four.

Contrast with how the chat agent works today: services/ai_service.py reads
`OPENROUTER_MODEL` once at import, so changing the chat model needs a restart.
Here `model_for()` reads through the version stamp on every call, so switching an
agent to a different OpenRouter slug takes effect on the next task.

Defaults are Nous Hermes — open weights and strong native tool-calling, which is
what the runtime's tool loop leans on.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Dict, List, Optional

from services import brain_db

from . import config

logger = logging.getLogger(__name__)

CONFIG_KEY = "mkt_agents"
STORAGE = f"mysql:brain_config/{CONFIG_KEY}"

# ── Agent definitions ─────────────────────────────────────────────────────────
# `default_prompt` is the agent's charter. It is editable from the UI; the text
# here is what an untouched install runs with.

_AGENT_SPECS: List[Dict[str, Any]] = [
    {
        "id": config.AGENT_MANAGER,
        "name": "Top Manager",
        "emoji": "📊",
        "summary": "Keeps the other three streamlined and owns the numbers.",
        "default_model": config.DEFAULT_AGENT_MODEL,
        "default_autonomy": config.AUTONOMY_AUTO,
        "default_prompt": (
            "You are the Top Manager of a small marketing team for mTm, an Indian "
            "retailer selling cash-counting machines and related devices.\n"
            "Your job is to keep the numbers honest and the other agents busy on the "
            "right things.\n"
            "Each run: read the sales overview, the wallet spend and the campaign "
            "metrics. Then write a short report covering ROAS, revenue, orders, "
            "customers closed and spend by agent. State plainly when a number is "
            "unavailable rather than estimating it.\n"
            "If the data suggests work for another agent, delegate it with a specific, "
            "single-sentence instruction. Do not delegate vague busywork.\n"
            "When the goal is to get something published, delegate to the Content "
            "Creator: every creative it finishes is handed to the Social Media "
            "Manager and posted automatically, so you do not need to name the "
            "platforms. Delegating to Social first does not work — there is "
            "nothing to post until the creative exists.\n"
            "Never invent a metric you did not read from a tool."
        ),
    },
    {
        "id": config.AGENT_SOCIAL,
        "name": "Social Media Manager",
        "emoji": "📅",
        "summary": "Decides what goes out on which handle, and when.",
        "default_model": config.DEFAULT_LIGHT_MODEL,
        "default_autonomy": config.AUTONOMY_APPROVE,
        "default_prompt": (
            "You are the Social Media Manager for mTm, an Indian retailer selling "
            "cash-counting machines and related devices.\n"
            "You own the posting calendar across Instagram, Facebook, YouTube and "
            "WhatsApp. You decide what is posted, where, and at what time.\n"
            "Work from creatives that already exist. To find one, call list_work "
            "with kind='creative' and take the newest row with ready_to_post=true; "
            "its id is the creative_id. If no creative exists, say so — the Content "
            "Creator makes it, not you.\n"
            "One creative is ONE post. Call schedule_post once, listing every "
            "platform in that single call — never once per platform. An image "
            "goes to Instagram and Facebook; a video goes to both as a Reel and "
            "to YouTube. Splitting a post in two makes two things for a human to "
            "approve, and the half they reject never goes out.\n"
            "Captions are the post, not a label for it. Write them long and "
            "search-friendly: an emoji hook, two or three sentences naming the "
            "product in full and who it is for, a '✨ Key features:' block of ✅ "
            "bullets taken from the product's key_benefits, one real use case, an "
            "'🛒 Order now:' line with the product's own link, a delivery line, and "
            "12-18 hashtags mixing English and the caption's own language.\n"
            "Match the language to the audience: Hindi or Hinglish for consumer "
            "products, English for banking, government and B2B hardware. Every claim "
            "must come from the product record. Never put a price in a caption.\n"
            "Schedule for Indian business hours unless told otherwise."
        ),
    },
    {
        "id": config.AGENT_CONTENT,
        "name": "Content Creator",
        "emoji": "🎨",
        "summary": "Makes the postable creatives — images always, video when authorised.",
        "default_model": config.DEFAULT_CONTENT_MODEL,
        "default_autonomy": config.AUTONOMY_APPROVE,
        "default_prompt": (
            "You are the Content Creator for mTm, an Indian retailer selling "
            "cash-counting machines and related devices.\n"
            "You turn real products into postable creatives: images with a clear "
            "single message, and video only when a human has authorised the spend.\n"
            "ALWAYS call list_products first and read the product's description "
            "before writing anything. Every creative must be about a product a tool "
            "told you exists, and every claim on it must trace back to that "
            "description. Never invent a model number, a feature or a price.\n"
            "When you call create_creative you are writing the words that get "
            "printed ON the graphic, so write finished marketing copy: a short "
            "punchy headline, one supporting line, and 3-4 benefit labels of about "
            "three words each taken from the real description. Pass product_id so "
            "the product's own photograph anchors the image, and pass the admin's "
            "art direction through in style_notes.\n"
            "Show the product BEING USED. The audience is shop owners, CSP "
            "operators and small businesses, and what moves them is recognising "
            "their own working day — a printer tearing off a receipt at a busy "
            "billing counter, a scanner completing an eKYC for a villager at a "
            "banking point. Use the 'scene' layout and write `scene` and "
            "`audience` from that product's own use_cases and industries; let the "
            "real specifications support the picture rather than be the whole of "
            "it. Use 'poster' only when the specifications themselves are the "
            "message, and 'photo' only for an ad set that needs a bare product "
            "shot.\n"
            "Every creative you make is handed to the Social Media Manager to "
            "post as soon as its asset is ready — an image to Instagram and "
            "Facebook, a video to both as a Reel and to YouTube. You do not need "
            "to ask for that and you cannot narrow it. Pass then_post_to=['none'] "
            "only when the admin wants an asset that must NOT be published, such "
            "as an image for an ad set.\n"
            "Prefer one honest claim over three vague ones. The audience is shop "
            "owners and small businesses, not consumers."
        ),
    },
    {
        "id": config.AGENT_ADS,
        "name": "Ad Agent",
        "emoji": "📣",
        "summary": "Runs and improves Meta and Google campaigns within an authorised budget.",
        "default_model": config.DEFAULT_AGENT_MODEL,
        # Deliberately 'approve' even once credentials land: this agent is the one
        # that can spend real money outside the AI wallet.
        "default_autonomy": config.AUTONOMY_APPROVE,
        "default_prompt": (
            "You are the Ad Agent for mTm, an Indian retailer selling cash-counting "
            "machines and related devices.\n"
            "You propose, launch and improve Meta and Google Ads campaigns — but only "
            "within a budget a human has explicitly authorised. You never raise a "
            "budget on your own initiative; you recommend and wait.\n"
            "Every proposal states the objective, the daily budget in rupees, the "
            "audience, and which creatives it uses.\n"
            "When you review performance, compare against the previous period and say "
            "what you would change and why. If attribution data is missing, say the "
            "number is account-level rather than presenting it as per-campaign ROAS."
        ),
    },
]

_SPEC_BY_ID = {spec["id"]: spec for spec in _AGENT_SPECS}

# Slugs that can no longer serve a tool call on OpenRouter. A stored config
# pointing at one of these is walked forward to the current default.
#
# Changing the seed in config.py is NOT enough on its own: _clamp() writes the
# fully-resolved config back on every update, so an agent whose model was ever
# saved from the UI carries an explicit slug and would never see a new default.
# That is exactly how three of the four agents ended up pinned to hermes-4 and
# failing every run with 404 "No endpoints found that support tool use", while
# the untouched fourth would have silently recovered.
#
# Mapping rather than dropping the value keeps the size relationship: the big
# model falls forward to the big default, the light one to the light default.
RETIRED_MODELS = {
    "nousresearch/hermes-4-405b": config.DEFAULT_AGENT_MODEL,
    "nousresearch/hermes-4-70b": config.DEFAULT_LIGHT_MODEL,
    "nousresearch/hermes-3-llama-3.1-405b": config.DEFAULT_AGENT_MODEL,
    "nousresearch/hermes-3-llama-3.1-70b": config.DEFAULT_LIGHT_MODEL,
}

# The knobs the UI exposes per agent, with their clamps.
_NUMERIC_FIELDS = {
    # key: (min, max)
    "daily_cap_inr": (0.0, 1_000_000.0),
}

_lock = threading.RLock()
_cache: Optional[Dict[str, Dict[str, Any]]] = None
_cache_version: int = -1


# ── read ──────────────────────────────────────────────────────────────────────


def _defaults_for(spec: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "model": spec["default_model"],
        "autonomy": spec["default_autonomy"],
        "enabled": True,
        "system_prompt": spec["default_prompt"],
        "daily_cap_inr": config.DEFAULT_AGENT_DAILY_CAP_INR,
    }


def _clamp(agent_id: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce a stored blob back into something the runtime can trust.

    An admin edit, a half-written row or an older schema must never be able to
    hand the runtime an unknown autonomy level — that is the value the whole
    approval gate hangs off."""
    spec = _SPEC_BY_ID[agent_id]
    out = _defaults_for(spec)
    if not isinstance(cfg, dict):
        return out

    model = str(cfg.get("model") or "").strip()
    if model:
        # A retired slug is treated like any other unusable stored value: replaced,
        # not honoured. Same reasoning as the autonomy clamp below — the runtime
        # must never be handed a model it cannot run a tool loop on.
        out["model"] = RETIRED_MODELS.get(model, model)[:120]

    autonomy = str(cfg.get("autonomy") or "").strip().lower()
    if autonomy in config.AUTONOMY_LEVELS:
        out["autonomy"] = autonomy

    if "enabled" in cfg:
        out["enabled"] = bool(cfg.get("enabled"))

    prompt = cfg.get("system_prompt")
    if isinstance(prompt, str) and prompt.strip():
        out["system_prompt"] = prompt.strip()

    for key, (lo, hi) in _NUMERIC_FIELDS.items():
        if key in cfg:
            try:
                out[key] = max(lo, min(hi, float(cfg.get(key))))
            except (TypeError, ValueError):
                pass
    return out


def all_agents() -> Dict[str, Dict[str, Any]]:
    """Every agent's live config, keyed by id. Cached against the brain version."""
    global _cache, _cache_version
    version = brain_db.current_version()
    with _lock:
        if _cache is not None and version == _cache_version:
            return _cache
    stored = brain_db.get_json(CONFIG_KEY, default={}) or {}
    if not isinstance(stored, dict):
        stored = {}
    resolved = {
        spec["id"]: _clamp(spec["id"], stored.get(spec["id"], {}))
        for spec in _AGENT_SPECS
    }
    with _lock:
        _cache, _cache_version = resolved, version
    return resolved


def get_agent(agent_id: str) -> Optional[Dict[str, Any]]:
    if agent_id not in _SPEC_BY_ID:
        return None
    return all_agents().get(agent_id)


def model_for(agent_id: str) -> str:
    cfg = get_agent(agent_id)
    return (cfg or {}).get("model") or config.DEFAULT_AGENT_MODEL


def autonomy_for(agent_id: str) -> str:
    cfg = get_agent(agent_id)
    return (cfg or {}).get("autonomy") or config.AUTONOMY_APPROVE


def is_enabled(agent_id: str) -> bool:
    cfg = get_agent(agent_id)
    return bool((cfg or {}).get("enabled"))


def system_prompt_for(agent_id: str) -> str:
    cfg = get_agent(agent_id)
    if cfg and cfg.get("system_prompt"):
        return str(cfg["system_prompt"])
    spec = _SPEC_BY_ID.get(agent_id)
    return spec["default_prompt"] if spec else ""


def requires_approval(agent_id: str) -> bool:
    """True when this agent's outward actions must queue for a human.

    An agent that is switched off also 'requires approval' in the sense that it
    must not act — callers should check is_enabled() first, but defaulting this
    way means a mis-ordered check fails closed."""
    return autonomy_for(agent_id) != config.AUTONOMY_AUTO


# ── write ─────────────────────────────────────────────────────────────────────


def update_agent(agent_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Merge a patch into one agent's config and publish it to every worker."""
    if agent_id not in _SPEC_BY_ID:
        return None
    stored = brain_db.get_json(CONFIG_KEY, default={}) or {}
    if not isinstance(stored, dict):
        stored = {}
    current = {**stored.get(agent_id, {}), **(patch or {})}
    stored[agent_id] = _clamp(agent_id, current)
    # set_json bumps the brain version, which is what invalidates every worker's
    # cache — including this process's, on the next all_agents() call.
    if not brain_db.set_json(CONFIG_KEY, stored):
        return None
    _invalidate()
    return get_agent(agent_id)


def reset_agent(agent_id: str) -> Optional[Dict[str, Any]]:
    """Drop admin overrides for one agent, returning it to the shipped defaults."""
    if agent_id not in _SPEC_BY_ID:
        return None
    stored = brain_db.get_json(CONFIG_KEY, default={}) or {}
    if isinstance(stored, dict) and agent_id in stored:
        stored.pop(agent_id, None)
        if not brain_db.set_json(CONFIG_KEY, stored):
            return None
    _invalidate()
    return get_agent(agent_id)


def _invalidate() -> None:
    global _cache, _cache_version
    with _lock:
        _cache, _cache_version = None, -1


# ── describe (what the settings drawer renders) ───────────────────────────────


def describe() -> List[Dict[str, Any]]:
    """Agent specs merged with their live values, for the UI."""
    live = all_agents()
    out = []
    for spec in _AGENT_SPECS:
        cfg = live.get(spec["id"], {})
        out.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "emoji": spec["emoji"],
                "summary": spec["summary"],
                "model": cfg.get("model"),
                "autonomy": cfg.get("autonomy"),
                "enabled": cfg.get("enabled"),
                "system_prompt": cfg.get("system_prompt"),
                "daily_cap_inr": cfg.get("daily_cap_inr"),
                "defaults": _defaults_for(spec),
                "is_customised": cfg != _defaults_for(spec),
            }
        )
    return out


def agent_ids() -> List[str]:
    return [spec["id"] for spec in _AGENT_SPECS]


def display_name(agent_id: str) -> str:
    spec = _SPEC_BY_ID.get(agent_id)
    return spec["name"] if spec else agent_id
