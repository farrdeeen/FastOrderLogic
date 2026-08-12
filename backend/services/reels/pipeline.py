"""
services/reels/pipeline.py
──────────────────────────
The async job orchestrator. One reel = ONE Seedance generation — no per-shot
segments, no fixed intro/outro to concat. Seedance is handed every reference
photo plus a single creative prompt and returns the whole ~30s clip already
shot-composed, with its own narration audio baked in (`generate_audio=true`).

Approval gate: creating a reel (routes.create_reel) only preprocesses photos and
drafts a prompt — nothing is generated and nothing is spent. Generation starts
only from `enqueue_reel`, which routes.py calls exclusively from the explicit
`POST /reels/{id}/approve` action, after the admin has read and, if they chose,
edited the exact prompt that will be sent. That is the one and only spend
trigger; the kill switch / ceiling guard runs immediately before it either way.

Per-reel flow:
    submit to OpenRouter video (every reference photo as input_references)
      → download the finished clip
      → drift check (perceptual similarity vs the reference photos)
          → below threshold: auto-retry once, then flag needs_review
      → normalise to canonical codec/geometry at the chosen quality
      → composite any text overlays on top (zero-cost ffmpeg pass)
      → mark reel ready, record its real ₹ cost

Execution model: a small ThreadPoolExecutor. Generation is the expensive,
rate-limited step, so we keep concurrency low and never fan out unbounded spend.
Blocking work (requests, ffmpeg, Pillow) lives on these threads, never the event
loop. All state is in the DB, so GET /reels/{id}/status just reads the DB.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import assembly, compositing, config, drift, preprocess, store
from .openrouter import OpenRouterError, generate_video, synthesize_speech

logger = logging.getLogger(__name__)

_EXECUTOR = ThreadPoolExecutor(
    max_workers=config.WORKER_THREADS, thread_name_prefix="reel-worker"
)


class KillSwitchEngaged(RuntimeError):
    """Raised before the billable call when the spend kill switch is on
    (manually or auto-tripped by the ceiling). Halts generation without spending."""


def _guard_spend(estimated_inr: float = 0.0) -> None:
    """Called immediately before every OpenRouter (billable) call. Blocks if the
    kill switch is on, or if THIS call would take recorded spend past the
    user-set ceiling.

    `estimated_inr` is what the call about to be made is expected to cost, and
    passing it is what makes the ceiling an actual cap. Checking only
    `spent >= ceiling` (as this did until 2026-08-13) authorises every call
    while spend is still under the line and therefore always overshoots by up
    to the price of one generation — with a ₹500 ceiling and ~₹271 per reel,
    spend reached ₹542 before anything stopped. Pre-authorising the estimate
    means the ceiling holds.

    A call blocked for exceeding the ceiling does NOT engage the kill switch —
    the budget simply has no room for that particular job, and permanently
    halting the feature over it would be wrong. The switch auto-engages only
    when spend has genuinely reached the ceiling, i.e. there is no room left
    for anything.

    Two ceilings apply, and the tighter one wins:
      • the reel-only ceiling in reel_settings (kept so an admin can cap video
        generation specifically without throttling the rest of the AI), and
      • the shared AI wallet in services/marketing/wallet.py, which counts chat,
        agent and reel spend together.
    """
    settings = store.get_settings()
    if settings.get("kill_switch"):
        raise KillSwitchEngaged(settings.get("kill_reason") or "Kill switch is engaged")
    ceiling = settings.get("spend_ceiling_inr")
    if ceiling is not None and float(ceiling) > 0:
        ceiling = float(ceiling)
        spent = store.total_spend_inr()
        if spent >= ceiling:
            reason = f"Spend ceiling reached: ₹{spent:.2f} ≥ ₹{ceiling:.2f}"
            store.engage_kill_switch(reason)
            raise KillSwitchEngaged(reason)
        if estimated_inr and (spent + estimated_inr) > ceiling:
            raise KillSwitchEngaged(
                f"Spend ceiling would be exceeded: ₹{spent:.2f} already spent "
                f"+ ~₹{estimated_inr:.2f} for this generation > ₹{ceiling:.2f} "
                f"ceiling. Raise the ceiling to run it."
            )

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


def raw_path(reel_id: str, order: int, suffix: str) -> Path:
    return _sub(reel_id, "raw") / f"photo{order:02d}{suffix}"


def canonical_path(reel_id: str, order: int) -> Path:
    return _sub(reel_id, "canonical") / f"photo{order:02d}.jpg"


def _generated_path(reel_id: str) -> Path:
    """The single clip Seedance returns, before normalisation/compositing."""
    return reel_root(reel_id) / "generated.mp4"


def pre_overlay_path(reel_id: str) -> Path:
    return reel_root(reel_id) / "pre_overlay.mp4"


def final_path(reel_id: str) -> Path:
    return reel_root(reel_id) / "final.mp4"


# ── Default prompt drafting (editable before approval — never sent unseen) ────

def _product_lines(brief: Dict[str, Any]) -> List[str]:
    """Everything the catalogue knows about one selected product, as prompt text.

    Same source and same filtering as the Content Creator's image path
    (services/marketing/images.py) so a product briefed here and briefed there
    is described from identical facts — `products.detail()` supplies the record,
    `images._spec_lines()` filters the specifications and `images._clean_lines()`
    normalises the list columns.

    Reusing `_spec_lines` is not merely tidy: product_specifications is
    maintained for the product page and carries junk rows the live catalogue
    proves out ("USB Sand: Yes", "Version: N1.2LBUQ" on the iSH58). Reading that
    table raw would feed bookkeeping noise to the video model as though it were
    a headline feature.

    These facts steer WHAT IS DEPICTED — the setting, the hands, the job being
    done — never what is written: nothing in the reel is rendered as text (see
    the no-text rule in build_default_prompt), so a specification here is a
    direction for the scene, not a caption.
    """
    name = (brief.get("name") or "").strip()
    if not name:
        return []

    # Imported lazily: the marketing suite is optional at import time for the
    # reels package, and a missing module must degrade to fewer facts rather
    # than break generation outright.
    try:
        from services.marketing.images import _clean_lines, _spec_lines
    except Exception:  # noqa: BLE001
        _clean_lines = _spec_lines = None

    head = name
    for key in ("brand", "model"):
        value = str(brief.get(key) or "").strip()
        if value and value.lower() not in head.lower():
            head += f" ({value})" if key == "model" else f" by {value}"
    out = [f"The product is: {head}."]

    about = (brief.get("short_description") or brief.get("description") or "").strip()
    if about:
        out.append(f"What it is: {' '.join(about.split())[:300]}")

    if _clean_lines and _spec_lines:
        benefits = _clean_lines(brief.get("key_benefits"), 4, width=70)
        if benefits:
            out.append(f"What it does well: {'; '.join(benefits)}.")
        specs = _spec_lines(brief, 4, width=48)
        if specs:
            out.append(
                f"Real specifications (for choosing what to show, never to write "
                f"on screen): {'; '.join(specs)}."
            )
        # Where it is used is the single most useful steer for a usage scene —
        # the catalogue's use_cases/industries on this store are unusually
        # concrete ("AEPS Cash Withdrawal", "CSP Banking"). Categories back them
        # up because a per-product use_cases list sometimes drifts from the
        # actual buyer, which the category still gets right.
        settings = (
            _clean_lines(brief.get("use_cases"), 5, width=60)
            or _clean_lines(brief.get("categories"), 3, width=60)
        )
        if settings:
            out.append(f"Where it is really used — set the scenes here: {'; '.join(settings)}.")
        trades = _clean_lines(brief.get("industries"), 3, width=60)
        if trades:
            out.append(f"Who uses it — cast and setting should look like: {'; '.join(trades)}.")
        works_with = _clean_lines(brief.get("compatible_with"), 3, width=60)
        if works_with:
            out.append(f"Shown working alongside: {'; '.join(works_with)}.")

    out.append(
        "Every one of these facts came from the product database. Do not add "
        "features, claims or numbers that are not listed here."
    )
    return out


def build_default_prompt(
    narration_language: str, script: str, product_briefs: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """A starting instruction for Seedance when the admin didn't write their own.
    Scene composition, shots and camera work are left to Seedance on purpose —
    the only hard constraints are product fidelity and the narration line."""
    language_name = config.NARRATION_LANGUAGES.get(
        config.valid_language(narration_language), "Hindi"
    )
    lines = [
        f"Create a {config.VIDEO_DURATION_SECONDS}-second vertical product reel "
        "from the attached reference photograph. THE PRODUCT MUST NOT BE "
        "REDESIGNED OR REINTERPRETED: whatever is in the photograph — an "
        "object, a screen, an interface — keeps its exact form, layout, "
        "proportions, colours and branding in every shot. Do not restyle it, "
        "do not substitute a similar-looking product, do not let it morph as "
        "the camera moves. The same identical thing throughout.",
        # The 2026-08-13 outputs were ruined by generated lettering: "STOP
        # LOSING LEEDS", "AI Powered CRR", "Woycomers" for WooCommerce, whole
        # dashboards of gibberish — and an INVENTED brand and domain
        # ("DashProAI", "dashproai.com") that does not exist. Video models
        # approximate glyphs; they cannot spell. The app burns its own text on
        # afterwards with ffmpeg (compositing.py / the On-screen text editor),
        # which is always sharp and correctly spelled at zero cost — so the
        # model is told to produce none at all.
        "RENDER NO TEXT WHATSOEVER. No captions, titles, subtitles, headlines, "
        "labels, buttons, menus, metrics, watermarks, logos, brand names or web "
        "addresses may be drawn by you anywhere in the frame. Never invent a "
        "brand, product name or domain. Any lettering that already exists in "
        "the photograph must be reproduced exactly as photographed and stay "
        "sharp; if it cannot be rendered both sharp and character-accurate, "
        "compose the shot so it is out of frame, angled away, or thrown out of "
        "focus — an unreadable surface is correct, invented words are not. "
        "Where a screen or interface appears, show it only as it is in the "
        "photograph; do not populate it with generated UI text or numbers.",
        "Carry the story with real filmed moments — people, hands, workplaces, "
        "light and motion — rather than with words on screen. Use clean, "
        "well-lit scenes and smooth, natural camera work; choose the shots, "
        "transitions and pacing yourself, and do not repeat a shot.",
    ]
    for brief in product_briefs or []:
        lines.extend(_product_lines(brief))
    script = (script or "").strip()
    if script:
        # The voiceover is NOT produced here — a TTS model reads it afterwards
        # and it is muxed on (see _synthesize_narration). The script is still
        # given to Seedance so the visuals are cut to its beats, together with
        # an explicit ban on anyone speaking to camera: a talking head would
        # lip-sync against a voice that isn't there yet.
        article = "An" if language_name[:1].upper() in "AEIOU" else "A"
        lines.append(
            f"{article} {language_name} voiceover will be added over this footage "
            f'afterwards, saying: "{script}" — pace and order the visuals to '
            "match those beats. Nobody speaks to camera and there is no "
            "dialogue, no lip-sync and no visible speaking; people may be shown "
            "working, reacting and using the product."
        )
    return " ".join(lines)


# ── Public entry points ───────────────────────────────────────────────────────

def enqueue_reel(reel_id: str) -> None:
    """Start (or restart) generation. Called ONLY from the explicit approve
    action — this is the moment real spend begins."""
    _EXECUTOR.submit(_safe, _process_reel, reel_id)


def enqueue_composite(reel_id: str) -> None:
    """Re-run ONLY the text-overlay compositing step (Addendum 8). Fast, local,
    ffmpeg-only — no OpenRouter call, no billing event. Triggered by any text
    overlay add/edit/delete."""
    _EXECUTOR.submit(_safe, _recomposite_reel, reel_id)


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:  # pragma: no cover - worker guard
        logger.exception("reels: worker task crashed")


# ── Reel-level processing (the whole unit of generation) ──────────────────────

def _process_reel(reel_id: str) -> None:
    reel = store.get_reel(reel_id)
    if not reel:
        return
    store.update_reel(reel_id, status="generating", final_video_url=None, error=None)

    photos = store.list_photos(reel_id)
    canonical_paths = [
        p for p in (canonical_path(reel_id, ph["seg_order"]) for ph in photos) if p.exists()
    ]
    if not canonical_paths:
        store.update_reel(reel_id, status="failed", error="No reference photos found.")
        return

    references = [u for u in (preprocess.to_data_uri(p) for p in canonical_paths) if u]
    if not references:
        store.update_reel(reel_id, status="failed", error="Could not encode reference photos.")
        return

    prompt = (reel.get("prompt") or "").strip()
    if not prompt:
        store.update_reel(reel_id, status="failed", error="No prompt to generate from.")
        return

    quality = config.valid_quality(reel.get("video_quality"))
    dims = config.QUALITY_OPTIONS[quality]
    generated = _generated_path(reel_id)

    drift_score: Optional[float] = None
    attempts = config.DRIFT_MAX_RETRIES + 1
    for attempt in range(attempts):
        try:
            # Pre-authorise this generation's own estimated cost, so the ceiling
            # caps spend instead of merely noticing it afterwards.
            _guard_spend(config.estimate_cost_inr())
        except KillSwitchEngaged as exc:
            store.update_reel(reel_id, status="halted", error=f"Halted: {exc}")
            return

        try:
            result = generate_video(
                prompt=prompt,
                reference_image_urls=references,
                seconds=config.VIDEO_DURATION_SECONDS,
                resolution=quality,
                # Silent footage on purpose — the narration is synthesised by a
                # real TTS model below and muxed on. Seedance's own voice
                # mispronounced words on the 2026-08-13 clips.
                generate_audio=False,
                # Start the video ON the real product photo — the hard identity
                # lock. See config.ANCHOR_FIRST_FRAME for why this is not
                # combinable with passing every photo as a loose reference.
                anchor_first_frame=config.ANCHOR_FIRST_FRAME,
                # Vary the seed per attempt so a drift retry actually re-rolls the
                # clip instead of deterministically reproducing the same failure.
                seed=1000 + attempt,
            )
        except OpenRouterError as exc:
            logger.warning("reels: %s generation failed: %s", reel_id, exc)
            if attempt + 1 >= attempts:
                store.update_reel(reel_id, status="failed", error=f"Generation failed: {exc}")
                return
            continue

        store.record_billing_event(reel_id, None, "video", config.VIDEO_MODEL, _to_inr(result.cost_usd))
        if result.video_bytes:
            generated.write_bytes(result.video_bytes)
        if not generated.exists():
            store.update_reel(reel_id, status="failed", error="No video returned by the model.")
            return

        store.update_reel(reel_id, status="drift_check")
        score = drift.score_reel(canonical_paths, generated)
        drift_score = score if drift_score is None else max(drift_score, score or 0.0)
        store.update_reel(reel_id, drift_score=drift_score)
        if drift.passes(score) or attempt + 1 >= attempts:
            break

    # Narration: a real TTS model reads the script verbatim. Runs AFTER the
    # drift gate so a reel that already failed fidelity never pays for a voice.
    narration = _synthesize_narration(reel_id, reel.get("script"))

    store.recompute_reel_cost(reel_id)

    store.update_reel(reel_id, status="assembling")
    try:
        pre = pre_overlay_path(reel_id)
        assembly.normalise_video(
            generated, pre, dims["width"], dims["height"], audio_path=narration,
        )
        store.update_reel(reel_id, pre_overlay_url=config.public_url(pre))
    except assembly.AssemblyError as exc:
        logger.warning("reels: normalise failed for %s: %s", reel_id, exc)
        store.update_reel(reel_id, status="failed", error=f"Assembly failed: {exc}")
        return

    final_url = _composite_final(reel_id)
    status = "ready" if drift.passes(drift_score) else "needs_review"
    store.update_reel(reel_id, status=status, final_video_url=final_url, error=None)


def _narration_path(reel_id: str) -> Path:
    return reel_root(reel_id) / "narration.mp3"


def _synthesize_narration(reel_id: str, script: Optional[str]) -> Optional[Path]:
    """Read the reel's script aloud with a TTS model and return the audio file.

    Returns None (silent reel) rather than failing the whole thing if there is
    no script or the TTS call fails: the expensive part — the video — is
    already generated and paid for at this point, so losing the voiceover must
    never also lose the footage. The failure is recorded on the reel so it is
    visible rather than silently silent.
    """
    script = (script or "").strip()
    if not script:
        return None
    try:
        _guard_spend(
            round((len(script) / 1000.0) * config.TTS_USD_PER_1K_CHARS * config.USD_TO_INR, 4)
        )
    except KillSwitchEngaged as exc:
        logger.warning("reels: %s narration skipped — %s", reel_id, exc)
        return None
    try:
        tts = synthesize_speech(script)
    except OpenRouterError as exc:
        logger.warning("reels: %s narration failed: %s", reel_id, exc)
        store.update_reel(reel_id, error=f"Video generated, but narration failed: {exc}")
        return None
    if not tts.audio_bytes:
        return None
    path = _narration_path(reel_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(tts.audio_bytes)
    if tts.cost_usd:
        store.record_billing_event(
            reel_id, None, "tts", tts.model_used, _to_inr(tts.cost_usd)
        )
    return path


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


def _recomposite_reel(reel_id: str) -> None:
    """Overlay-edit entry point: re-composite text only, then restore the reel's
    prior status. No new generation is triggered; no OpenRouter call is made."""
    reel = store.get_reel(reel_id)
    if not reel or not reel.get("pre_overlay_url"):
        return  # nothing assembled yet — overlays apply once footage exists
    prior = reel.get("status")
    store.update_reel(reel_id, status="compositing")
    final_url = _composite_final(reel_id)
    restore = prior if prior in {"ready", "needs_review"} else "ready"
    store.update_reel(reel_id, status=restore, final_video_url=final_url, error=None)


def _to_inr(cost_usd: float) -> float:
    return round(cost_usd * config.USD_TO_INR, 4)
