"""
routes/reels.py
───────────────
Super-admin API for the AI Product Reels feature. Every route here is gated by
require_marketing — hiding the nav item is not access control, so the server
enforces it too (mirrors routes/knowledge.py).

Creating a reel never spends money: it only preprocesses reference photos and
drafts a prompt. Generation — the one billable step — starts only from the
explicit `POST /reels/{id}/approve`, after the admin has read (and, if they
chose, edited) the exact instruction Seedance will be given.

Endpoints
    GET    /reels/config             — durations, quality/language options, ceilings
    GET    /reels/models             — live OpenRouter video catalogue
    POST   /reels                    — upload photos / pick products → draft a reel
    PATCH  /reels/{id}                — edit the prompt/narration/language/quality
                                        (pre-spend only; resets to pending_approval)
    POST   /reels/{id}/approve       — the spend trigger: starts generation
    POST   /reels/{id}/reject        — decline a draft, no spend
    GET    /reels                    — list this user's reels
    GET    /reels/{id}                — full reel + its reference photos
    GET    /reels/{id}/status        — status/cost/drift for polling
"""

import json
import logging
from pathlib import Path
from typing import List, Optional

import requests
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from auth.clerk_auth import require_marketing
from services.reels import config, pipeline, preprocess, store
from services.reels.openrouter import OpenRouterError, list_video_models

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/reels",
    tags=["Reels"],
    dependencies=[Depends(require_marketing)],
)

# Statuses in which the reel is not actively being generated — safe to edit or
# re-approve. Anything else (generating/drift_check/assembling/compositing) is
# mid-flight and must not be touched.
_EDITABLE_STATUSES = {"pending_approval", "needs_review", "failed", "rejected", "ready"}
# "ready" is approvable too — a re-roll of an already-successful reel (same or
# edited prompt) is a legitimate ask, and the visible "~₹X" cost on the button
# is the real spend gate here, not the status.
_APPROVABLE_STATUSES = {"pending_approval", "needs_review", "failed", "ready"}


# ── Static config for the UI ──────────────────────────────────────────────────

@router.get("/config")
def reels_config(_=Depends(require_marketing)):
    return {
        "duration_seconds": config.VIDEO_DURATION_SECONDS,
        "aspect_ratio": config.VIDEO_ASPECT_RATIO,
        "min_photos": config.MIN_PHOTOS,
        "max_photos": config.MAX_PHOTOS,
        "quality_options": [
            {"id": qid, "label": q["label"]} for qid, q in config.QUALITY_OPTIONS.items()
        ],
        "default_quality": config.DEFAULT_VIDEO_QUALITY,
        "language_options": [
            {"id": lid, "label": label} for lid, label in config.NARRATION_LANGUAGES.items()
        ],
        "default_language": config.DEFAULT_NARRATION_LANGUAGE,
        "estimated_cost_inr": config.estimate_cost_inr(),
        "budget_ceiling_inr": config.BUDGET_CEILING_INR,
        "drift_threshold": config.DRIFT_THRESHOLD,
        "video_model": config.VIDEO_MODEL,
    }


# ── Spend kill switch (unchanged) ──────────────────────────────────────────────

class KillSwitchUpdate(BaseModel):
    kill_switch: Optional[bool] = None
    kill_reason: Optional[str] = None
    spend_ceiling_inr: Optional[float] = None


def _kill_switch_state() -> dict:
    s = store.get_settings()
    return {
        "kill_switch": bool(s.get("kill_switch")),
        "kill_reason": s.get("kill_reason"),
        "spend_ceiling_inr": float(s["spend_ceiling_inr"]) if s.get("spend_ceiling_inr") is not None else None,
        "total_spend_inr": store.total_spend_inr(),
        "billing_event_count": store.billing_event_count(),
    }


@router.get("/kill-switch")
def get_kill_switch(_=Depends(require_marketing)):
    return _kill_switch_state()


