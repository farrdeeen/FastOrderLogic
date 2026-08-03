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
from pydantic import BaseModel

from auth.clerk_auth import require_super_admin
from services.marketing import config, connections, google_oauth, oauth, store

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
def facebook_start(purpose: str = "pages", user=Depends(require_super_admin)):
    """Return the Facebook dialog URL for the browser to navigate to.

    Returns the URL rather than redirecting, so the SPA can decide between a
    full-page navigation and a popup without the API guessing.
    """
    user_id = str((user or {}).get("sub") or (user or {}).get("user_id") or "")
    try:
        return {
            "authorize_url": oauth.authorize_url(user_id, purpose=purpose),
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
        purpose = oauth.read_state(state).get("p") or oauth.PURPOSE_PAGES
    except oauth.OAuthError as exc:
        logger.warning("marketing oauth: rejected callback — %s", exc)
        return RedirectResponse(
            _frontend_return_url(fb="error", reason=str(exc)[:200]), status_code=302
        )

    if purpose == oauth.PURPOSE_ADS:
        return _finish_meta_ads(code)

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

        # An Instagram Business account publishes with its linked PAGE's token —
        # there is no separate Instagram credential to fetch or paste. So if this
        # Page has one linked, create the Instagram connection here with the very
        # same token. Without this the account has to be added by hand, and
        # whatever gets typed into the token box produces
        # "Cannot parse access token (code 190)" at publish time.
        instagram = page.get("instagram") or {}
        ig_id = instagram.get("id")
        if not ig_id:
            continue
        ig_label = instagram.get("username") or f"{page['name']} (Instagram)"
        ig_conn_id, ig_err = connections.save(
            kind=config.CONN_INSTAGRAM,
            label=ig_label,
            account_ref=str(ig_id),
            secret={"access_token": page["access_token"]},
            conf={
                "connected_via": "facebook_login",
                "via_page_id": page["id"],
                "via_page_name": page["name"],
            },
        )
        if ig_conn_id and not ig_err:
            store.set_connection_status(
                ig_conn_id, connections.STATUS_CONNECTED, None)
            saved += 1
        else:
            failed.append(f"{ig_label}: {ig_err}")

    if not saved:
        return RedirectResponse(
            _frontend_return_url(fb="error", reason="; ".join(failed)[:200] or "Could not save"),
            status_code=302,
        )

    logger.info("marketing oauth: connected %s Facebook Page(s)", saved)
    return RedirectResponse(
        _frontend_return_url(fb="connected", pages=saved), status_code=302
    )


def _finish_meta_ads(code: str):
    """Store every ad account the login exposed. Same app, ads scopes."""
    try:
        accounts = oauth.complete_ads_login(code)
    except oauth.OAuthError as exc:
        logger.warning("marketing oauth: meta ads exchange failed — %s", exc)
        return RedirectResponse(
            _frontend_return_url(fb="error", reason=str(exc)[:200]), status_code=302
        )

    saved = 0
    for account in accounts:
        conn_id, err = connections.save(
            kind=config.CONN_META_ADS,
            label=account["name"],
            account_ref=account["id"],
            secret={"access_token": account["access_token"]},
            conf={
                "connected_via": "facebook_login",
                "currency": account.get("currency"),
                "account_active": account.get("active"),
            },
        )
        if err or not conn_id:
            continue
        store.set_connection_status(conn_id, connections.STATUS_CONNECTED, None)
        saved += 1

    if not saved:
        return RedirectResponse(
            _frontend_return_url(fb="error", reason="Could not save the ad accounts"),
            status_code=302,
        )
    logger.info("marketing oauth: connected %s Meta ad account(s)", saved)
    return RedirectResponse(
        _frontend_return_url(fb="connected", pages=saved), status_code=302
    )


# ── Google (YouTube + Google Ads) ─────────────────────────────────────────────


@router.get("/google/status")
def google_status(_=Depends(require_super_admin)):
    ok, why = google_oauth.is_configured()
    detail = {"configured": ok, "message": why}
    try:
        detail["redirect_uri"] = google_oauth.redirect_uri()
    except google_oauth.GoogleOAuthError as exc:
        detail["configured"] = False
        detail["message"] = str(exc)
        detail["redirect_uri"] = None
    return detail


class GoogleCredentials(BaseModel):
    client_id: str
    client_secret: str


@router.post("/google/credentials")
def save_google_credentials(
    body: GoogleCredentials, _=Depends(require_super_admin)
):
    """Store the Google Cloud OAuth client once, encrypted.

    This is what keeps Google out of backend/.env: the pair lives in
    brain_config, encrypted, and connecting afterwards is a button.
    """
    ok, message = google_oauth.save_credentials(body.client_id, body.client_secret)
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message,
            "redirect_uri": google_oauth.redirect_uri()}


