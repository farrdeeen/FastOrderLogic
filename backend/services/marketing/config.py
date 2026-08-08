"""
services/marketing/config.py
────────────────────────────
Every tunable knob for the marketing agent suite, read once at import time.
Mirrors services/reels/config.py in style: pure configuration, no I/O.

Two things deliberately do NOT live here:
  • the per-agent model and autonomy dial — those are runtime-editable and live
    in brain_config['mkt_agents'] (services/marketing/agents.py), because a model
    change must not need a redeploy the way reels' VIDEO_MODEL does.
  • the wallet ceiling / kill switch — brain_config['mkt_wallet'] for the same
    reason. The values below only SEED them on first run.
"""

import os

# ── env helpers (same shape as services/reels/config.py) ──────────────────────


def _env_str(name: str, default: str) -> str:
    val = os.getenv(name)
    return val.strip() if val and val.strip() else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# ── OpenRouter (the one key funding chat, reels and now the agents) ───────────
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL = _env_str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
CHAT_ENDPOINT = "/chat/completions"
MODELS_ENDPOINT = "/models"
CREDITS_ENDPOINT = "/credits"

# The house default must be a slug OpenRouter will actually route a TOOL call to.
# Nous Hermes was the original choice — the weights do tool-call well — but no
# OpenRouter provider currently exposes `tools` for hermes-4-*, so every agent run
# came back 404 "No endpoints found that support tool use" before its first hop.
# Tool support, not raw quality, is the binding constraint here: an agent whose
# model cannot call tools has no way to read the catalogue or queue any work.
# See agents.RETIRED_MODELS, which walks stored configs off the dead slugs.
# Every agent can still be pointed anywhere from the UI (brain_config['mkt_agents']);
# this is only the seed.
DEFAULT_AGENT_MODEL = _env_str("MKT_DEFAULT_MODEL", "openai/gpt-4.1-mini")
# A cheaper slug for the high-frequency, low-stakes agents.
DEFAULT_LIGHT_MODEL = _env_str("MKT_LIGHT_MODEL", "openai/gpt-4o-mini")
# The Content Creator writes the copy that gets printed onto the artwork, so its
# output is read directly by customers rather than summarised — worth the better
# model. Gemini 3 Pro, matching the image side (gemini-3-pro-image below), and
# tool-capable, which is the hard requirement for any agent model.
DEFAULT_CONTENT_MODEL = _env_str("MKT_CONTENT_MODEL", "google/gemini-3.1-pro-preview")
# Image generation for the Content Creator.
# gemini-3-pro rather than the flash tier: a marketing creative is mostly
# typography and layout, which is exactly where the cheap tier falls down —
# merged callout rows, clipped labels, approximate lettering. That is the
# quality/spend trade the store asked for.
DEFAULT_IMAGE_MODEL = _env_str("MKT_IMAGE_MODEL", "google/gemini-3-pro-image")

# What one creative actually costs, measured rather than guessed: four real
# generations on 2026-08-05 reported $0.1403, $0.1452, $0.1413 and $0.1496 —
# ₹12.34 to ₹13.16, mean ₹12.68. Each returns ~1120 output image tokens, so the
# figure barely moves with prompt length; it is effectively a flat per-image
# charge.
#
# Used for two things: the estimate shown before an admin approves a creative,
# and the wallet fallback when OpenRouter does not report a cost of its own.
# That fallback used to be the ordinary per-token text rate, which valued an
# image at ₹0.27 — 46x under — so a run of images could have emptied the wallet
# while the ceiling reported almost nothing spent.
IMAGE_COST_USD = _env_float("MKT_IMAGE_COST_USD", 0.144)

# ── Pricing / conversion ──────────────────────────────────────────────────────
# Agents bill per token like the chat agent. OpenRouter reports usage, and for
# models where it also reports cost we prefer the reported number (see wallet).
USD_TO_INR = _env_float("MKT_USD_TO_INR", _env_float("REELS_USD_TO_INR", 88.0))
FALLBACK_COST_IN_PER_M = _env_float("MKT_COST_INPUT_PER_M", 0.90)
FALLBACK_COST_OUT_PER_M = _env_float("MKT_COST_OUTPUT_PER_M", 0.90)

