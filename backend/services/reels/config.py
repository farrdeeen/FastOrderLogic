"""
services/reels/config.py
────────────────────────
Every tunable knob for the reel feature in one place. Seedance's model slug and
per-second price shift on OpenRouter — confirm both live via GET /videos/models
before trusting a hardcoded number — so all of these are environment-overridable,
and the pipeline records the price it actually paid (OpenRouter's own
`usage.cost` on the finished job) rather than trusting this file's estimate.

Nothing here performs I/O; it is pure configuration read once at import time.
"""

import os
from pathlib import Path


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


# ── OpenRouter: the single funding/billing source for the whole reel ──────────
# We deliberately reuse the same OPENROUTER_API_KEY the chat agent already uses,
# so there is exactly one key funding everything.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL = _env_str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

# Video generation — OpenRouter's real async video API (POST /videos, poll
# GET /videos/{id}). Seedance 2.5 is ByteDance's current top-tier model: it takes
# a text prompt plus up to 50 reference images/video/audio assets and returns ONE
# finished clip with its own shot composition and (optionally) generated audio —
# there is no per-shot orchestration left for this app to do.
VIDEO_MODEL = _env_str("REELS_VIDEO_MODEL", "bytedance/seedance-2.5")
VIDEO_CREATE_ENDPOINT = "/videos"
VIDEO_MODELS_ENDPOINT = "/videos/models"


def video_status_endpoint(job_id: str) -> str:
    return f"/videos/{job_id}"


# Narration is produced by a DEDICATED TTS model and muxed onto silent video —
# NOT by Seedance. Letting the video model speak was tried live on 2026-08-13
# and it mispronounces words for the same reason it misspells them: it
# approximates speech rather than reading the script. A TTS model says exactly
# the characters it is given, in a chosen voice, for a fraction of a rupee.
NARRATION_LANGUAGES = {"hi": "Hindi", "en": "English"}
DEFAULT_NARRATION_LANGUAGE = _env_str("REELS_DEFAULT_LANGUAGE", "hi")

# OpenRouter's TTS endpoint is OpenAI-Audio-compatible (POST /audio/speech).
TTS_ENDPOINT = "/audio/speech"
TTS_MODEL = _env_str("REELS_TTS_MODEL", "openai/gpt-4o-mini-tts")
TTS_FALLBACK_MODEL = _env_str("REELS_TTS_FALLBACK_MODEL", "hexgrad/kokoro-82m")
TTS_VOICE = _env_str("REELS_TTS_VOICE", "alloy")
# Steers delivery on models that accept it (gpt-4o-mini-tts); harmlessly ignored
# by those that don't. Pronunciation of Indian brand/product names is the whole
# reason this feature moved off the video model's own voice.
TTS_INSTRUCTIONS = _env_str(
    "REELS_TTS_INSTRUCTIONS",
    "Read the text exactly as written, in a warm, confident Indian accent at a "
    "measured pace. Pronounce every brand, product and place name clearly and "
    "correctly. Do not add, translate, skip or improvise any words.",
)
# Rough estimate only — the ledger records what OpenRouter actually reports when
# it reports anything. TTS is ~1000x cheaper than the video, so this figure
# never meaningfully moves the reel's total.
TTS_USD_PER_1K_CHARS = _env_float("REELS_TTS_USD_PER_1K_CHARS", 0.015)

# One reel = one ~30s Seedance generation. No segments, no fixed intro/outro —
# Seedance owns the whole shot list and how the reference photos are used across
# it (Section: "let Seedance generate everything").
VIDEO_DURATION_SECONDS = _env_int("REELS_VIDEO_DURATION_SECONDS", 30)

# Pin the video's FIRST FRAME to the real product photo (OpenRouter
# `frame_images`/first_frame) instead of passing the photos as loose
# `input_references`. On for product reels by design: reference-only
# conditioning treats the photo as inspiration and lets Seedance redraw the
# product's form/label, which is exactly the drift seen on the 2026-08-13
# outputs. The two modes CANNOT be combined — OpenRouter drops every
# input_reference when frame_images is present — so anchoring means only the
# hero photo conditions the render. Fidelity wins for a product reel.
ANCHOR_FIRST_FRAME = _env_bool("REELS_ANCHOR_FIRST_FRAME", True)
VIDEO_ASPECT_RATIO = _env_str("REELS_VIDEO_ASPECT_RATIO", "9:16")  # vertical reel
VIDEO_FPS = _env_int("REELS_VIDEO_FPS", 24)

