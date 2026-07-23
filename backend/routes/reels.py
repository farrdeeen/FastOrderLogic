"""
routes/reels.py
───────────────
Super-admin API for the AI Product Intro Video (reel) feature. Every route here
is gated by require_super_admin — hiding the nav item is not access control, so
the server enforces it too (mirrors routes/knowledge.py).

Endpoints
    GET    /reels/config                          — budgets, thresholds, live flag
    GET    /reels/motion-templates                — the pre-approved motion library
    GET    /reels/models                          — live OpenRouter video catalogue
    POST   /reels                                 — upload photos + script → create reel
    GET    /reels                                 — list this user's reels
    GET    /reels/{id}                            — full reel + segments
    GET    /reels/{id}/status                     — overall + per-segment progress
    POST   /reels/{id}/segments/{sid}/regenerate  — re-run ONE segment only
"""

import json
import logging
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from auth.clerk_auth import require_super_admin
from services.reels import config, pipeline, preprocess, store
from services.reels.openrouter import OpenRouterError, list_video_models

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/reels",
    tags=["Reels"],
    dependencies=[Depends(require_super_admin)],
)


# ── Static config for the UI ──────────────────────────────────────────────────

@router.get("/config")
def reels_config(_=Depends(require_super_admin)):
    return {
        "resolution": config.VIDEO_RESOLUTION,
        "segment_seconds": config.SEGMENT_SECONDS,
        "min_photos": config.MIN_PHOTOS,
        "max_photos": config.MAX_PHOTOS,
        "budget_ceiling_inr": config.BUDGET_CEILING_INR,
        "budget_target_low_inr": config.BUDGET_TARGET_LOW_INR,
        "drift_threshold": config.DRIFT_THRESHOLD,
        "video_model": config.VIDEO_MODEL,
        "tts_model": config.TTS_MODEL,
    }


# ── Spend kill switch ─────────────────────────────────────────────────────────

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
def get_kill_switch(_=Depends(require_super_admin)):
    return _kill_switch_state()


@router.post("/kill-switch")
def set_kill_switch(body: KillSwitchUpdate, user=Depends(require_super_admin)):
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


# ── Text-overlay models + reusable styles (registered before /{reel_id}) ──────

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
def list_overlay_styles(_=Depends(require_super_admin)):
    return {"styles": store.list_styles()}


@router.post("/overlay-styles")
def create_overlay_style(body: StyleBody, _=Depends(require_super_admin)):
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


@router.get("/motion-templates")
def motion_templates(_=Depends(require_super_admin)):
    return {
        "default": config.DEFAULT_MOTION_TEMPLATE,
        "templates": [
            {"id": tid, "label": t["label"], "description": t["description"]}
            for tid, t in config.MOTION_TEMPLATES.items()
        ],
    }


@router.get("/models")
def video_models(_=Depends(require_super_admin)):
    """Proxy OpenRouter's video model catalogue so an operator can confirm the
    slug + live per-second pricing before arming generation (spec Section 2)."""
    try:
        return {"models": list_video_models()}
    except OpenRouterError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_list(raw: Optional[str], length: int) -> List[str]:
    """Parse a JSON array (or comma list) form field into exactly `length` items,
    padding with '' so callers can index safely."""
    items: List[str] = []
    if raw:
        raw = raw.strip()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                items = [str(x) if x is not None else "" for x in parsed]
        except (json.JSONDecodeError, ValueError):
            items = [part.strip() for part in raw.split(",")]
    items = items[:length]
    items += [""] * (length - len(items))
    return items


def _reel_response(reel_id: str) -> dict:
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    segments = store.list_segments(reel_id)
    return {"reel": _reel_public(reel), "segments": [_segment_public(s) for s in segments]}


def _reel_public(reel: dict) -> dict:
    return {
        "id": reel["id"],
        "title": reel.get("title"),
        "status": reel.get("status"),
        "pre_overlay_url": reel.get("pre_overlay_url"),
        "final_video_url": reel.get("final_video_url"),
        "total_cost": float(reel.get("total_cost") or 0),
        "budget_ceiling": float(reel["budget_ceiling"]) if reel.get("budget_ceiling") is not None else None,
        "over_budget": bool(reel.get("over_budget")),
        "error": reel.get("error"),
        "created_at": reel.get("created_at").isoformat() if reel.get("created_at") else None,
    }


