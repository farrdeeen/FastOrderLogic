"""
services/reels/pipeline.py
──────────────────────────
The async job orchestrator (Section 5). One reel = fixed intro + N generated
middle segments + fixed outro. Each middle segment is the unit of work AND the
unit of regeneration, so a follow-up edit re-runs exactly one segment and re-uses
everything else untouched (acceptance criteria #6).

Per-segment flow:
    submit to OpenRouter video (dual-frame conditioning, audio off)
      → download clip
      → drift check (perceptual similarity vs canonical photo)
          → below threshold: auto-retry once, then flag needs_review
      → synthesize the Hindi VO line (same OpenRouter key)
      → mux VO onto the clip
      → mark segment ready, record its ₹ cost

When every segment is ready → concat with the fixed intro/outro → reel ready.

Execution model: a small ThreadPoolExecutor. Generation is the expensive,
rate-limited step, so we keep concurrency low and never fan out unbounded spend.
Blocking work (requests, ffmpeg, Pillow) lives on these threads, never the event
loop. All state is in the DB, so GET /reels/{id}/status just reads the DB.

Billing safety: when config.LIVE is False every billable call raises
ReelsBillingDisabled; the pipeline records a clear 'billing_disabled' status and
stops WITHOUT spending. A fresh deploy therefore wires up end-to-end but never
bills until a super-admin sets REELS_LIVE=true.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import assembly, compositing, config, drift, preprocess, store
from .openrouter import OpenRouterError, generate_video, synthesize_speech

logger = logging.getLogger(__name__)

_EXECUTOR = ThreadPoolExecutor(
    max_workers=config.WORKER_THREADS, thread_name_prefix="reel-worker"
)


class KillSwitchEngaged(RuntimeError):
    """Raised before any billable call when the spend kill switch is on (manually
    or auto-tripped by the ceiling). Halts generation without spending."""


def _guard_spend(reel_id: Optional[str], segment_id: Optional[str]) -> None:
    """Called immediately before every OpenRouter (billable) call. Blocks if the
    kill switch is on, and AUTO-ENGAGES it the moment recorded spend reaches the
    user-set ceiling — so cost can never run past the limit the user set.

    Two ceilings apply, and the tighter one wins:
      • the reel-only ceiling in reel_settings (kept so an admin can cap video
        generation specifically without throttling the rest of the AI), and
      • the shared AI wallet in services/marketing/wallet.py, which counts chat,
        agent and reel spend together. Before the wallet existed, reels could sit
        under its own ceiling while total AI spend ran away unwatched.
    """
    settings = store.get_settings()
    if settings.get("kill_switch"):
        raise KillSwitchEngaged(settings.get("kill_reason") or "Kill switch is engaged")
    ceiling = settings.get("spend_ceiling_inr")
    if ceiling is not None and float(ceiling) > 0:
        spent = store.total_spend_inr()
        if spent >= float(ceiling):
            reason = f"Spend ceiling reached: ₹{spent:.2f} ≥ ₹{float(ceiling):.2f}"
            store.engage_kill_switch(reason)
            raise KillSwitchEngaged(reason)

    # The shared wallet. A halt here is reported with its own reason so the admin
    # can tell "reels hit its cap" apart from "the whole AI wallet is stopped".
    try:
        from services.marketing import wallet as _mkt_wallet
        from services.marketing import config as _mkt_config
    except Exception:  # marketing suite not importable — fall back to reel-only
        return
    try:
        _mkt_wallet.guard(_mkt_config.SPENDER_REELS)
    except _mkt_wallet.WalletHalted as exc:
        raise KillSwitchEngaged(str(exc)) from exc


# ── Filesystem layout under backend/media/reels/{reel_id}/ ────────────────────

def reel_root(reel_id: str) -> Path:
    return config.REELS_DIR / reel_id


def _sub(reel_id: str, name: str) -> Path:
    p = reel_root(reel_id) / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def raw_path(reel_id: str, seg_order: int, suffix: str) -> Path:
    return _sub(reel_id, "raw") / f"seg{seg_order:02d}{suffix}"


def canonical_path(reel_id: str, seg_order: int) -> Path:
    return _sub(reel_id, "canonical") / f"seg{seg_order:02d}.jpg"


def _segment_video_path(reel_id: str, seg_id: str) -> Path:
    return _sub(reel_id, "segments") / f"{seg_id}.mp4"


def _segment_audio_path(reel_id: str, seg_id: str) -> Path:
    return _sub(reel_id, "audio") / f"{seg_id}.mp3"


def _segment_muxed_path(reel_id: str, seg_id: str) -> Path:
    return _sub(reel_id, "muxed") / f"{seg_id}.mp4"


def pre_overlay_path(reel_id: str) -> Path:
    return reel_root(reel_id) / "pre_overlay.mp4"


def final_path(reel_id: str) -> Path:
    return reel_root(reel_id) / "final.mp4"


# ── Server-side motion enforcement (Section 3.3) ──────────────────────────────

def valid_template(template_id: Optional[str]) -> str:
    return template_id if template_id in config.MOTION_TEMPLATES else config.DEFAULT_MOTION_TEMPLATE


def sanitize_flavor(flavor: Optional[str]) -> str:
    """Strip user flavour text down to safe descriptive words. Any banned motion
    term (rotate/spin/360/reveal/…) that would force the model to invent unseen
    geometry is removed — free-form motion is never honoured."""
    text = (flavor or "").strip()
    if not text:
        return ""
    text = re.sub(r"[^0-9a-zA-Z ,.\-]", " ", text)
    lowered = text.lower()
    for term in config.BANNED_MOTION_TERMS:
        lowered = lowered.replace(term, " ")
    # Rebuild from the cleaned lowercase, collapse whitespace, cap length.
    cleaned = re.sub(r"\s+", " ", lowered).strip()
    return cleaned[:200]


def build_prompt(template_id: str, flavor: Optional[str]) -> str:
    base = config.MOTION_TEMPLATES[valid_template(template_id)]["prompt"]
    safe_flavor = sanitize_flavor(flavor)
    if safe_flavor:
        return f"{base} Scene notes: {safe_flavor}."
    return base


# ── Public entry points ───────────────────────────────────────────────────────

def enqueue_reel(reel_id: str) -> None:
    """Kick off full generation of a freshly-created reel on a worker thread."""
    _EXECUTOR.submit(_safe, _process_reel, reel_id)


def enqueue_composite(reel_id: str) -> None:
    """Re-run ONLY the text-overlay compositing step (Addendum 8). Fast, local,
    ffmpeg-only — no OpenRouter call, no billing event. Triggered by any text
    overlay add/edit/delete."""
    _EXECUTOR.submit(_safe, _recomposite_reel, reel_id)


def enqueue_segment_regen(seg_id: str) -> None:
    """Regenerate exactly one segment, then re-assemble the reel."""
    _EXECUTOR.submit(_safe, _regenerate_segment, seg_id)


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:  # pragma: no cover - worker guard
        logger.exception("reels: worker task crashed")


# ── Reel-level processing ─────────────────────────────────────────────────────

def _process_reel(reel_id: str) -> None:
    reel = store.get_reel(reel_id)
    if not reel:
        return
    store.update_reel(reel_id, status="generating", error=None)
    segments = store.list_segments(reel_id)

    any_failed = False
    any_review = False
    halted = False
    for seg in segments:
        outcome = _process_segment(reel_id, seg)
        if outcome == "halted":
            halted = True
            break
        if outcome == "failed":
            any_failed = True
        elif outcome == "needs_review":
            any_review = True

    store.recompute_reel_cost(reel_id)

    if halted:
        reason = store.get_settings().get("kill_reason") or "Spend kill switch engaged"
        store.update_reel(
            reel_id,
            status="halted",
            error=f"Generation halted — {reason}. No further spend was made. "
                  "Clear the kill switch (or raise the ceiling) to resume.",
        )
        return

    _finalize_reel(reel_id, allow_review=any_review, any_failed=any_failed)


def _finalize_reel(reel_id: str, allow_review: bool, any_failed: bool) -> None:
    """Assemble the final reel from ready segments + fixed intro/outro."""
    segments = store.list_segments(reel_id)
    ready = [s for s in segments if s["status"] == "ready" and s.get("muxed_video_url")]
    if not ready or any_failed:
        store.update_reel(
            reel_id,
            status="failed" if any_failed else "needs_review",
            error="One or more segments did not complete." if any_failed else None,
        )
        return

    store.update_reel(reel_id, status="assembling")
    try:
        seg_files = [_segment_muxed_path(reel_id, s["id"]) for s in ready]
        intro, outro = _fixed_asset_paths()
        pre = pre_overlay_path(reel_id)
        assembly.assemble_reel(seg_files, pre, intro_path=intro, outro_path=outro)
        # pre_overlay_url is the AI footage WITHOUT text — always retained so text
        # can be edited/removed later without touching the generated footage.
        store.update_reel(reel_id, pre_overlay_url=config.public_url(pre))
    except assembly.AssemblyError as exc:
        logger.warning("reels: assembly failed for %s: %s", reel_id, exc)
        store.update_reel(reel_id, status="failed", error=f"Assembly failed: {exc}")
        return

    # Composite any text overlays on top (zero-cost ffmpeg pass) → final_video_url.
    final_url = _composite_final(reel_id)
    status = "needs_review" if allow_review else "ready"
    store.update_reel(reel_id, status=status, final_video_url=final_url, error=None)


def _composite_final(reel_id: str) -> Optional[str]:
    """Build final_video_url = pre_overlay + active text overlays. With no
    overlays the final simply IS the pre-overlay footage. Never bills."""
    pre = pre_overlay_path(reel_id)
    if not pre.exists():
        reel = store.get_reel(reel_id)
        return reel.get("pre_overlay_url") if reel else None

    overlays = store.list_overlays(reel_id, only_active=True)
    if not overlays:
        return config.public_url(pre)

    styles_by_id = {s["id"]: s for s in store.list_styles()}
    out = final_path(reel_id)
    try:
        compositing.composite(pre, overlays, styles_by_id, out)
        return config.public_url(out)
    except compositing.CompositingError as exc:
        logger.warning("reels: compositing failed for %s: %s", reel_id, exc)
        # Fall back to the un-texted footage rather than losing the reel.
        return config.public_url(pre)


def _terminal_status(reel_id: str) -> str:
    segments = store.list_segments(reel_id)
    if any(s["status"] == "needs_review" for s in segments):
        return "needs_review"
    return "ready"


def _recomposite_reel(reel_id: str) -> None:
    """Overlay-edit entry point: re-composite text only, then restore the reel's
    terminal status. No segment is touched; no OpenRouter call is made."""
    reel = store.get_reel(reel_id)
    if not reel or not reel.get("pre_overlay_url"):
        return  # nothing assembled yet — overlays apply once footage exists
    prior = reel.get("status")
    store.update_reel(reel_id, status="compositing")
    final_url = _composite_final(reel_id)
    status = _terminal_status(reel_id) if prior in {"ready", "needs_review", "compositing"} else (prior or "ready")
    store.update_reel(reel_id, status=status, final_video_url=final_url, error=None)


def _fixed_asset_paths() -> Tuple[Optional[Path], Optional[Path]]:
    """Resolve the fixed intro/outro clips — DB-registered active asset first,
    else the conventional file in the static assets dir. Read as plain files;
    they never touch the billing path."""
    def resolve(kind: str, filename: str) -> Optional[Path]:
        asset = store.get_active_asset(kind)
        if asset and asset.get("video_url"):
            url = asset["video_url"]
            rel = url.split("/media/", 1)[-1] if "/media/" in url else None
            if rel:
                candidate = config.MEDIA_ROOT / rel
                if candidate.exists():
                    return candidate
        candidate = config.STATIC_ASSETS_DIR / filename
        return candidate if candidate.exists() else None

    return (
        resolve("intro", config.INTRO_FILENAME),
        resolve("outro", config.OUTRO_FILENAME),
    )


# ── Segment-level processing (the unit of generation + regeneration) ──────────

def _process_segment(reel_id: str, seg: Dict) -> str:
    """Run one segment end-to-end. Returns 'ready' | 'failed' | 'needs_review' |
    'halted'. Records the segment's status, drift score, ₹ cost, and a billing
    event per real OpenRouter charge."""
    seg_id = seg["id"]
    seg_order = seg["seg_order"]
    canonical = canonical_path(reel_id, seg_order)
    if not canonical.exists():
        store.update_segment(seg_id, status="failed", error="Canonical photo missing")
        return "failed"

    prompt = build_prompt(seg.get("prompt_template"), seg.get("prompt_flavor"))
    anchor = preprocess.to_data_uri(canonical)
    if not anchor:
        store.update_segment(seg_id, status="failed", error="Could not encode canonical photo")
        return "failed"

    video_path = _segment_video_path(reel_id, seg_id)
    cost_usd = 0.0
    best_score: Optional[float] = None

    # Generate + drift-gate with one auto-retry (Section 3.4).
    attempts = config.DRIFT_MAX_RETRIES + 1
    for attempt in range(attempts):
        store.update_segment(seg_id, status="generating", retry_count=attempt, error=None)
        # Kill-switch / spend-ceiling check immediately before the billable call.
        try:
            _guard_spend(reel_id, seg_id)
        except KillSwitchEngaged as exc:
            store.update_segment(seg_id, status="halted", error=f"Halted: {exc}")
            return "halted"
        try:
            result = generate_video(
                prompt=prompt,
                first_frame=anchor,
                last_frame=anchor,
                seconds=seg.get("duration_seconds") or config.SEGMENT_SECONDS,
                # Vary the seed per attempt so a drift retry actually re-rolls the
                # clip instead of deterministically reproducing the same failure.
                seed=1000 + seg_order * 10 + attempt,
            )
        except OpenRouterError as exc:
            logger.warning("reels: segment %s generation failed: %s", seg_id, exc)
            if attempt + 1 >= attempts:
                store.update_segment(seg_id, status="failed", error=f"Generation failed: {exc}")
                return "failed"
            continue

        # A retry means we paid for BOTH generations — accumulate so the ₹ budget
        # reflects real spend (acceptance criterion #2), don't overwrite. Each
        # generation is logged to the billing ledger for spend tracking.
        cost_usd += result.cost_usd
        store.record_billing_event(reel_id, seg_id, "video", config.VIDEO_MODEL, _to_inr(result.cost_usd))
        if result.video_bytes:
            video_path.write_bytes(result.video_bytes)
        elif result.video_url:
            store.update_segment(seg_id, generated_video_url=result.video_url)

        # Drift QA gate.
        store.update_segment(seg_id, status="drift_check")
        score = drift.score_segment(canonical, video_path) if video_path.exists() else None
        best_score = score if best_score is None else max(best_score, score or 0.0)
        logger.info("reels: segment %s drift score=%s (attempt %s)", seg_id, score, attempt)
        store.update_segment(seg_id, drift_score=score)

        if drift.passes(score):
            break
        if attempt + 1 >= attempts:
            # Failed the gate on the last attempt → flag, do NOT auto-publish.
            cost_inr = _to_inr(cost_usd)
            store.update_segment(
                seg_id,
                status="needs_review",
                generated_video_url=config.public_url(video_path) if video_path.exists() else None,
                cost=cost_inr,
                error=f"Drift check below threshold (score={score}).",
            )
            store.recompute_reel_cost(reel_id)
            return "needs_review"

    # Passed the gate → Hindi VO → mux.
    audio_path = _segment_audio_path(reel_id, seg_id)
    tts_cost_usd = 0.0
    script_line = (seg.get("script_line") or "").strip()
    if script_line:
        store.update_segment(seg_id, status="tts")
        try:
            _guard_spend(reel_id, seg_id)
        except KillSwitchEngaged as exc:
            store.update_segment(seg_id, status="halted", error=f"Halted: {exc}")
            return "halted"
        try:
            tts = synthesize_speech(script_line)
            if tts.audio_bytes:
                audio_path.write_bytes(tts.audio_bytes)
            tts_cost_usd = tts.cost_usd
            if tts.cost_usd:
                store.record_billing_event(reel_id, seg_id, "tts", tts.model_used, _to_inr(tts.cost_usd))
            store.update_segment(seg_id, audio_url=config.public_url(audio_path))
        except OpenRouterError as exc:
            logger.warning("reels: segment %s TTS failed: %s", seg_id, exc)
            # A missing VO is recoverable — proceed with a silent segment.

    store.update_segment(seg_id, status="muxing")
    muxed = _segment_muxed_path(reel_id, seg_id)
    try:
        assembly.mux_segment(video_path, audio_path if audio_path.exists() else None, muxed)
    except assembly.AssemblyError as exc:
        logger.warning("reels: segment %s mux failed: %s", seg_id, exc)
        store.update_segment(seg_id, status="failed", error=f"Mux failed: {exc}")
        return "failed"

    cost_inr = _to_inr(cost_usd + tts_cost_usd)
    store.update_segment(
        seg_id,
        status="ready",
        generated_video_url=config.public_url(video_path),
        muxed_video_url=config.public_url(muxed),
        drift_score=best_score,
        cost=cost_inr,
        error=None,
    )
    store.recompute_reel_cost(reel_id)
    return "ready"


def _regenerate_segment(seg_id: str) -> None:
    """Follow-up edit path: re-run ONE segment, then rebuild the final reel from
    the cached intro/outro + this updated segment + all other unchanged segments.
    No other segment is regenerated or re-billed (acceptance criterion #6)."""
    seg = store.get_segment(seg_id)
    if not seg:
        return
    reel_id = seg["reel_id"]
    store.update_reel(reel_id, status="generating", final_video_url=None, error=None)

    outcome = _process_segment(reel_id, seg)
    if outcome == "halted":
        reason = store.get_settings().get("kill_reason") or "Spend kill switch engaged"
        store.update_reel(
            reel_id,
            status="halted",
            error=f"Regeneration halted — {reason}. No further spend was made.",
        )
        return

    # Re-assemble using every currently-ready segment (unchanged ones keep their
    # cached muxed files; only this one changed).
    segments = store.list_segments(reel_id)
    any_failed = any(s["status"] == "failed" for s in segments)
    any_review = any(s["status"] == "needs_review" for s in segments)
    store.recompute_reel_cost(reel_id)
    _finalize_reel(reel_id, allow_review=any_review, any_failed=any_failed)


def _to_inr(cost_usd: float) -> float:
    return round(cost_usd * config.USD_TO_INR, 4)