@router.post("/kill-switch")
def set_kill_switch(body: KillSwitchUpdate, user=Depends(require_marketing)):
    """Manually flip the spend kill switch or change the ceiling. Turning it OFF
    resumes generation; new reels re-check the ceiling on their next billable
    call and auto-trip again if spend is still over it."""
    updated_by = user.get("sub") if isinstance(user, dict) else None
    store.update_settings(
        kill_switch=body.kill_switch,
        kill_reason=body.kill_reason,
        spend_ceiling_inr=body.spend_ceiling_inr,
        updated_by=updated_by,
    )
    return _kill_switch_state()


# ── Text-overlay models + reusable styles (unchanged; registered before /{reel_id}) ──

_VALID_POSITIONS = {
    "top-left", "top-center", "top-right", "center",
    "bottom-left", "bottom-center", "bottom-right",
}


class OverlayBody(BaseModel):
    text_content: str
    style_id: Optional[str] = None
    start_time_ms: int = 0
    end_time_ms: int = 0
    position: str = "bottom-center"
    z_order: int = 0


class OverlayPatch(BaseModel):
    text_content: Optional[str] = None
    style_id: Optional[str] = None
    start_time_ms: Optional[int] = None
    end_time_ms: Optional[int] = None
    position: Optional[str] = None
    z_order: Optional[int] = None
    status: Optional[str] = None


class StyleBody(BaseModel):
    name: str
    font_family: Optional[str] = None
    font_size: int = 48
    color: str = "white"
    background_color: Optional[str] = None
    animation: Optional[str] = None


def _overlay_public(o: dict) -> dict:
    return {
        "id": o["id"],
        "reel_id": o["reel_id"],
        "text_content": o.get("text_content"),
        "style_id": o.get("style_id"),
        "start_time_ms": o.get("start_time_ms") or 0,
        "end_time_ms": o.get("end_time_ms") or 0,
        "position": o.get("position"),
        "z_order": o.get("z_order") or 0,
        "status": o.get("status"),
    }


@router.get("/overlay-styles")
def list_overlay_styles(_=Depends(require_marketing)):
    return {"styles": store.list_styles()}


@router.post("/overlay-styles")
def create_overlay_style(body: StyleBody, _=Depends(require_marketing)):
    style_id = store.create_style(
        name=body.name.strip()[:80] or "Style",
        font_family=body.font_family,
        font_size=max(8, min(200, body.font_size)),
        color=body.color,
        background_color=body.background_color,
        animation=body.animation,
        is_active=1,
    )
    return {"id": style_id, "styles": store.list_styles()}


@router.get("/models")
def video_models(_=Depends(require_marketing)):
    """Proxy OpenRouter's video model catalogue so an operator can confirm the
    slug + live per-second pricing before arming generation."""
    try:
        return {"models": list_video_models()}
    except OpenRouterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _reel_response(reel_id: str) -> dict:
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    photos = store.list_photos(reel_id)
    return {"reel": _reel_public(reel), "photos": [_photo_public(p) for p in photos]}


def _reel_public(reel: dict) -> dict:
    product_ids = []
    if reel.get("product_ids"):
        try:
            product_ids = json.loads(reel["product_ids"])
        except (TypeError, ValueError):
            product_ids = []
    return {
        "id": reel["id"],
        "title": reel.get("title"),
        "script": reel.get("script"),
        "prompt": reel.get("prompt"),
        "narration_language": reel.get("narration_language"),
        "video_quality": reel.get("video_quality"),
        "product_ids": product_ids,
        "status": reel.get("status"),
        "editable": reel.get("status") in _EDITABLE_STATUSES,
        "approvable": reel.get("status") in _APPROVABLE_STATUSES,
        "pre_overlay_url": reel.get("pre_overlay_url"),
        "final_video_url": reel.get("final_video_url"),
        "drift_score": float(reel["drift_score"]) if reel.get("drift_score") is not None else None,
        "total_cost": float(reel.get("total_cost") or 0),
        "budget_ceiling": float(reel["budget_ceiling"]) if reel.get("budget_ceiling") is not None else None,
        "over_budget": bool(reel.get("over_budget")),
        "error": reel.get("error"),
        "created_at": reel.get("created_at").isoformat() if reel.get("created_at") else None,
    }


