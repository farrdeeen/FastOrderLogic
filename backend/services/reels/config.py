"""
services/reels/config.py
────────────────────────
Every tunable knob for the reel feature in one place. Model slugs and per-second
pricing SHIFT on OpenRouter — the spec is explicit about confirming them live via
`GET /api/v1/videos/models` before trusting a hardcoded number — so all of these
are environment-overridable and the pipeline records the price it actually used
per segment (see store.Segment.cost) rather than assuming this file is current.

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


# ── OpenRouter: the single funding/billing source for BOTH video + TTS ────────
# We deliberately reuse the same OPENROUTER_API_KEY the chat agent already uses,
# so there is exactly one key funding everything (acceptance criterion #1).
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_BASE_URL = _env_str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

# Video generation. Seedance 2.0 is chosen for reference-image consistency; the
# "-fast" tier keeps us in the budget lane. Confirm the live slug + $/sec via the
# models endpoint before trusting the price below.
VIDEO_MODEL = _env_str("REELS_VIDEO_MODEL", "bytedance/seedance-2.0-fast")
VIDEO_MODELS_ENDPOINT = "/videos/models"
VIDEO_GENERATE_ENDPOINT = "/videos/generations"

# Hindi voiceover. Kokoro lists Hindi among supported languages; fall back to
# gpt-4o-mini-tts if the Hindi voice quality doesn't hold up in a real clip.
TTS_MODEL = _env_str("REELS_TTS_MODEL", "hexgrad/kokoro-82m")
TTS_FALLBACK_MODEL = _env_str("REELS_TTS_FALLBACK_MODEL", "openai/gpt-4o-mini-tts")
TTS_VOICE = _env_str("REELS_TTS_VOICE", "hf_alpha")  # a Hindi-capable Kokoro voice
TTS_ENDPOINT = "/audio/speech"

# 720p ONLY. No 1080p / premium tiers (hard constraint).
VIDEO_RESOLUTION = _env_str("REELS_VIDEO_RESOLUTION", "720p")
VIDEO_WIDTH = _env_int("REELS_VIDEO_WIDTH", 1280)
VIDEO_HEIGHT = _env_int("REELS_VIDEO_HEIGHT", 720)
VIDEO_FPS = _env_int("REELS_VIDEO_FPS", 24)

# ── Segment geometry ──────────────────────────────────────────────────────────
# ~60s reel = intro + N middle segments + outro. Each middle segment is 8-10s.
SEGMENT_SECONDS = _env_int("REELS_SEGMENT_SECONDS", 10)
MIN_SEGMENTS = _env_int("REELS_MIN_SEGMENTS", 5)
MAX_SEGMENTS = _env_int("REELS_MAX_SEGMENTS", 6)

# ── Cost model (spec target: ~₹500 video + ~₹15-20 Hindi VO per reel) ──────────
# Recorded per segment so the ₹ ceiling can be enforced/alerted mid-run. These
# defaults are estimates; the live values come from the models endpoint.
USD_TO_INR = _env_float("REELS_USD_TO_INR", 88.0)
VIDEO_USD_PER_SECOND = _env_float("REELS_VIDEO_USD_PER_SECOND", 0.09)
TTS_USD_PER_1K_CHARS = _env_float("REELS_TTS_USD_PER_1K_CHARS", 0.03)
BUDGET_CEILING_INR = _env_float("REELS_BUDGET_CEILING_INR", 520.0)
BUDGET_TARGET_LOW_INR = _env_float("REELS_BUDGET_TARGET_LOW_INR", 450.0)

# ── Drift / product-fidelity QA gate ──────────────────────────────────────────
# Perceptual similarity 0..1 between the canonical source photo and a sampled
# frame from the generated segment. Below threshold → auto-retry once, then flag.
DRIFT_THRESHOLD = _env_float("REELS_DRIFT_THRESHOLD", 0.70)
DRIFT_MAX_RETRIES = _env_int("REELS_DRIFT_MAX_RETRIES", 1)
DRIFT_SAMPLE_FRAMES = _env_int("REELS_DRIFT_SAMPLE_FRAMES", 3)

# ── Job polling (video generation is async on OpenRouter's side) ──────────────
JOB_POLL_INTERVAL_SECONDS = _env_int("REELS_JOB_POLL_INTERVAL_SECONDS", 8)
JOB_POLL_TIMEOUT_SECONDS = _env_int("REELS_JOB_POLL_TIMEOUT_SECONDS", 600)
HTTP_TIMEOUT_SECONDS = _env_int("REELS_HTTP_TIMEOUT_SECONDS", 120)

# Worker threads processing reels concurrently (kept small — generation is the
# expensive, rate-limited step; we don't want to fan out unbounded spend).
WORKER_THREADS = _env_int("REELS_WORKER_THREADS", 2)

# ── Spend kill switch ─────────────────────────────────────────────────────────
# The feature ships LIVE (it really calls OpenRouter). Spend is protected by a
# kill switch stored in the DB (reel_settings) so it can be toggled at runtime
# with no redeploy:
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
REELS_DIR = MEDIA_ROOT / "reels"          # per-reel working + output assets
STATIC_ASSETS_DIR = REELS_DIR / "static"  # fixed intro/outro clips (pre-rendered)

# Public URL prefix for anything under MEDIA_ROOT (served by routes/media.py).
PUBLIC_BASE_URL = (
    os.getenv("CHAT_MEDIA_PUBLIC_BASE_URL")
    or os.getenv("PUBLIC_BACKEND_URL")
    or os.getenv("BASE_URL")
    or ""
).rstrip("/")

# Fixed intro/outro filenames. These are pre-rendered ONCE, dropped into
# STATIC_ASSETS_DIR out-of-band, and reused for every reel — never regenerated or
# re-billed. Missing files are tolerated (assembly simply skips them).
INTRO_FILENAME = _env_str("REELS_INTRO_FILENAME", "intro.mp4")
OUTRO_FILENAME = _env_str("REELS_OUTRO_FILENAME", "outro.mp4")

# ── Upload limits ─────────────────────────────────────────────────────────────
MAX_PHOTOS = _env_int("REELS_MAX_PHOTOS", 6)
MIN_PHOTOS = _env_int("REELS_MIN_PHOTOS", 5)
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


# ── Motion-prompt library (server-enforced; NO free-form motion) ──────────────
# Section 3.3: users pick from these conservative camera motions only. Free-form
# "spin the product 360°", "reveal", "transform" prompts are never accepted —
# they force the model to imagine unseen geometry and cause drift. Optional
# descriptive flavour text is layered on top of, not instead of, these.
MOTION_TEMPLATES = {
    "slow_pan": {
        "label": "Slow Pan",
        "description": "Gentle horizontal pan across a static product.",
        "prompt": (
            "Static product held perfectly still and unchanged, slow smooth "
            "horizontal camera pan, soft studio lighting, shallow depth of field, "
            "no product rotation, no shape change, no text change on packaging."
        ),
    },
    "gentle_push_in": {
        "label": "Gentle Push-In",
        "description": "Slow dolly push toward the product.",
        "prompt": (
            "Static product, slow gentle camera push-in (dolly forward), product "
            "stays fixed and identical, clean background, soft light, no rotation, "
            "no morphing, packaging text and logo unchanged."
        ),
    },
    "parallax_background": {
        "label": "Parallax Background",
        "description": "Background drifts; product stays locked and static.",
        "prompt": (
            "Product locked static and unchanged in the foreground, subtle "
            "parallax movement in the soft blurred background only, no product "
            "motion, no deformation, logo and label text preserved exactly."
        ),
    },
    "subtle_tilt": {
        "label": "Subtle Tilt",
        "description": "Slight vertical tilt revealing the product cleanly.",
        "prompt": (
            "Static product, very subtle vertical camera tilt, product remains "
            "fixed, rigid and identical, studio backdrop, gentle lighting, no "
            "spinning, no reshaping, packaging text stays exactly the same."
        ),
    },
}
DEFAULT_MOTION_TEMPLATE = "gentle_push_in"

# Words a user's flavour text may never smuggle in — these request unseen
# geometry the model would have to hallucinate (the #1 source of drift).
BANNED_MOTION_TERMS = {
    "rotate", "rotation", "spin", "spinning", "360", "flip", "unfold", "unbox",
    "transform", "morph", "reveal", "explode", "disassemble", "turn around",
    "back view", "backside", "other side", "open the box",
}


def public_url(path) -> str:
    """Turn an absolute path under MEDIA_ROOT into a public /media/... URL."""
    p = Path(path).resolve()
    try:
        rel = p.relative_to(MEDIA_ROOT.resolve())
    except ValueError:
        return str(p)
    root_relative = "/media/" + str(rel).replace("\\", "/")
    return f"{PUBLIC_BASE_URL}{root_relative}" if PUBLIC_BASE_URL else root_relative
