"""
services/marketing/channels/youtube.py
──────────────────────────────────────
Uploading a video to YouTube.

Unlike the Meta channels, YouTube will not fetch a URL for us — the bytes have to
be uploaded. We stream the file straight from the local media tree rather than
re-downloading our own public URL.

OAuth: Google access tokens expire in an hour, so the stored refresh token is
exchanged for a fresh access token on every publish. Nothing is cached across
calls; a publish happens rarely enough that the extra round trip is free, and
caching a token in a module global would not survive across gunicorn workers
anyway.

Uses the resumable upload endpoint, which is what Google recommends for anything
over a few MB and is the only one that reports a useful error for a rejected
video (quota, duplicate, claimed content) instead of a bare 400.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
TIMEOUT = int(os.getenv("MKT_YOUTUBE_TIMEOUT_SECONDS", "300"))

TITLE_LIMIT = 100
DESCRIPTION_LIMIT = 5000


class YouTubeError(RuntimeError):
    """An upload failed. Message is surfaced to the admin verbatim."""


def refresh_access_token(secret: dict) -> str:
    """Exchange the stored refresh token for a short-lived access token."""
    missing = [k for k in ("refresh_token", "client_id", "client_secret")
               if not (secret or {}).get(k)]
    if missing:
        raise YouTubeError(
            "This YouTube connection is missing " + ", ".join(missing)
            + ". Reconnect it in the Connections tab."
        )
    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                "client_id": secret["client_id"],
                "client_secret": secret["client_secret"],
                "refresh_token": secret["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=60,
        )
    except requests.RequestException as exc:
        raise YouTubeError(f"could not reach Google to refresh the token ({exc})") from exc

    body = {}
    try:
        body = resp.json()
    except ValueError:
        pass
    if resp.status_code >= 400:
        detail = body.get("error_description") or body.get("error") or resp.text[:200]
        # This is the failure mode worth naming: a revoked or expired refresh
        # token looks like a generic 400 and the admin has to reconnect.
        raise YouTubeError(
            f"Google refused the refresh token ({detail}). If access was revoked, "
            "reconnect YouTube in the Connections tab."
        )
    token = body.get("access_token")
    if not token:
        raise YouTubeError("Google returned no access token.")
    return str(token)


def _local_path_for(media_url: str) -> Path:
    """Map a /media/... URL back to the file on disk.

    Uploading from the local path avoids a pointless round trip through our own
    public URL, and works even when PUBLIC_BACKEND_URL is unset.
    """
    from services.marketing.images import MEDIA_ROOT

    path_part = urlparse(media_url).path or media_url
    marker = "/media/"
    if marker in path_part:
        relative = path_part.split(marker, 1)[1]
    else:
        relative = path_part.lstrip("/")
    candidate = (MEDIA_ROOT / relative).resolve()
    root = Path(MEDIA_ROOT).resolve()
    # Never let a crafted URL walk out of the media tree.
    if root not in candidate.parents and candidate != root:
        raise YouTubeError(f"refusing to upload from outside the media tree: {media_url}")
    if not candidate.is_file():
        raise YouTubeError(f"video file not found on disk: {candidate}")
    return candidate


def publish(
    *,
    connection: dict,
    secret: dict,
    caption: str,
    media_url: Optional[str],
    media_kind: str = "video",
    payload: Optional[dict] = None,
) -> Dict[str, Any]:
    """Upload one video. Returns {external_ref, permalink}."""
    if not media_url or media_kind != "video":
        raise YouTubeError(
            "YouTube needs a video. This post has "
            f"{media_kind or 'no'} media attached — send it to Instagram or "
            "Facebook instead, or attach a video creative."
        )

    path = _local_path_for(media_url)
    token = refresh_access_token(secret)

    text = (caption or "").strip()
    # A caption is one blob; YouTube wants a title and a description. Use the
    # first line as the title, which is how the caption reads anyway.
    first_line = text.split("\n", 1)[0].strip()
    title = (payload or {}).get("title") or first_line or "mTm"
    metadata = {
        "snippet": {
            "title": str(title)[:TITLE_LIMIT],
            "description": text[:DESCRIPTION_LIMIT],
            "categoryId": "22",  # People & Blogs — safe default for brand content
        },
        "status": {
            "privacyStatus": (payload or {}).get("privacy") or "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    size = path.stat().st_size
    try:
        init = requests.post(
            UPLOAD_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": "video/*",
            },
            params={"uploadType": "resumable", "part": "snippet,status"},
            json=metadata,
            timeout=60,
        )
    except requests.RequestException as exc:
        raise YouTubeError(f"could not start the upload ({exc})") from exc

    if init.status_code >= 400:
        raise YouTubeError(f"YouTube rejected the upload: {init.text[:300]}")
    session_url = init.headers.get("Location")
    if not session_url:
        raise YouTubeError("YouTube did not return an upload session URL.")

    try:
        with path.open("rb") as handle:
            upload = requests.put(
                session_url,
                headers={"Content-Length": str(size), "Content-Type": "video/*"},
                data=handle,
                timeout=TIMEOUT,
            )
    except requests.RequestException as exc:
        raise YouTubeError(f"the upload failed part-way ({exc})") from exc

    if upload.status_code >= 400:
        raise YouTubeError(f"YouTube rejected the video: {upload.text[:300]}")

    body = {}
    try:
        body = upload.json()
    except ValueError:
        pass
    video_id = body.get("id")
    if not video_id:
        raise YouTubeError(f"YouTube returned no video id: {str(body)[:200]}")

    return {
        "external_ref": str(video_id),
        "permalink": f"https://www.youtube.com/watch?v={video_id}",
        "platform": "youtube",
    }
