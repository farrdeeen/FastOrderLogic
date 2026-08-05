"""
services/marketing/channels/facebook.py
───────────────────────────────────────
Publishing to a Facebook Page.

Images and text are one call, no container. The endpoint depends on what is
attached —
  • image → POST /{page_id}/photos       with url + caption
  • video → POST /{page_id}/video_reels  (three phases, see _publish_reel)
  • none  → POST /{page_id}/feed         with message

Unlike Instagram, Facebook does accept a text-only post, so an empty media_url is
valid here rather than an error.

Video publishes as a REEL rather than through /{page_id}/videos. A plain video
post is a different surface with a different audience — Reels are what the store
asked for, and it is also where Meta puts the distribution. Reels are the one
thing here that is not a single call: Meta wants a session opened, the bytes
transferred, and the session finished, in that order.

Note the token: this must be a PAGE access token, not a user token. A user token
returns a permissions error that names the page, which is confusing enough that
it is worth saying here — if publishing fails with "(#200) Permissions error",
the stored token is almost certainly the user one.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

import requests

from . import meta_graph
from .meta_graph import GraphError

logger = logging.getLogger(__name__)

MESSAGE_LIMIT = 63206  # Facebook's documented post length cap
REEL_DESCRIPTION_LIMIT = 2200

# Reel bytes go to a different host from the rest of Graph, and it wants
# `Authorization: OAuth <token>` rather than the Bearer header meta_graph sends —
# which is why this one call does not go through meta_graph.call().
REEL_UPLOAD_BASE = os.getenv(
    "MKT_FB_REEL_UPLOAD_BASE", "https://rupload.facebook.com/video-upload"
)
REEL_UPLOAD_TIMEOUT = int(os.getenv("MKT_FB_REEL_TIMEOUT_SECONDS", "300"))


def _publish_reel(page_id: str, token: str, text: str, media_url: str) -> str:
    """Publish one Facebook Reel. Returns the video id.

    Three phases, all required and all in this order:
      1. start   → Meta allocates a video id and an upload session
      2. upload  → the bytes are transferred; we pass `file_url` so Meta fetches
                   them itself, the same hosted-transfer route Instagram uses,
                   which keeps generated creatives on one delivery path
      3. finish  → video_state=PUBLISHED makes it live
    """
    start = meta_graph.post(
        f"/{page_id}/video_reels",
        token=token,
        data={"upload_phase": "start"},
        context="facebook reel start",
    )
    video_id = str(start.get("video_id") or "")
    if not video_id:
        raise GraphError(
            f"Facebook did not open a Reel upload session: {str(start)[:200]}"
        )

    try:
        upload = requests.post(
            f"{REEL_UPLOAD_BASE.rstrip('/')}/{meta_graph.API_VERSION}/{video_id}",
            headers={
                "Authorization": f"OAuth {token}",
                "file_url": media_url,
            },
            timeout=REEL_UPLOAD_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GraphError(f"facebook reel upload: could not reach Meta ({exc})") from exc

    body: Any = {}
    try:
        body = upload.json()
    except ValueError:
        body = {}
    # rupload reports failure the same way Graph does — in the body, on a 200.
    meta_graph.raise_for_graph_error(body, "facebook reel upload")
    if upload.status_code >= 400:
        raise GraphError(
            f"facebook reel upload: HTTP {upload.status_code} — {upload.text[:300]}"
        )
    if isinstance(body, dict) and body.get("success") is False:
        raise GraphError(f"facebook reel upload: Meta reported failure {str(body)[:200]}")

    meta_graph.post(
        f"/{page_id}/video_reels",
        token=token,
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": text[:REEL_DESCRIPTION_LIMIT],
        },
        context="facebook reel publish",
    )
    return video_id


def publish(
    *,
    connection: dict,
    secret: dict,
    caption: str,
    media_url: Optional[str],
    media_kind: str = "image",
    payload: Optional[dict] = None,
) -> Dict[str, Any]:
    """Publish one post to the Page. Returns {external_ref, permalink}."""
    page_id = str(connection.get("account_ref") or "").strip()
    if not page_id:
        raise GraphError("This Facebook connection has no Page ID.")

    token = meta_graph.token_from(connection, secret)
    text = (caption or "")[:MESSAGE_LIMIT]

    if media_url and media_kind == "video":
        video_id = _publish_reel(page_id, token, text, media_url)
        return {
            "external_ref": video_id,
            "permalink": f"https://www.facebook.com/reel/{video_id}",
            "platform": "facebook",
            "surface": "reel",
        }

    if media_url:
        endpoint = f"/{page_id}/photos"
        data = {"url": media_url, "caption": text}
    else:
        if not text:
            raise GraphError("A Facebook post needs either text or an image.")
        endpoint = f"/{page_id}/feed"
        data = {"message": text}

    body = meta_graph.post(endpoint, token=token, data=data,
                           context="facebook publish")

    # /photos returns {id, post_id}; /videos returns {id}; /feed returns {id}.
    # post_id is the one that addresses the visible post, so prefer it.
    external_ref = str(body.get("post_id") or body.get("id") or "")
    if not external_ref:
        raise GraphError(f"Facebook returned no post id: {str(body)[:200]}")

    return {
        "external_ref": external_ref,
        "permalink": f"https://www.facebook.com/{external_ref}",
        "platform": "facebook",
    }