def _photo_public(photo: dict) -> dict:
    return {
        "id": photo["id"],
        "order": photo["seg_order"],
        "raw_photo_url": photo.get("raw_photo_url"),
        "source_photo_url": photo.get("source_photo_url"),
    }


def _canonicalize(reel_id: str, order: int, data: bytes) -> dict:
    """Preprocess one photo's raw bytes into its canonical framing and register
    both files. Shared by uploaded screenshots and pulled catalogue photos."""
    if not data:
        raise HTTPException(status_code=400, detail="Empty image")
    if len(data) > config.MAX_PHOTO_BYTES:
        raise HTTPException(status_code=400, detail="Image too large")
    raw = pipeline.raw_path(reel_id, order, ".jpg")
    raw.write_bytes(data)
    canonical = pipeline.canonical_path(reel_id, order)
    try:
        preprocess.make_canonical(data, canonical)
    except Exception as exc:
        logger.warning("reels: preprocessing failed for %s photo %s: %s", reel_id, order, exc)
        raise HTTPException(status_code=400, detail="Could not process image")
    return {
        "raw_photo_url": config.public_url(raw),
        "source_photo_url": config.public_url(canonical),
    }


async def _resolve_product_photos(product_ids: List[int]) -> tuple:
    """Pull each selected catalogue product's own photos (like ContentTab's
    creative rendering) so the reel is anchored to the store's real product
    images. Returns (photo_bytes_list, product_briefs_for_the_prompt)."""
    from services.marketing import products as mkt_products

    records = mkt_products.detail(product_ids)
    photo_bytes: List[bytes] = []
    for record in records:
        for url in (record.get("images") or [])[: mkt_products.MAX_REFERENCE_IMAGES]:
            try:
                resp = requests.get(url, timeout=config.HTTP_TIMEOUT_SECONDS)
                if resp.status_code < 400 and resp.content:
                    photo_bytes.append(resp.content)
            except requests.RequestException as exc:
                logger.warning("reels: could not fetch product photo %s: %s", url, exc)
    return photo_bytes, records


# ── Create a reel (draft only — no spend) ──────────────────────────────────────

@router.post("")
@router.post("/")
async def create_reel(
    title: str = Form(""),
    script: str = Form(...),  # the narration line Seedance will speak
    narration_language: str = Form(config.DEFAULT_NARRATION_LANGUAGE),
    video_quality: str = Form(config.DEFAULT_VIDEO_QUALITY),
    product_ids: str = Form(""),   # JSON array of catalogue product ids
    prompt: str = Form(""),        # optional override; blank = server drafts one
    photos: List[UploadFile] = File(default=[]),
    user=Depends(require_marketing),
):
    script = script.strip()
    if not script:
        raise HTTPException(status_code=400, detail="Add the narration line the video should speak.")

    try:
        parsed_product_ids = [int(x) for x in json.loads(product_ids or "[]")]
    except (json.JSONDecodeError, ValueError, TypeError):
        raise HTTPException(status_code=400, detail="product_ids must be a JSON array of ids")

    language = config.valid_language(narration_language)
    quality = config.valid_quality(video_quality)

    product_photo_bytes: List[bytes] = []
    product_briefs: List[dict] = []
    if parsed_product_ids:
        product_photo_bytes, product_briefs = await _resolve_product_photos(parsed_product_ids)

    upload_bytes: List[bytes] = []
    for upload in photos:
        if upload.content_type not in config.ALLOWED_PHOTO_TYPES:
            raise HTTPException(status_code=400, detail=f"Unsupported image type: {upload.content_type}")
        data = await upload.read()
        if data:
            upload_bytes.append(data)

    all_photos = product_photo_bytes + upload_bytes
    if len(all_photos) < config.MIN_PHOTOS:
        raise HTTPException(
            status_code=400,
            detail=f"Need at least {config.MIN_PHOTOS} reference photo(s) — pick a product and/or "
                   f"upload screenshots ({len(all_photos)} available).",
        )
    if len(all_photos) > config.MAX_PHOTOS:
        all_photos = all_photos[: config.MAX_PHOTOS]

    final_prompt = prompt.strip() or pipeline.build_default_prompt(language, script, product_briefs)

    user_id = user.get("sub") if isinstance(user, dict) else None
    reel_id = store.create_reel(
        user_id=user_id,
        title=title.strip() or None,
        script=script,
        prompt=final_prompt,
        narration_language=language,
        video_quality=quality,
        product_ids=json.dumps(parsed_product_ids) if parsed_product_ids else None,
        budget_ceiling=config.BUDGET_CEILING_INR,
    )

    for order, data in enumerate(all_photos):
        urls = _canonicalize(reel_id, order, data)
        store.create_photo(reel_id, order, urls["raw_photo_url"], urls["source_photo_url"])

    return _reel_response(reel_id)


