"""
services/marketing/channels/meta_graph.py
─────────────────────────────────────────
Shared Meta Graph API plumbing for Instagram, Facebook, WhatsApp marketing and
Meta Ads.

Conventions follow services/whatsapp_service.py, which has been talking to Graph
in production for a while: bearer token, versioned base URL, and Graph's habit of
returning HTTP 200 with an `error` object rather than a status code you can
branch on. That last one is why `raise_for_graph_error` exists and why every
call in this package goes through `call()` — a naïve `resp.raise_for_status()`
silently treats a rejected post as a success.

Unlike whatsapp_service this is synchronous (`requests`): it runs inside the
marketing worker's thread, not the async web path.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)

# Own variable, falling back to the WhatsApp one so existing installs are
# unchanged. They must be separable: bumping WHATSAPP_API_VERSION to fix
# something in the chat bot would otherwise silently move Instagram and Facebook
# publishing to a different Graph version at the same time — two unrelated
# systems, one knob, and a surprise the next time either is touched.
API_VERSION = os.getenv(
    "MKT_GRAPH_API_VERSION", os.getenv("WHATSAPP_API_VERSION", "v20.0")
)
GRAPH_BASE = f"https://graph.facebook.com/{API_VERSION}"
TIMEOUT = int(os.getenv("MKT_GRAPH_TIMEOUT_SECONDS", "60"))


class GraphError(RuntimeError):
    """A Graph call failed. The message is written onto the work row verbatim,
    so it carries Meta's own wording — their errors are usually actionable
    ("The user is not an admin of the page") and paraphrasing loses that."""


def raise_for_graph_error(body: Any, context: str) -> None:
    """Turn Graph's in-body error object into a GraphError.

    Public because the Reels upload host (rupload.facebook.com) reports failures
    in exactly this shape but cannot go through `call()` — it takes a different
    Authorization header — and re-implementing the check there would be a second
    place for "HTTP 200 means success" to creep back in.
    """
    if not isinstance(body, dict):
        return
    err = body.get("error")
    if not err:
        return
    if isinstance(err, dict):
        message = err.get("error_user_msg") or err.get("message") or str(err)
        code = err.get("code")
        subcode = err.get("error_subcode")
        detail = f"{message}"
        if code:
            detail += f" (code {code}{f'/{subcode}' if subcode else ''})"
        raise GraphError(f"{context}: {detail}")
    raise GraphError(f"{context}: {err}")


def call(
    method: str,
    path: str,
    *,
    token: str,
    params: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
    base: Optional[str] = None,
    context: str = "",
) -> Dict[str, Any]:
    """One Graph request. `path` is relative to the version base, e.g. '/me/media'.

    The access token goes in the Authorization header rather than an
    `access_token` query parameter: query strings end up in server logs and
    proxy caches, and these tokens can publish and spend.
    """
    url = f"{(base or GRAPH_BASE).rstrip('/')}/{path.lstrip('/')}"
    label = context or f"{method} {path}"
    try:
        resp = requests.request(
            method.upper(),
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            data=data,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GraphError(f"{label}: could not reach Meta ({exc})") from exc

    try:
        body = resp.json()
    except ValueError:
        if resp.status_code >= 400:
            raise GraphError(f"{label}: HTTP {resp.status_code} — {resp.text[:300]}")
        return {}

    # Graph reports failures in the body even on a 200, so check that first.
    raise_for_graph_error(body, label)
    if resp.status_code >= 400:
        raise GraphError(f"{label}: HTTP {resp.status_code} — {str(body)[:300]}")
    return body if isinstance(body, dict) else {"data": body}


def get(path: str, **kw) -> Dict[str, Any]:
    return call("GET", path, **kw)


def post(path: str, **kw) -> Dict[str, Any]:
    return call("POST", path, **kw)


def token_from(connection: dict, secret: dict) -> str:
    """The access token for a connection, with a clear error when absent."""
    token = (secret or {}).get("access_token") or ""
    if not token:
        raise GraphError(
            f"{connection.get('label')} has no stored access token — reconnect it "
            "in the Connections tab."
        )
    return str(token)