def _segment_public(seg: dict) -> dict:
    return {
        "id": seg["id"],
        "order": seg["seg_order"],
        "status": seg.get("status"),
        "prompt_template": seg.get("prompt_template"),
        "prompt_flavor": seg.get("prompt_flavor"),
        "script_line": seg.get("script_line"),
        "source_photo_url": seg.get("source_photo_url"),
        "generated_video_url": seg.get("generated_video_url"),
        "muxed_video_url": seg.get("muxed_video_url"),
        "drift_score": float(seg["drift_score"]) if seg.get("drift_score") is not None else None,
        "cost": float(seg.get("cost") or 0),
        "retry_count": seg.get("retry_count") or 0,
        "error": seg.get("error"),
    }


async def _save_canonical(reel_id: str, order: int, upload: UploadFile) -> dict:
    """Validate one upload, store the raw file, and produce its canonical version.
    Returns {raw_photo_url, source_photo_url}."""
    if upload.content_type not in config.ALLOWED_PHOTO_TYPES:
        raise HTTPException(status_code=400, detail=f"Unsupported image type: {upload.content_type}")
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty image upload")
    if len(data) > config.MAX_PHOTO_BYTES:
        raise HTTPException(status_code=400, detail="Image too large")

    suffix = Path(upload.filename or "photo.jpg").suffix.lower() or ".jpg"
    raw = pipeline.raw_path(reel_id, order, suffix)
    raw.write_bytes(data)
    canonical = pipeline.canonical_path(reel_id, order)
    try:
        preprocess.make_canonical(data, canonical)
    except Exception as exc:
        logger.warning("reels: preprocessing failed for %s seg %s: %s", reel_id, order, exc)
        raise HTTPException(status_code=400, detail="Could not process image")
    return {
        "raw_photo_url": config.public_url(raw),
        "source_photo_url": config.public_url(canonical),
    }


# ── Create a reel ─────────────────────────────────────────────────────────────

@router.post("")
@router.post("/")
async def create_reel(
    photos: List[UploadFile] = File(...),
    script: str = Form(""),
    title: str = Form(""),
    templates: str = Form(""),      # JSON array of motion-template ids, per photo
    flavors: str = Form(""),        # JSON array of flavour text, per photo
    script_lines: str = Form(""),   # JSON array of Hindi VO lines, per photo
    user=Depends(require_super_admin),
):
    n = len(photos)
    if n < config.MIN_PHOTOS or n > config.MAX_PHOTOS:
        raise HTTPException(
            status_code=400,
            detail=f"Upload between {config.MIN_PHOTOS} and {config.MAX_PHOTOS} product photos (got {n}).",
        )

    tmpls = _parse_list(templates, n)
    flavs = _parse_list(flavors, n)
    lines = _parse_list(script_lines, n)

    user_id = user.get("sub") if isinstance(user, dict) else None
    reel_id = store.create_reel(
        user_id=user_id,
        title=(title or "").strip() or None,
        script=(script or "").strip() or None,
        budget_ceiling=config.BUDGET_CEILING_INR,
    )

    # Preprocess every photo → canonical, then create the segment rows.
    for order, upload in enumerate(photos):
        urls = await _save_canonical(reel_id, order, upload)
        store.create_segment(
            reel_id,
            order,
            raw_photo_url=urls["raw_photo_url"],
            source_photo_url=urls["source_photo_url"],
            prompt_template=pipeline.valid_template(tmpls[order] or None),
            prompt_flavor=(flavs[order] or "").strip() or None,
            script_line=(lines[order] or "").strip() or None,
            duration_seconds=config.SEGMENT_SECONDS,
            status="pending",
        )

    pipeline.enqueue_reel(reel_id)
    return _reel_response(reel_id)


# ── Read ──────────────────────────────────────────────────────────────────────

