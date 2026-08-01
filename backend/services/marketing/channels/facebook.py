"""
services/marketing/channels/facebook.py
───────────────────────────────────────
Publishing to a Facebook Page.

Simpler than Instagram: one call, no container. The endpoint depends on what is
attached —
  • image → POST /{page_id}/photos   with url + caption
  • video → POST /{page_id}/videos   with file_url + description
  • none  → POST /{page_id}/feed     with message

Unlike Instagram, Facebook does accept a text-only post, so an empty media_url is
valid here rather than an error.

Note the token: this must be a PAGE access token, not a user token. A user token
returns a permissions error that names the page, which is confusing enough that
it is worth saying here — if publishing fails with "(#200) Permissions error",
the stored token is almost certainly the user one.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from . import meta_graph
from .meta_graph import GraphError

logger = logging.getLogger(__name__)

MESSAGE_LIMIT = 63206  # Facebook's documented post length cap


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
        endpoint = f"/{page_id}/videos"
        data = {"file_url": media_url, "description": text}
    elif media_url:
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