# ── Wallet seeds (live values are edited at runtime, see wallet.py) ───────────
DEFAULT_WALLET_CEILING_INR = _env_float("MKT_WALLET_CEILING_INR", 10000.0)
DEFAULT_ALERT_AT_PCT = _env_int("MKT_WALLET_ALERT_PCT", 80)
# Per-agent daily rupee cap seed. 0 = uncapped (the global ceiling still applies).
DEFAULT_AGENT_DAILY_CAP_INR = _env_float("MKT_AGENT_DAILY_CAP_INR", 0.0)

# ── Runtime loop ──────────────────────────────────────────────────────────────
# How many model→tool→model round trips one agent run may take before we stop.
# A runaway loop is the other way (besides an unguarded model) that an agent
# burns money, so this is a hard stop, not a suggestion.
#
# Raised from 8 after the Social Media Manager was asked to post a finished
# creative, spent every hop calling list_work with filters that matched nothing,
# and stopped without ever reaching schedule_post. The discoverability problem
# behind that is fixed separately (see tools/analytics._summarise_work); this is
# headroom so a multi-step "find it, then act on it" task is not a coin flip.
# wallet.guard() still runs before every hop, so the ceiling remains the real cap.
MAX_TOOL_HOPS = _env_int("MKT_MAX_TOOL_HOPS", 12)
HTTP_TIMEOUT_SECONDS = _env_int("MKT_HTTP_TIMEOUT_SECONDS", 120)
MAX_TOOL_RESULT_CHARS = _env_int("MKT_MAX_TOOL_RESULT_CHARS", 12000)

# ── Worker poller ─────────────────────────────────────────────────────────────
WORKER_ENABLED = _env_bool("MKT_WORKER_ENABLED", True)
WORKER_POLL_SECONDS = _env_int("MKT_WORKER_POLL_SECONDS", 20)
WORKER_BATCH = _env_int("MKT_WORKER_BATCH", 3)
# A row claimed longer ago than this is assumed orphaned by a restart and is
# reclaimed. This is the piece reels/pipeline.py lacks, which is why a redeploy
# there strands rows at status='generating' forever.
CLAIM_STALE_MINUTES = _env_int("MKT_CLAIM_STALE_MINUTES", 30)

# ── Top Manager daily run ─────────────────────────────────────────────────────
MANAGER_ENABLED = _env_bool("MKT_MANAGER_ENABLED", True)
MANAGER_HOUR = _env_int("MKT_MANAGER_HOUR", 9)  # local server hour

# ── MCP ───────────────────────────────────────────────────────────────────────
MCP_TIMEOUT_SECONDS = _env_int("MKT_MCP_TIMEOUT_SECONDS", 30)
MCP_MAX_TOOLS_PER_SERVER = _env_int("MKT_MCP_MAX_TOOLS", 40)

# ── Secrets ───────────────────────────────────────────────────────────────────
# Fernet key for mkt_connections.secret_enc. Generate once with:
#   python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
# Absent → connections that carry a secret cannot be saved (fail closed) while
# the rest of the suite keeps working.
SECRET_KEY = os.getenv("MKT_SECRET_KEY", "")

# ── Agent identities ──────────────────────────────────────────────────────────
AGENT_MANAGER = "manager"
AGENT_SOCIAL = "social"
AGENT_CONTENT = "content"
AGENT_ADS = "ads"
AGENT_IDS = (AGENT_MANAGER, AGENT_SOCIAL, AGENT_CONTENT, AGENT_ADS)

# Non-agent spenders that share the same wallet.
SPENDER_CHAT = "chat"
SPENDER_REELS = "reels"

