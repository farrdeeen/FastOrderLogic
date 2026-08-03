"""
routes/marketing_oauth.py
─────────────────────────
Facebook Login for Business callback.

Split from routes/marketing.py because the two halves need different protection:

  • /start    super-admin, like everything else in the suite.
  • /callback PUBLIC by necessity — Facebook redirects the browser here and
    controls the request, so it cannot carry a Clerk token. It is protected by
    the signed, time-limited `state` instead (services/marketing/oauth.py).

This is the pattern routes/zoho.py got wrong: its /zoho/auth and callback are
wide open with no state at all, and the tokens land in a process-local JSON file
that other gunicorn workers never see. Here the state is verified before any
exchange happens and the result goes into mkt_connections, encrypted.

Never log `code`, `state` or any token: they are bearer credentials.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from auth.clerk_auth import require_super_admin
from services.marketing import config, connections, oauth, store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/marketing/oauth", tags=["Marketing OAuth"])


def _frontend_return_url(**params) -> str:
    """Where to send the browser once the exchange is done.

    The dashboard is a single-page app, so we come back to its origin with a
    query string the Connections tab reads on mount.
    """
    base = (
        os.getenv("FRONTEND_URL")
        or os.getenv("STORE_DASHBOARD_URL")
        or os.getenv("BASE_URL")
        or ""
    ).rstrip("/")
    query = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
    return f"{base}/?{query}" if base else f"/?{query}"


# ── start ─────────────────────────────────────────────────────────────────────


@router.get("/facebook/start")
def facebook_start(user=Depends(require_super_admin)):
    """Return the Facebook dialog URL for the browser to navigate to.

    Returns the URL rather than redirecting, so the SPA can decide between a
    full-page navigation and a popup without the API guessing.
    """
    user_id = str((user or {}).get("sub") or (user or {}).get("user_id") or "")
    try:
        return {
            "authorize_url": oauth.authorize_url(user_id),
            "redirect_uri": oauth.redirect_uri(),
            "config_id": oauth.CONFIG_ID or None,
            "scopes": oauth.DEFAULT_SCOPES,
        }
    except oauth.OAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/facebook/status")
def facebook_status(_=Depends(require_super_admin)):
    """Whether the server can run the flow — drives what the UI offers."""
    ok, why = oauth.is_configured()
    detail = {"configured": ok, "message": why, "config_id": oauth.CONFIG_ID or None}
    try:
        detail["redirect_uri"] = oauth.redirect_uri()
    except oauth.OAuthError as exc:
        detail["configured"] = False
        detail["message"] = str(exc)
        detail["redirect_uri"] = None
    return detail


# ── callback ──────────────────────────────────────────────────────────────────


@router.get("/facebook/callback")
def facebook_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    error_description: Optional[str] = Query(None),
):
    """Facebook redirects the browser here. PUBLIC — the state is the gate.

    Always redirects back to the dashboard rather than rendering JSON: the person
    on the other end is in a browser mid-flow, and a raw error object is a dead
    end for them.
    """
    if error:
        # The admin pressed Cancel, or the app is misconfigured. Not an exception.
        logger.info("marketing oauth: facebook returned error=%s", error)
        return RedirectResponse(
            _frontend_return_url(fb="error", reason=(error_description or error)[:200]),
            status_code=302,
        )

    if not code or not state:
        return RedirectResponse(
            _frontend_return_url(fb="error", reason="Missing code or state"),
            status_code=302,
        )

    # Verify BEFORE spending a token exchange on it.
    try:
        oauth.read_state(state)
    except oauth.OAuthError as exc:
        logger.warning("marketing oauth: rejected callback — %s", exc)
        return RedirectResponse(
            _frontend_return_url(fb="error", reason=str(exc)[:200]), status_code=302
        )

    try:
        pages = oauth.complete_login(code)
    except oauth.OAuthError as exc:
        logger.warning("marketing oauth: facebook exchange failed — %s", exc)
        return RedirectResponse(
            _frontend_return_url(fb="error", reason=str(exc)[:200]), status_code=302
        )

    saved, failed = 0, []
    for page in pages:
        conn_id, err = connections.save(
            kind=config.CONN_FACEBOOK,
            label=page["name"],
            account_ref=page["id"],
            secret={"access_token": page["access_token"]},
            conf={
                "connected_via": "facebook_login",
                "tasks": page.get("tasks") or [],
                "instagram_business_account": (page.get("instagram") or {}).get("id"),
            },
        )
        if err or not conn_id:
            failed.append(f"{page['name']}: {err}")
            continue
        # A token that just came back from Facebook is known-good, so mark it
        # connected without making the admin press Test. It still starts in
        # DRAFT — being authenticated is not permission to publish.
        store.set_connection_status(conn_id, connections.STATUS_CONNECTED, None)
        saved += 1

    if not saved:
        return RedirectResponse(
            _frontend_return_url(fb="error", reason="; ".join(failed)[:200] or "Could not save"),
            status_code=302,
        )

    logger.info("marketing oauth: connected %s Facebook Page(s)", saved)
    return RedirectResponse(
        _frontend_return_url(fb="connected", pages=saved), status_code=302
    )
