"""
services/reels/openrouter.py
────────────────────────────
The single OpenRouter client that funds the whole reel (video generation, with
Seedance's own narration audio) from one API key. Uses `requests` (a pinned
dependency) so the CI-locked requirement set is untouched, and runs on worker
threads so its blocking polls never stall the event loop.

Talks to OpenRouter's real, shipped video-generation API (POST /videos, poll
GET /videos/{id}) — see https://openrouter.ai/docs/guides/overview/multimodal/
video-generation. Response parsing is deliberately defensive (falls back across
a couple of plausible field names) because a provider-side schema tweak should
degrade to a clear error the pipeline records, not a crash — but the primary
field names below (`polling_url`, `unsigned_urls`, `usage.cost`) are the ones
OpenRouter's own docs specify, not a guess. Confirm the model slug and live
price via `list_video_models()` before trusting config.py's defaults; spend
protection itself lives in pipeline.py (the kill switch), not here — this
module is pure transport.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from . import config

logger = logging.getLogger(__name__)


class OpenRouterError(RuntimeError):
    """Any non-recoverable OpenRouter failure (HTTP error, timeout, bad body)."""


@dataclass
class TTSResult:
    audio_bytes: bytes = b""
    content_type: str = "audio/mpeg"
    cost_usd: float = 0.0
    model_used: str = ""


@dataclass
class VideoResult:
    video_bytes: Optional[bytes] = None
    video_url: Optional[str] = None
    duration_seconds: int = 0
    cost_usd: float = 0.0
    raw: Dict[str, Any] = field(default_factory=dict)


def _headers() -> Dict[str, str]:
    if not config.OPENROUTER_API_KEY:
        raise OpenRouterError("OPENROUTER_API_KEY is not configured")
    return {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        # OpenRouter attribution headers (optional but recommended).
        "HTTP-Referer": config.PUBLIC_BASE_URL or "https://mtm-store.com",
        # Plain ASCII hyphen, not an em-dash: HTTP header values are encoded as
        # latin-1 by http.client, and a non-latin-1 character here raises
        # UnicodeEncodeError before the request ever reaches the socket — which
        # is why a crash here shows zero activity on OpenRouter's own side.
        "X-Title": "mTm DaSh - Product Reels",
    }


def _url(path: str) -> str:
    return f"{config.OPENROUTER_BASE_URL.rstrip('/')}{path}"


# ── Model discovery / live pricing ────────────────────────────────────────────

def list_video_models() -> List[Dict[str, Any]]:
    """GET the video models catalogue so a caller can confirm the slug + live
    $/second before committing to a generation run."""
    resp = requests.get(
        _url(config.VIDEO_MODELS_ENDPOINT),
        headers=_headers(),
        timeout=config.HTTP_TIMEOUT_SECONDS,
    )
    if resp.status_code >= 400:
        raise OpenRouterError(f"models endpoint {resp.status_code}: {resp.text[:300]}")
    body = resp.json()
    return body.get("data", body) if isinstance(body, dict) else body


def _dig(d: Any, *keys: str) -> Any:
    """First non-None value among nested/aliased keys on a dict."""
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


# ── Video generation (reference-to-video: Seedance owns the whole shot list) ──

def generate_video(
    prompt: str,
    reference_image_urls: List[str],
    seconds: Optional[int] = None,
    resolution: Optional[str] = None,
    aspect_ratio: Optional[str] = None,
    generate_audio: bool = True,
    seed: Optional[int] = None,
    anchor_first_frame: bool = True,
) -> VideoResult:
    """Submit one reel to Seedance and return the finished clip. Every caller
    (pipeline.py) only catches OpenRouterError, so this is the one seam that
    MUST turn any failure — a bad response, a network error, an encoding bug
    like the em-dash-in-a-header one that shipped 2026-08-13 — into that type.
    Without this, an unanticipated exception skips the pipeline's "mark the
    reel failed" step entirely and leaves it wedged in 'generating' forever
    with no error message, which is exactly what happened live before this."""
    try:
        return _generate_video(
            prompt, reference_image_urls, seconds, resolution, aspect_ratio,
            generate_audio, seed, anchor_first_frame,
        )
    except OpenRouterError:
        raise
    except Exception as exc:
        raise OpenRouterError(f"video generate: unexpected {type(exc).__name__}: {exc}") from exc


def _generate_video(
    prompt: str,
    reference_image_urls: List[str],
    seconds: Optional[int],
    resolution: Optional[str],
    aspect_ratio: Optional[str],
    generate_audio: bool,
    seed: Optional[int],
    anchor_first_frame: bool,
) -> VideoResult:
    """Submit one reel to Seedance and return the finished clip.

    Two mutually exclusive conditioning modes, because OpenRouter's docs are
    explicit that they cannot be combined: "If both fields are provided,
    `frame_images` takes precedence and the request is treated as
    image-to-video" — i.e. passing both SILENTLY DISCARDS every
    input_reference.

      anchor_first_frame=True  → `frame_images` first_frame = the real product
        photo. The video literally begins on that exact image, which is by far
        the strongest product-fidelity constraint available and the reason a
        product reel must use it: reference-only conditioning treats the photo
        as loose inspiration and lets the model redraw the product's form.
        Cost: only the anchor photo conditions the render; the rest are dropped.

      anchor_first_frame=False → `input_references` (all photos, style/content
        guidance). More creative freedom, weaker identity lock.

    `generate_audio=True` asks Seedance to produce the narration itself (the
    prompt states the language and the exact line); there is no separate TTS
    pass or mux step in this design.
    """
    seconds = seconds or config.VIDEO_DURATION_SECONDS
    usable = [url for url in reference_image_urls if url]
    payload: Dict[str, Any] = {
        "model": config.VIDEO_MODEL,
        "prompt": prompt,
        "duration": seconds,
        "resolution": resolution or config.DEFAULT_VIDEO_QUALITY,
        "aspect_ratio": aspect_ratio or config.VIDEO_ASPECT_RATIO,
        "generate_audio": generate_audio,
    }
    if anchor_first_frame and usable:
        payload["frame_images"] = [
            {
                "type": "image_url",
                "image_url": {"url": usable[0]},
                "frame_type": "first_frame",
            }
        ]
    else:
        payload["input_references"] = [
            {"type": "image_url", "image_url": {"url": url}} for url in usable
        ]
    if seed is not None:
        payload["seed"] = seed

    resp = requests.post(
        _url(config.VIDEO_CREATE_ENDPOINT),
        headers=_headers(),
        json=payload,
        timeout=config.HTTP_TIMEOUT_SECONDS,
    )
    if resp.status_code >= 400:
        raise OpenRouterError(f"video create {resp.status_code}: {resp.text[:300]}")
    body = resp.json()

    job_id = _dig(body, "id", "job_id", "task_id", "generation_id")
    status = str(_dig(body, "status") or "").lower()
    inline_url = _extract_video_url(body)
    if inline_url or status in {"succeeded", "completed", "done"}:
        return _finalize_video(body, seconds)
    if job_id:
        return _poll_video(str(job_id), seconds)
    raise OpenRouterError(f"video create: unrecognised response {str(body)[:300]}")


def _extract_video_url(body: Dict[str, Any]) -> Optional[str]:
    urls = _dig(body, "unsigned_urls", "urls")
    if isinstance(urls, list) and urls:
        first = urls[0]
        return first if isinstance(first, str) else _dig(first, "url")
    url = _dig(body, "video_url", "url", "output_url")
    if url:
        return url
    output = _dig(body, "output", "result", "data")
    if isinstance(output, dict):
        return _dig(output, "video_url", "url")
    if isinstance(output, list) and output:
        first = output[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            return _dig(first, "video_url", "url")
    return None


def _extract_cost_usd(body: Dict[str, Any], seconds: int) -> float:
    usage = _dig(body, "usage")
    reported = _dig(usage, "cost") if usage else _dig(body, "cost", "total_cost")
    if reported is not None:
        return round(float(reported), 6)
    return round(seconds * config.VIDEO_USD_PER_SECOND_ESTIMATE, 6)


def _finalize_video(body: Dict[str, Any], seconds: int) -> VideoResult:
    url = _extract_video_url(body)
    result = VideoResult(
        video_url=url,
        duration_seconds=seconds,
        cost_usd=_extract_cost_usd(body, seconds),
        raw=body,
    )
    if url:
        result.video_bytes = _download(url)
    return result


def _poll_video(job_id: str, seconds: int) -> VideoResult:
    deadline = time.time() + config.JOB_POLL_TIMEOUT_SECONDS
    status_path = config.video_status_endpoint(job_id)
    while time.time() < deadline:
        time.sleep(config.JOB_POLL_INTERVAL_SECONDS)
        resp = requests.get(
            _url(status_path), headers=_headers(), timeout=config.HTTP_TIMEOUT_SECONDS
        )
        if resp.status_code >= 400:
            raise OpenRouterError(f"video poll {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        status = str(_dig(body, "status") or "").lower()
        if status in {"succeeded", "completed", "done"} or _extract_video_url(body):
            return _finalize_video(body, seconds)
        if status in {"failed", "error", "canceled", "cancelled"}:
            raise OpenRouterError(f"video job {job_id} failed: {str(body)[:200]}")
    raise OpenRouterError(f"video job {job_id} timed out after {config.JOB_POLL_TIMEOUT_SECONDS}s")


# ── Narration (a real TTS model, not the video model's approximation) ────────

def synthesize_speech(script: str, voice: Optional[str] = None) -> TTSResult:
    """Read `script` aloud via OpenRouter's OpenAI-compatible /audio/speech.

    This exists because Seedance's own `generate_audio` mispronounced words on
    the 2026-08-13 clips — a video model approximates speech the way it
    approximates lettering. A TTS model utters exactly the characters given, so
    the narration is deterministic and the voice is selectable.

    Falls back to a second model if the first errors, so one bad voice endpoint
    doesn't cost the whole (already-paid-for) reel its audio. Returns an empty
    result for empty input rather than calling out.
    """
    script = (script or "").strip()
    if not script:
        return TTSResult()

    last_error: Optional[str] = None
    for model in (config.TTS_MODEL, config.TTS_FALLBACK_MODEL):
        if not model:
            continue
        try:
            payload = {
                "model": model,
                "input": script,
                "voice": voice or config.TTS_VOICE,
                "response_format": "mp3",
            }
            if config.TTS_INSTRUCTIONS:
                payload["instructions"] = config.TTS_INSTRUCTIONS
            resp = requests.post(
                _url(config.TTS_ENDPOINT),
                headers=_headers(),
                json=payload,
                timeout=config.HTTP_TIMEOUT_SECONDS,
            )
            if resp.status_code >= 400:
                raise OpenRouterError(f"tts {model} {resp.status_code}: {resp.text[:200]}")
            if not resp.content:
                raise OpenRouterError(f"tts {model} returned no audio")
            return TTSResult(
                audio_bytes=resp.content,
                content_type=resp.headers.get("Content-Type", "audio/mpeg"),
                cost_usd=round((len(script) / 1000.0) * config.TTS_USD_PER_1K_CHARS, 6),
                model_used=model,
            )
        except Exception as exc:  # noqa: BLE001 - try the next model, then report
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("reels.tts: %s failed (%s); trying next model", model, last_error)
    raise OpenRouterError(f"all TTS models failed — last error: {last_error}")


def _download(url: str) -> bytes:
    """Confirmed live 2026-08-13: the finished-clip URL OpenRouter actually
    returns is their own authenticated /videos/{id}/content endpoint, not an
    unsigned CDN link — fetching it without the API key 401s, which silently
    threw away three real, already-billed generations before this was caught.
    Only attach the key on OpenRouter's own host: a genuinely pre-signed URL on
    a different domain (e.g. an S3 bucket) must NOT receive it — that would leak
    the key to a third party for no reason.
    """
    same_host = urlparse(url).netloc == urlparse(config.OPENROUTER_BASE_URL).netloc
    headers = _headers() if same_host else {}
    resp = requests.get(url, headers=headers, timeout=config.HTTP_TIMEOUT_SECONDS)
    if resp.status_code >= 400:
        raise OpenRouterError(f"asset download {resp.status_code} for {url[:120]}")
    return resp.content
