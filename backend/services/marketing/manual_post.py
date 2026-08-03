"""
services/marketing/manual_post.py
─────────────────────────────────
Posting to Instagram and Facebook by hand, from the Compose tab.

This is the same publishing path the agents use — services/marketing/channels —
so anything that works here will work when the Social Media Manager does it, and
anything broken here is broken for the agents too. That is the point: it is a way
to prove a channel before handing it over.

One deliberate difference. **A manual post does NOT require the connection to be
Live.** "Live" means *agents may act on this account*; a person pressing Post has
already expressed that intent directly. Requiring it would make the tab useless
for exactly the pre-handover checking it exists for. The account must still be
connected and hold a working token.

Uploaded media lands in the same media tree as generated creatives and is served
by routes/media.py, because Instagram fetches the image from a URL rather than
accepting an upload — see the note in images.py.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import config, connections, store

logger = logging.getLogger(__name__)

try:
    from services.reels import config as reels_config

    MEDIA_ROOT = reels_config.MEDIA_ROOT
    public_url = reels_config.public_url
except Exception:  # pragma: no cover
    MEDIA_ROOT = Path(__file__).resolve().parents[2] / "media"

    def public_url(path) -> str:
        return "/media/" + str(Path(path).name)


UPLOADS_DIR = MEDIA_ROOT / "marketing" / "manual"

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
               "image/webp": ".webp"}
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov"}
MAX_BYTES = 100 * 1024 * 1024

# Which connection kind serves which platform, and what each one accepts.
PLATFORMS: Dict[str, Dict[str, Any]] = {
    "instagram": {
        "conn_kind": config.CONN_INSTAGRAM,
        "label": "Instagram",
        "requires_media": True,   # Instagram has no text-only post
        "accepts": ("image", "video"),
    },
    "facebook": {
        "conn_kind": config.CONN_FACEBOOK,
        "label": "Facebook",
        "requires_media": False,  # a text-only Page post is valid
        "accepts": ("image", "video", "none"),
    },
}


class ManualPostError(RuntimeError):
    """Something the person composing the post needs to fix."""


# ── media ─────────────────────────────────────────────────────────────────────


def save_upload(filename: str, content_type: str, data: bytes) -> Dict[str, Any]:
    """Store an uploaded file and return its public URL + kind."""
    if not data:
        raise ManualPostError("The uploaded file is empty.")
    if len(data) > MAX_BYTES:
        raise ManualPostError(
            f"That file is {len(data) / 1_048_576:.0f} MB; the limit is "
            f"{MAX_BYTES // 1_048_576} MB."
        )

    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in IMAGE_TYPES:
        kind, ext = "image", IMAGE_TYPES[ctype]
    elif ctype in VIDEO_TYPES:
        kind, ext = "video", VIDEO_TYPES[ctype]
    else:
        # Fall back to the extension — browsers send odd content types for .mov.
        suffix = Path(filename or "").suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            kind, ext = "image", suffix if suffix != ".jpeg" else ".jpg"
        elif suffix in {".mp4", ".mov"}:
            kind, ext = "video", suffix
        else:
            raise ManualPostError(
                f"Unsupported file type '{content_type or suffix or 'unknown'}'. "
                "Use JPG, PNG, WebP, MP4 or MOV."
            )

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    path = UPLOADS_DIR / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(data)
    logger.info("marketing: manual upload stored %s (%s, %s bytes)",
                path.name, kind, len(data))
    return {"url": public_url(path), "path": str(path), "kind": kind,
            "bytes": len(data)}


# ── targets ───────────────────────────────────────────────────────────────────


def available_targets() -> List[Dict[str, Any]]:
    """Every account a person could post to right now.

    Includes accounts that are NOT Live, flagged as such — the whole purpose of
    manual posting is to exercise a channel before agents are let near it.
    """
    out: List[Dict[str, Any]] = []
    for platform, spec in PLATFORMS.items():
        for conn in store.list_connections(spec["conn_kind"]):
            usable_now, why = connections.usable(conn["id"])
            out.append({
                "platform": platform,
                "platform_label": spec["label"],
                "connection_id": conn["id"],
                "label": conn.get("label"),
                "account_ref": conn.get("account_ref"),
                "status": conn.get("status"),
                "live_enabled": bool((conn.get("config") or {}).get("live_enabled")),
                "can_post": usable_now,
                "reason": why,
                "requires_media": spec["requires_media"],
            })
    return out


# ── publishing ────────────────────────────────────────────────────────────────


def publish(
    *,
    connection_ids: List[str],
    caption: str,
    media_url: Optional[str] = None,
    media_kind: str = "none",
    actor: str = "",
    extra: Optional[dict] = None,
) -> Dict[str, Any]:
    """Post to each selected account and record the attempt on the board.

    Every manual post becomes a mkt_work row like any other, so the Social tab
    shows it alongside the agents' posts and there is one history rather than
    two. It is created already DONE — the human is the approver.
    """
    if not connection_ids:
        raise ManualPostError("Pick at least one account to post to.")

    caption = (caption or "").strip()
    targets = []
    for connection_id in connection_ids:
        conn = store.get_connection(connection_id)
        if not conn:
            raise ManualPostError(f"Connection {connection_id} no longer exists.")
        platform = next(
            (p for p, s in PLATFORMS.items() if s["conn_kind"] == conn.get("kind")),
            None,
        )
        if not platform:
            raise ManualPostError(
                f"{conn.get('label')} is a {conn.get('kind')} account, which cannot "
                "be posted to from here."
            )
        spec = PLATFORMS[platform]

        # Deliberately NOT require_live — see the module docstring.
        ok, why = connections.usable(connection_id)
        if not ok:
            raise ManualPostError(why)
        if spec["requires_media"] and not media_url:
            raise ManualPostError(
                f"{spec['label']} posts must include a photo or video."
            )
        if media_kind != "none" and media_kind not in spec["accepts"]:
            raise ManualPostError(
                f"{spec['label']} does not accept {media_kind} here."
            )
        if not caption and not media_url:
            raise ManualPostError("Add a caption or a photo/video.")
        targets.append((platform, conn))

    work_id = store.create_work(
        kind=config.KIND_POST,
        agent=config.AGENT_SOCIAL,
        title=(caption or "Manual post")[:200],
        status=config.STATUS_RUNNING,
        payload={
            "platforms": [p for p, _ in targets],
            "caption": caption,
            "image_url": media_url if media_kind == "image" else None,
            "video_url": media_url if media_kind == "video" else None,
            "manual": True,
            "posted_by": actor,
            **(extra or {}),
        },
    )

    from .channels import publish_to

    results: Dict[str, Any] = {}
    for platform, conn in targets:
        try:
            outcome = publish_to(
                platform,
                connection=conn,
                caption=caption,
                media_url=media_url,
                media_kind=media_kind,
                payload=extra or {},
            )
            results[platform] = {"ok": True, "connection": conn.get("label"), **outcome}
            logger.info("marketing: manual post to %s ok (%s)",
                        platform, outcome.get("external_ref"))
        except Exception as exc:  # noqa: BLE001 — one platform must not stop the rest
            logger.warning("marketing: manual post to %s failed: %s", platform, exc)
            results[platform] = {"ok": False, "connection": conn.get("label"),
                                 "error": str(exc)[:500]}

    succeeded = [p for p, r in results.items() if r.get("ok")]
    failed = [p for p, r in results.items() if not r.get("ok")]

    if work_id:
        store.merge_payload(work_id, {"results": results})
        store.finish_work(
            work_id,
            status=config.STATUS_DONE if succeeded else config.STATUS_FAILED,
            error=None if not failed else "; ".join(
                f"{p}: {results[p].get('error')}" for p in failed
            ),
        )

    return {
        "work_id": work_id,
        "results": results,
        "succeeded": succeeded,
        "failed": failed,
        "all_ok": not failed,
    }