@router.get("")
@router.get("/")
def list_my_reels(user=Depends(require_super_admin)):
    user_id = user.get("sub") if isinstance(user, dict) else None
    reels = store.list_reels(user_id=user_id, limit=50)
    return {"reels": [_reel_public(r) for r in reels]}


@router.get("/{reel_id}")
def get_reel(reel_id: str, _=Depends(require_super_admin)):
    return _reel_response(reel_id)


@router.get("/{reel_id}/status")
def reel_status(reel_id: str, _=Depends(require_super_admin)):
    reel = store.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    segments = store.list_segments(reel_id)
    ready = sum(1 for s in segments if s["status"] == "ready")
    return {
        "status": reel.get("status"),
        "final_video_url": reel.get("final_video_url"),
        "total_cost": float(reel.get("total_cost") or 0),
        "over_budget": bool(reel.get("over_budget")),
        "error": reel.get("error"),
        "segments_total": len(segments),
        "segments_ready": ready,
        "segments": [
            {
                "id": s["id"],
                "order": s["seg_order"],
                "status": s.get("status"),
                "drift_score": float(s["drift_score"]) if s.get("drift_score") is not None else None,
                "retry_count": s.get("retry_count") or 0,
                "error": s.get("error"),
            }
            for s in segments
        ],
    }


# ── Regenerate exactly one segment (follow-up edit) ───────────────────────────

@router.post("/{reel_id}/segments/{segment_id}/regenerate")
async def regenerate_segment(
    reel_id: str,
    segment_id: str,
    template: str = Form(""),
    flavor: str = Form(""),
    script_line: str = Form(""),
    photo: Optional[UploadFile] = File(None),
    _=Depends(require_super_admin),
):
    seg = store.get_segment(segment_id)
    if not seg or seg["reel_id"] != reel_id:
        raise HTTPException(status_code=404, detail="Segment not found")

    updates: dict = {"status": "pending", "error": None}
    if template:
        updates["prompt_template"] = pipeline.valid_template(template)
    if flavor is not None and flavor != "":
        updates["prompt_flavor"] = flavor.strip() or None
    if script_line is not None and script_line != "":
        updates["script_line"] = script_line.strip() or None
    if photo is not None:
        urls = await _save_canonical(reel_id, seg["seg_order"], photo)
        updates["raw_photo_url"] = urls["raw_photo_url"]
        updates["source_photo_url"] = urls["source_photo_url"]

    store.update_segment(segment_id, **updates)
    pipeline.enqueue_segment_regen(segment_id)
    return _reel_response(reel_id)


# ── Editable on-screen text overlays (Addendum 8) ─────────────────────────────
# Every mutation here triggers ONLY the ffmpeg compositing step — never a segment
# regeneration, never an OpenRouter call, never a billing event. (The overlay
# models + /overlay-styles routes are defined higher up so the literal
# /overlay-styles path is registered before the /{reel_id} catch-all.)

@router.get("/{reel_id}/text-overlays")
def list_text_overlays(reel_id: str, _=Depends(require_super_admin)):
    if not store.get_reel(reel_id):
        raise HTTPException(status_code=404, detail="Reel not found")
    overlays = store.list_overlays(reel_id, only_active=True)
    return {"overlays": [_overlay_public(o) for o in overlays]}


@router.post("/{reel_id}/text-overlays")
def add_text_overlay(reel_id: str, body: OverlayBody, _=Depends(require_super_admin)):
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
def edit_text_overlay(reel_id: str, overlay_id: str, body: OverlayPatch, _=Depends(require_super_admin)):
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
def delete_text_overlay(reel_id: str, overlay_id: str, _=Depends(require_super_admin)):
    o = store.get_overlay(overlay_id)
    if not o or o["reel_id"] != reel_id:
        raise HTTPException(status_code=404, detail="Overlay not found")
    # Soft-delete so it is recoverable/undoable (Addendum 8.2).
    store.update_overlay(overlay_id, status="archived")
    pipeline.enqueue_composite(reel_id)
    return {"success": True, "id": overlay_id}