# ── Edit the draft (pre-spend only) ────────────────────────────────────────────

class ReelPatch(BaseModel):
    title: Optional[str] = None
    script: Optional[str] = None
    prompt: Optional[str] = None
    narration_language: Optional[str] = None
    video_quality: Optional[str] = None


@router.patch("/{reel_id}")
def patch_reel(reel_id: str, body: ReelPatch, _=Depends(require_marketing)):
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.get("status") not in _EDITABLE_STATUSES:
        raise HTTPException(status_code=400, detail="This reel is generating and can't be edited right now.")

    updates: dict = {}
    if body.title is not None:
        updates["title"] = body.title.strip() or None
    if body.script is not None:
        script = body.script.strip()
        if not script:
            raise HTTPException(status_code=400, detail="Narration can't be empty.")
        updates["script"] = script
    if body.prompt is not None:
        prompt = body.prompt.strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt can't be empty.")
        updates["prompt"] = prompt
    if body.narration_language is not None:
        updates["narration_language"] = config.valid_language(body.narration_language)
    if body.video_quality is not None:
        updates["video_quality"] = config.valid_quality(body.video_quality)

    if updates:
        # Any change to what will be generated re-opens the approval gate — the
        # admin authorises spend on the version they last read, not a stale one.
        updates["status"] = "pending_approval"
        updates["error"] = None
        store.update_reel(reel_id, **updates)
    return _reel_response(reel_id)


# ── Approve (spend trigger) / reject ───────────────────────────────────────────

@router.post("/{reel_id}/approve")
def approve_reel(reel_id: str, _=Depends(require_marketing)):
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.get("status") not in _APPROVABLE_STATUSES:
        raise HTTPException(status_code=400, detail=f"Reel is already {reel.get('status')}.")
    store.update_reel(reel_id, status="pending", final_video_url=None, error=None)
    pipeline.enqueue_reel(reel_id)
    return _reel_response(reel_id)


class RejectBody(BaseModel):
    reason: Optional[str] = None


@router.post("/{reel_id}/reject")
def reject_reel(reel_id: str, body: RejectBody = RejectBody(), _=Depends(require_marketing)):
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    if reel.get("status") != "pending_approval":
        raise HTTPException(status_code=400, detail="Only a reel awaiting approval can be rejected.")
    store.update_reel(reel_id, status="rejected", error=body.reason or None)
    return _reel_response(reel_id)


# ── Read ──────────────────────────────────────────────────────────────────────

@router.get("")
@router.get("/")
def list_my_reels(user=Depends(require_marketing)):
    user_id = user.get("sub") if isinstance(user, dict) else None
    reels = store.list_reels(user_id=user_id, limit=50)
    return {"reels": [_reel_public(r) for r in reels]}