# Quality is a per-reel user choice, not a fixed constant — 720p is the
# recommended default (plenty for a feed video; 1080p mostly bills for pixels a
# phone screen never resolves).
QUALITY_OPTIONS = {
    "480p": {"label": "480p — draft, cheapest", "width": 854, "height": 480},
    "720p": {"label": "720p — HD, recommended", "width": 1280, "height": 720},
    "1080p": {"label": "1080p — highest cost", "width": 1920, "height": 1080},
}
DEFAULT_VIDEO_QUALITY = _env_str("REELS_DEFAULT_QUALITY", "720p")


def valid_quality(quality) -> str:
    return quality if quality in QUALITY_OPTIONS else DEFAULT_VIDEO_QUALITY


def valid_language(language) -> str:
    return language if language in NARRATION_LANGUAGES else DEFAULT_NARRATION_LANGUAGE


# ── Cost model ──────────────────────────────────────────────────────────────
# Real spend is whatever OpenRouter's `usage.cost` says once the job completes —
# the figure below is only an upfront ESTIMATE so the approval screen can show
# "~₹X" before any money is spent. bytedance/seedance-2.5 lists from ~$0.10/s on
# OpenRouter as of Aug 2026 (confirm live via GET /videos/models — it moves).
USD_TO_INR = _env_float("REELS_USD_TO_INR", 88.0)
VIDEO_USD_PER_SECOND_ESTIMATE = _env_float("REELS_VIDEO_USD_PER_SECOND_ESTIMATE", 0.1028)


def estimate_cost_inr(seconds: int = None) -> float:
    seconds = seconds or VIDEO_DURATION_SECONDS
    return round(seconds * VIDEO_USD_PER_SECOND_ESTIMATE * USD_TO_INR, 2)


# Spec target: keep one reel comfortably under ₹500 all-in. Recorded per-reel so
# the ₹ ceiling can be enforced/alerted at generation time — the live value comes
# from OpenRouter's usage.cost, not this estimate.
BUDGET_CEILING_INR = _env_float("REELS_BUDGET_CEILING_INR", 520.0)
BUDGET_TARGET_LOW_INR = _env_float("REELS_BUDGET_TARGET_LOW_INR", 450.0)

# ── Drift / product-fidelity QA gate ──────────────────────────────────────────
# Perceptual similarity 0..1 between the canonical reference photos and sampled
# frames from the generated video (best match across every photo x frame pair).
# Below threshold → auto-retry once, then flag for manual review.
DRIFT_THRESHOLD = _env_float("REELS_DRIFT_THRESHOLD", 0.70)
DRIFT_MAX_RETRIES = _env_int("REELS_DRIFT_MAX_RETRIES", 1)
DRIFT_SAMPLE_FRAMES = _env_int("REELS_DRIFT_SAMPLE_FRAMES", 5)

# ── Job polling (video generation is async on OpenRouter's side) ──────────────
JOB_POLL_INTERVAL_SECONDS = _env_int("REELS_JOB_POLL_INTERVAL_SECONDS", 8)
JOB_POLL_TIMEOUT_SECONDS = _env_int("REELS_JOB_POLL_TIMEOUT_SECONDS", 600)
HTTP_TIMEOUT_SECONDS = _env_int("REELS_HTTP_TIMEOUT_SECONDS", 120)

# Worker threads processing reels concurrently (kept small — generation is the
# expensive, rate-limited step; we don't want to fan out unbounded spend).
WORKER_THREADS = _env_int("REELS_WORKER_THREADS", 2)

