"""
services/marketing/channels/instagram.py
────────────────────────────────────────
Publishing to an Instagram Business account.

Instagram's publish flow is two steps and there is no way around it:
  1. POST /{ig_user_id}/media          → returns a creation_id (a "container")
  2. POST /{ig_user_id}/media_publish   → publishes that container

The container is built from a URL that Meta fetches server-side; you cannot
upload bytes. That is why generated creatives must live on a publicly reachable
path — see the note in services/marketing/images.py. A localhost or private URL
produces a container that never becomes ready, which surfaces here as a timeout
rather than a clear error, so we check the URL shape before spending a call.

Video containers are processed asynchronously, so step 2 must wait for
status_code=FINISHED. Images are usually ready immediately but are polled through
the same path for consistency.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from . import meta_graph
from .meta_graph import GraphError

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 2200
POLL_INTERVAL_SECONDS = 5
POLL_TIMEOUT_SECONDS = 300


def _assert_public(url: str) -> None:
    parsed = urlparse(url or "")
    if parsed.scheme not in {"http", "https"}:
        raise GraphError(f"media URL must be http(s), got {url!r}")
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise GraphError(
            f"Instagram fetches the image from the URL we give it, so {host} is "
            "unreachable to Meta. Set PUBLIC_BACKEND_URL (or "
            "CHAT_MEDIA_PUBLIC_BASE_URL) to the public origin."
        )


def _wait_for_container(ig_user_id: str, creation_id: str, token: str) -> None:
    """Poll a container until Meta has finished processing it."""
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    last = ""
    while time.monotonic() < deadline:
        body = meta_graph.get(
            f"/{creation_id}",
            token=token,
            params={"fields": "status_code,status"},
            context="instagram container status",
        )
        status = str(body.get("status_code") or "").upper()
        last = status or str(body.get("status") or "")
        if status == "FINISHED":
            return
        if status in {"ERROR", "EXPIRED"}:
            raise GraphError(
                f"Instagram rejected the media container ({status}): "
                f"{body.get('status') or 'no detail given'}"
            )
        time.sleep(POLL_INTERVAL_SECONDS)
    raise GraphError(
        f"Instagram did not finish processing the media in "
        f"{POLL_TIMEOUT_SECONDS}s (last status: {last or 'unknown'})"
    )


def publish(
    *,
    connection: dict,
    secret: dict,
    caption: str,
    media_url: Optional[str],
    media_kind: str = "image",
    payload: Optional[dict] = None,
) -> Dict[str, Any]:
    """Publish one post. Returns {external_ref, permalink}."""
    ig_user_id = str(connection.get("account_ref") or "").strip()
    if not ig_user_id:
        raise GraphError("This Instagram connection has no IG Business user ID.")
    if not media_url:
        raise GraphError(
            "Instagram posts must carry an image or video — there is no text-only "
            "post. Attach a creative first."
        )
    _assert_public(media_url)

    token = meta_graph.token_from(connection, secret)
    caption = (caption or "")[:CAPTION_LIMIT]

    fields: Dict[str, Any] = {"caption": caption}
    if media_kind == "video":
        # REELS is the only video container type still accepted for new posts.
        fields["media_type"] = "REELS"
        fields["video_url"] = media_url
    else:
        fields["image_url"] = media_url

    container = meta_graph.post(
        f"/{ig_user_id}/media", token=token, data=fields,
        context="instagram create container",
    )
    creation_id = container.get("id")
    if not creation_id:
        raise GraphError(f"Instagram returned no container id: {str(container)[:200]}")

    _wait_for_container(ig_user_id, str(creation_id), token)

    published = meta_graph.post(
        f"/{ig_user_id}/media_publish",
        token=token,
        data={"creation_id": creation_id},
        context="instagram publish",
    )
    media_id = published.get("id")
    if not media_id:
        raise GraphError(f"Instagram returned no media id: {str(published)[:200]}")

    permalink = ""
    try:
        info = meta_graph.get(f"/{media_id}", token=token,
                              params={"fields": "permalink"},
                              context="instagram permalink")
        permalink = str(info.get("permalink") or "")
    except GraphError:
        # The post is already live; a missing permalink is cosmetic and must not
        # turn a successful publish into a failure the worker would retry.
        logger.info("marketing: instagram permalink lookup failed for %s", media_id)

    return {"external_ref": str(media_id), "permalink": permalink,
            "platform": "instagram"}