# ── Autonomy dial ─────────────────────────────────────────────────────────────
# 'approve' — every outward/billable action queues for a super-admin decision
# 'auto'    — the agent acts within its cap and the global ceiling
# 'off'     — the agent does not run at all
AUTONOMY_APPROVE = "approve"
AUTONOMY_AUTO = "auto"
AUTONOMY_OFF = "off"
AUTONOMY_LEVELS = (AUTONOMY_APPROVE, AUTONOMY_AUTO, AUTONOMY_OFF)

# ── mkt_work vocabulary ───────────────────────────────────────────────────────
KIND_TASK = "task"
KIND_CREATIVE = "creative"
KIND_POST = "post"
KIND_CAMPAIGN = "campaign"
KIND_METRIC = "metric"
KIND_REPORT = "report"
WORK_KINDS = (KIND_TASK, KIND_CREATIVE, KIND_POST, KIND_CAMPAIGN, KIND_METRIC, KIND_REPORT)

STATUS_DRAFT = "draft"
STATUS_QUEUED = "queued"
STATUS_PENDING_APPROVAL = "pending_approval"
STATUS_APPROVED = "approved"
STATUS_SCHEDULED = "scheduled"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_REJECTED = "rejected"
WORK_STATUSES = (
    STATUS_DRAFT, STATUS_QUEUED, STATUS_PENDING_APPROVAL, STATUS_APPROVED,
    STATUS_SCHEDULED, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED, STATUS_REJECTED,
)
# The statuses the worker is allowed to pick up.
CLAIMABLE_STATUSES = (STATUS_QUEUED, STATUS_APPROVED)

# ── Connection kinds ──────────────────────────────────────────────────────────
CONN_META_ADS = "meta_ads"
CONN_GOOGLE_ADS = "google_ads"
CONN_INSTAGRAM = "instagram"
CONN_FACEBOOK = "facebook"
CONN_YOUTUBE = "youtube"
CONN_WHATSAPP = "whatsapp"
CONN_MCP = "mcp"
# IndiaMART is not a place anything is published TO — it is a place leads come
# FROM. It lives here anyway because the thing it needs is exactly what this
# registry exists for: one credential, encrypted, editable without a redeploy,
# with a Test that proves it works. See services/indiamart_leads.py.
CONN_INDIAMART = "indiamart"
CONNECTION_KINDS = (
    CONN_META_ADS, CONN_GOOGLE_ADS, CONN_INSTAGRAM, CONN_FACEBOOK,
    CONN_YOUTUBE, CONN_MCP, CONN_WHATSAPP, CONN_INDIAMART,
)


# ── Publishing policy ─────────────────────────────────────────────────────────
# Where a finished creative goes out, decided by what the creative IS.
#
# This used to be the model's choice, and the model got it wrong in both
# directions: asked to post one creative "on instagram and facebook" it made two
# separate schedule_post calls, one per platform, which became two near-identical
# approval rows — the admin approved one, rejected the other as a duplicate, and
# the product went out on Facebook only. Left to a prompt it will keep happening,
# because "post this to both" and "post this to each" are the same sentence to a
# language model.
#
# So the platform set is derived, not asked for. An image belongs on the two feed
# platforms; a video is a Reel on both and a video on YouTube. An agent may still
# ADD a platform (WhatsApp), but it cannot subtract one, and it cannot send an
# image to YouTube — see tools/workflow._normalise_post_args.
PLATFORMS_FOR_IMAGE = ("instagram", "facebook")
PLATFORMS_FOR_VIDEO = ("instagram", "facebook", "youtube")


def platforms_for_media(media_kind: str) -> tuple:
    """The platforms a post carrying `media_kind` must go out on."""
    return (
        PLATFORMS_FOR_VIDEO
        if str(media_kind or "").lower() == "video"
        else PLATFORMS_FOR_IMAGE
    )


def usd_to_inr(usd: float) -> float:
    """One place converts, so the wallet and the dashboard can't drift apart."""
    try:
        return round(float(usd) * USD_TO_INR, 4)
    except (TypeError, ValueError):
        return 0.0