@router.delete("/google/credentials")
def delete_google_credentials(_=Depends(require_super_admin)):
    google_oauth.forget_credentials()
    return {"ok": True}


@router.get("/google/start")
def google_start(purpose: str = "youtube", user=Depends(require_super_admin)):
    user_id = str((user or {}).get("sub") or (user or {}).get("user_id") or "")
    try:
        return {
            "authorize_url": google_oauth.authorize_url(user_id, purpose),
            "redirect_uri": google_oauth.redirect_uri(),
        }
    except google_oauth.GoogleOAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/google/callback")
def google_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
):
    """PUBLIC — Google controls this request, so the signed state is the gate."""
    if error or not code or not state:
        return RedirectResponse(
            _frontend_return_url(google="error",
                                 reason=(error or "Missing code or state")[:200]),
            status_code=302,
        )
    try:
        purpose = google_oauth.read_state(state).get("p")
        tokens = google_oauth.exchange_code(code)
    except google_oauth.GoogleOAuthError as exc:
        logger.warning("marketing oauth: google failed — %s", exc)
        return RedirectResponse(
            _frontend_return_url(google="error", reason=str(exc)[:200]), status_code=302
        )

    creds = google_oauth.get_credentials()
    # The refresh token is the durable half; the access token dies within the
    # hour and every adapter re-mints one from the refresh token when it runs.
    secret = {
        "refresh_token": tokens.get("refresh_token"),
        "client_id": creds.get("client_id"),
        "client_secret": creds.get("client_secret"),
    }

    saved = 0
    try:
        if purpose == "youtube":
            for channel in google_oauth.list_youtube_channels(tokens["access_token"]):
                conn_id, err = connections.save(
                    kind=config.CONN_YOUTUBE, label=channel["name"],
                    account_ref=channel["id"], secret=secret,
                    conf={"connected_via": "google_oauth"},
                )
                if conn_id and not err:
                    store.set_connection_status(
                        conn_id, connections.STATUS_CONNECTED, None)
                    saved += 1
        else:
            customers = google_oauth.list_ads_customers(tokens["access_token"])
            if not customers:
                # No developer token yet, so the account list is unavailable.
                # Still store the OAuth half — it is the slow part for the admin,
                # and the developer token can be added to it later.
                conn_id, err = connections.save(
                    kind=config.CONN_GOOGLE_ADS, label="Google Ads (pending token)",
                    account_ref="pending", secret=secret,
                    conf={"connected_via": "google_oauth",
                          "needs_developer_token": True},
                )
                if conn_id and not err:
                    store.set_connection_status(
                        conn_id, connections.STATUS_CONNECTED,
                        "OAuth done. Add the Google Ads developer token to finish.")
                    saved += 1
            for customer in customers:
                conn_id, err = connections.save(
                    kind=config.CONN_GOOGLE_ADS, label=customer["name"],
                    account_ref=customer["id"], secret=secret,
                    conf={"connected_via": "google_oauth"},
                )
                if conn_id and not err:
                    store.set_connection_status(
                        conn_id, connections.STATUS_CONNECTED, None)
                    saved += 1
    except google_oauth.GoogleOAuthError as exc:
        return RedirectResponse(
            _frontend_return_url(google="error", reason=str(exc)[:200]), status_code=302
        )

    if not saved:
        return RedirectResponse(
            _frontend_return_url(google="error", reason="Nothing could be saved"),
            status_code=302,
        )
    logger.info("marketing oauth: connected %s google account(s) for %s", saved, purpose)
    return RedirectResponse(
        _frontend_return_url(google="connected", pages=saved), status_code=302
    )
