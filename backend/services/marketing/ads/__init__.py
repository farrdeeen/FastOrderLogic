"""
services/marketing/ads
──────────────────────
Ad platform adapters behind one factory.

Secrets are decrypted here rather than by the caller, so a token that can spend
money never travels further than the adapter that needs it — same rule as
services/marketing/channels.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from .. import connections
from .base import AdAdapter, AdsError

logger = logging.getLogger(__name__)


def adapter_for(platform: str, connection: dict) -> AdAdapter:
    """Build the adapter for a platform, with its decrypted credentials."""
    key = str(platform or "").lower().strip()
    secret = connections.secret_for(connection["id"])

    if key == "meta":
        from .meta_ads import MetaAdsAdapter

        return MetaAdsAdapter(connection, secret)
    if key == "google":
        from .google_ads import GoogleAdsAdapter

        return GoogleAdsAdapter(connection, secret)
    raise AdsError(f"No ad adapter for '{platform}'. Known: meta, google")


__all__ = ["adapter_for", "AdAdapter", "AdsError"]