# A reel stuck in an in-progress status (generating/drift_check/assembling/
# compositing) for longer than this is guaranteed orphaned — no live worker
# could still legitimately be processing it, since the retry loop's own
# worst case is bounded by JOB_POLL_TIMEOUT_SECONDS x (DRIFT_MAX_RETRIES+1).
# Only a process restart/crash mid-flight (a deploy, an OOM kill) leaves a row
# like this, and store.sweep_orphaned_reels() marks it failed on next startup
# so the UI never shows a permanently-spinning reel. Generous margin above the
# worst case on purpose — this must never fire on a genuinely healthy run.
ORPHAN_TIMEOUT_SECONDS = _env_int(
    "REELS_ORPHAN_TIMEOUT_SECONDS",
    JOB_POLL_TIMEOUT_SECONDS * (DRIFT_MAX_RETRIES + 1) + 600,
)

# ── Spend kill switch ─────────────────────────────────────────────────────────
# Spend is protected by a kill switch stored in the DB (reel_settings) so it can
# be toggled at runtime with no redeploy:
#   • a manual on/off switch a super-admin can flip to halt ALL generation, and
#   • an auto-trip: once cumulative recorded spend reaches the user-set ceiling
#     the switch engages itself and blocks further billable calls.
# This value only SEEDS the ceiling on first run; the live ceiling is edited via
# POST /reels/kill-switch and persisted in reel_settings. 0 = no auto ceiling.
DEFAULT_SPEND_CEILING_INR = _env_float("REELS_SPEND_CEILING_INR", 5000.0)

# ── ffmpeg binaries (system) ──────────────────────────────────────────────────
FFMPEG_BIN = _env_str("REELS_FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = _env_str("REELS_FFPROBE_BIN", "ffprobe")

# ── Storage paths (under the gitignored backend/media tree so generated assets
#    survive `git clean -fd` on deploy and are served by routes/media.py) ──────
MEDIA_ROOT = Path(
    os.getenv("CHAT_MEDIA_ROOT", str(Path(__file__).resolve().parents[2] / "media"))
)
REELS_DIR = MEDIA_ROOT / "reels"  # per-reel working + output assets

# Public URL prefix for anything under MEDIA_ROOT (served by routes/media.py).
PUBLIC_BASE_URL = (
    os.getenv("CHAT_MEDIA_PUBLIC_BASE_URL")
    or os.getenv("PUBLIC_BACKEND_URL")
    or os.getenv("BASE_URL")
    or ""
).rstrip("/")

# ── Upload limits (reference photos / screenshots) ────────────────────────────
# A reel needs at least one reference image — from an uploaded screenshot, a
# picked catalogue product's own photos, or both. The upper bound keeps a single
# generation call well under Seedance 2.5's 50-asset ceiling.
MAX_PHOTOS = _env_int("REELS_MAX_PHOTOS", 10)
MIN_PHOTOS = _env_int("REELS_MIN_PHOTOS", 1)
MAX_PHOTO_BYTES = _env_int("REELS_MAX_PHOTO_BYTES", 12 * 1024 * 1024)
ALLOWED_PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp"}

# Square canvas the canonical photo is normalised onto (fed to the video model).
CANONICAL_SIZE = _env_int("REELS_CANONICAL_SIZE", 1024)

# ── Editable on-screen text (Addendum 8) ──────────────────────────────────────
# Text is NEVER baked into the AI video — it is composited on top of the finished
# clip with ffmpeg drawtext (zero OpenRouter cost, editable any time). drawtext
# needs a font file on hosts without fontconfig; leave blank to let ffmpeg pick a
# default, or point at a bundled .ttf. The first path that exists wins.
OVERLAY_FONT_FILE = _env_str("REELS_OVERLAY_FONT_FILE", "")
OVERLAY_FONT_FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def resolve_overlay_font() -> str:
    """First existing font path (env override first), else '' (ffmpeg default)."""
    for candidate in [OVERLAY_FONT_FILE, *OVERLAY_FONT_FALLBACKS]:
        if candidate and Path(candidate).exists():
            return candidate
    return ""


def public_url(path) -> str:
    """Turn an absolute path under MEDIA_ROOT into a public /media/... URL."""
    p = Path(path).resolve()
    try:
        rel = p.relative_to(MEDIA_ROOT.resolve())
    except ValueError:
        return str(p)
    root_relative = "/media/" + str(rel).replace("\\", "/")
    return f"{PUBLIC_BASE_URL}{root_relative}" if PUBLIC_BASE_URL else root_relative
