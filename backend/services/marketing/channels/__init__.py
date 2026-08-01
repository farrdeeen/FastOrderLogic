"""
services/marketing/channels
───────────────────────────
Publishing adapters, one module per platform, behind a single `publish_to()`.

Every adapter has the same signature and returns the same shape
({external_ref, permalink, platform, ...}), so services/marketing/executors.py
can fan a post out across platforms without knowing anything about any of them.

Secrets are fetched here rather than passed in by the executor, so a decrypted
token never travels further than the adapter that needs it.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

from .. import connections

logger = logging.getLogger(__name__)


class UnknownPlatform(RuntimeError):
    pass


def _adapters() -> Dict[str, Callable[..., Dict[str, Any]]]:
    # Imported lazily so one adapter's import-time problem (a missing optional
    # dependency, a bad env var) cannot take the whole package down.
    from . import facebook, instagram, whatsapp_marketing, youtube

    return {
        "instagram": instagram.publish,
        "facebook": facebook.publish,
        "youtube": youtube.publish,
        "whatsapp": whatsapp_marketing.publish,
    }


def publish_to(
    platform: str,
    *,
    connection: dict,
    caption: str,
    media_url: Optional[str],
    media_kind: str = "image",
    payload: Optional[dict] = None,
) -> Dict[str, Any]:
    """Publish to one platform. Raises on failure; the executor records it."""
    adapters = _adapters()
    publish = adapters.get(platform)
    if publish is None:
        raise UnknownPlatform(
            f"No adapter for '{platform}'. Known: {', '.join(sorted(adapters))}"
        )
    secret = connections.secret_for(connection["id"])
    return publish(
        connection=connection,
        secret=secret,
        caption=caption,
        media_url=media_url,
        media_kind=media_kind,
        payload=payload or {},
    )