@router.get("/{reel_id}")
def get_reel(reel_id: str, _=Depends(require_marketing)):
    return _reel_response(reel_id)


@router.get("/{reel_id}/status")
def reel_status(reel_id: str, _=Depends(require_marketing)):
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    return {
        "status": reel.get("status"),
        "final_video_url": reel.get("final_video_url"),
        "total_cost": float(reel.get("total_cost") or 0),
        "over_budget": bool(reel.get("over_budget")),
        "drift_score": float(reel["drift_score"]) if reel.get("drift_score") is not None else None,
        "error": reel.get("error"),
    }


# ── Editable on-screen text overlays (unchanged) ───────────────────────────────
# Every mutation here triggers ONLY the ffmpeg compositing step — never a new
# generation, never an OpenRouter call, never a billing event.

@router.get("/{reel_id}/text-overlays")
def list_text_overlays(reel_id: str, _=Depends(require_marketing)):
    if not store.get_reel(reel_id):
        raise HTTPException(status_code=404, detail="Reel not found")
    overlays = store.list_overlays(reel_id, only_active=True)
    return {"overlays": [_overlay_public(o) for o in overlays]}


@router.post("/{reel_id}/text-overlays")
def add_text_overlay(reel_id: str, body: OverlayBody, _=Depends(require_marketing)):
    if not store.get_reel(reel_id):
        raise HTTPException(status_code=404, detail="Reel not found")
    text = (body.text_content or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Overlay text cannot be empty")
    position = body.position if body.position in _VALID_POSITIONS else "bottom-center"
    oid = store.create_overlay(
        reel_id,
        text_content=text[:400],
        style_id=body.style_id,
        start_time_ms=max(0, body.start_time_ms),
        end_time_ms=max(0, body.end_time_ms),
        position=position,
        z_order=body.z_order,
    )
    pipeline.enqueue_composite(reel_id)  # zero-cost re-composite
    return {"id": oid, "overlays": [_overlay_public(o) for o in store.list_overlays(reel_id)]}


@router.patch("/{reel_id}/text-overlays/{overlay_id}")
def edit_text_overlay(reel_id: str, overlay_id: str, body: OverlayPatch, _=Depends(require_marketing)):
    o = store.get_overlay(overlay_id)
    if not o or o["reel_id"] != reel_id:
        raise HTTPException(status_code=404, detail="Overlay not found")
    updates: dict = {}
    if body.text_content is not None:
        t = body.text_content.strip()
        if not t:
            raise HTTPException(status_code=400, detail="Overlay text cannot be empty")
        updates["text_content"] = t[:400]
    if body.style_id is not None:
        updates["style_id"] = body.style_id or None
    if body.start_time_ms is not None:
        updates["start_time_ms"] = max(0, body.start_time_ms)
    if body.end_time_ms is not None:
        updates["end_time_ms"] = max(0, body.end_time_ms)
    if body.position is not None:
        updates["position"] = body.position if body.position in _VALID_POSITIONS else "bottom-center"
    if body.z_order is not None:
        updates["z_order"] = body.z_order
    if body.status in {"active", "archived"}:
        updates["status"] = body.status
    store.update_overlay(overlay_id, **updates)
    pipeline.enqueue_composite(reel_id)
    return {"overlays": [_overlay_public(o) for o in store.list_overlays(reel_id)]}


@router.delete("/{reel_id}/text-overlays/{overlay_id}")
def delete_text_overlay(reel_id: str, overlay_id: str, _=Depends(require_marketing)):
    o = store.get_overlay(overlay_id)
    if not o or o["reel_id"] != reel_id:
        raise HTTPException(status_code=404, detail="Overlay not found")
    # Soft-delete so it is recoverable/undoable (Addendum 8.2).
    store.update_overlay(overlay_id, status="archived")
    pipeline.enqueue_composite(reel_id)
    return {"success": True, "id": overlay_id}
