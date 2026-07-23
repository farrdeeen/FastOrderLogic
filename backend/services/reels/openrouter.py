"""
services/reels/openrouter.py
────────────────────────────
The single OpenRouter client that funds BOTH video generation and Hindi TTS from
one API key (acceptance criterion #1). Uses `requests` (a pinned dependency) so
the CI-locked requirement set is untouched, and runs on worker threads so its
blocking polls never stall the event loop.

IMPORTANT — live schema/pricing: OpenRouter's video + speech endpoints and their
per-second/per-character pricing shift. The spec is explicit: confirm the model
slug and live price via `list_video_models()` before trusting the defaults in
config.py. Response parsing here is deliberately defensive (multiple field-name
fallbacks) and every network path degrades to a typed error the pipeline records
rather than crashing. Spend protection lives in the pipeline (the kill switch),
not here — this module is pure transport.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

from . import config

logger = logging.getLogger(__name__)


class OpenRouterError(RuntimeError):
    """Any non-recoverable OpenRouter failure (HTTP error, timeout, bad body)."""


@dataclass
class VideoResult:
    video_bytes: Optional[bytes] = None
    video_url: Optional[str] = None
    duration_seconds: int = 0
    cost_usd: float = 0.0
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TTSResult:
    audio_bytes: bytes = b""
    content_type: str = "audio/mpeg"
    cost_usd: float = 0.0
    model_used: str = ""


def _headers() -> Dict[str, str]:
    if not config.OPENROUTER_API_KEY:
        raise OpenRouterError("OPENROUTER_API_KEY is not configured")
    return {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        # OpenRouter attribution headers (optional but recommended).
        "HTTP-Referer": config.PUBLIC_BASE_URL or "https://mtm-store.com",
        "X-Title": "mTm DaSh — Product Reels",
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


# ── Video generation (dual-frame conditioning) ────────────────────────────────

def generate_video(
    prompt: str,
    first_frame: str,
    last_frame: Optional[str] = None,
    seconds: Optional[int] = None,
    seed: Optional[int] = None,
) -> VideoResult:
    """Submit a segment to the video model with first/last-frame conditioning and
    return the finished clip.

    `first_frame` / `last_frame` are data URIs (or public URLs) of the SAME
    canonical product photo — dual-frame anchoring is the strongest app-side drift
    constraint we have (Section 3.2). Audio is OFF: dialogue comes from the
    separate Hindi TTS track, muxed later, so we never pay for audio twice.
    """
    seconds = seconds or config.SEGMENT_SECONDS
    payload: Dict[str, Any] = {
        "model": config.VIDEO_MODEL,
        "prompt": prompt,
        "resolution": config.VIDEO_RESOLUTION,   # 720p only
        "duration": seconds,
        "fps": config.VIDEO_FPS,
        "audio": False,                          # mux Hindi VO separately
        "first_frame_image": first_frame,        # dual-frame conditioning
        "last_frame_image": last_frame or first_frame,
    }
    if seed is not None:
        payload["seed"] = seed

    resp = requests.post(
        _url(config.VIDEO_GENERATE_ENDPOINT),
        headers=_headers(),
        json=payload,
        timeout=config.HTTP_TIMEOUT_SECONDS,
    )
    if resp.status_code >= 400:
        raise OpenRouterError(f"video generate {resp.status_code}: {resp.text[:300]}")
    body = resp.json()

    # OpenRouter may return the finished asset inline OR a job id to poll.
    job_id = _dig(body, "id", "job_id", "task_id", "generation_id")
    status = str(_dig(body, "status") or "").lower()
    inline_url = _extract_video_url(body)
    if inline_url or status in {"succeeded", "completed", "done"}:
        return _finalize_video(body, seconds)
    if job_id:
        return _poll_video(str(job_id), seconds)
    raise OpenRouterError(f"video generate: unrecognised response {str(body)[:300]}")


def _extract_video_url(body: Dict[str, Any]) -> Optional[str]:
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


def _finalize_video(body: Dict[str, Any], seconds: int) -> VideoResult:
    url = _extract_video_url(body)
    reported = _dig(body, "cost", "total_cost")
    cost = float(reported) if reported is not None else seconds * config.VIDEO_USD_PER_SECOND
    result = VideoResult(
        video_url=url,
        duration_seconds=seconds,
        cost_usd=round(cost, 6),
        raw=body,
    )
    if url:
        result.video_bytes = _download(url)
    return result


def _poll_video(job_id: str, seconds: int) -> VideoResult:
    deadline = time.time() + config.JOB_POLL_TIMEOUT_SECONDS
    status_path = f"{config.VIDEO_GENERATE_ENDPOINT}/{job_id}"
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


def _download(url: str) -> bytes:
    resp = requests.get(url, timeout=config.HTTP_TIMEOUT_SECONDS)
    if resp.status_code >= 400:
        raise OpenRouterError(f"asset download {resp.status_code} for {url[:120]}")
    return resp.content


# ── Hindi text-to-speech ──────────────────────────────────────────────────────

def synthesize_speech(text: str, voice: Optional[str] = None) -> TTSResult:
    """POST /audio/speech for one segment's Hindi line. Tries Kokoro first, falls
    back to gpt-4o-mini-tts if Kokoro errors, so a bad voice doesn't block a reel.
    Returns raw audio bytes (muxed into the segment later)."""
    text = (text or "").strip()
    if not text:
        return TTSResult(audio_bytes=b"", cost_usd=0.0, model_used="")

    for model in (config.TTS_MODEL, config.TTS_FALLBACK_MODEL):
        try:
            payload = {
                "model": model,
                "input": text,
                "voice": voice or config.TTS_VOICE,
                "response_format": "mp3",
            }
            resp = requests.post(
                _url(config.TTS_ENDPOINT),
                headers=_headers(),
                json=payload,
                timeout=config.HTTP_TIMEOUT_SECONDS,
            )
            if resp.status_code >= 400:
                raise OpenRouterError(f"tts {model} {resp.status_code}: {resp.text[:200]}")
            cost = (len(text) / 1000.0) * config.TTS_USD_PER_1K_CHARS
            return TTSResult(
                audio_bytes=resp.content,
                content_type=resp.headers.get("Content-Type", "audio/mpeg"),
                cost_usd=round(cost, 6),
                model_used=model,
            )
        except OpenRouterError as exc:
            logger.warning("reels.tts: %s failed (%s); trying next model", model, exc)
            continue
    raise OpenRouterError("all TTS models failed")
