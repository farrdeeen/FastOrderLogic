"""
services/marketing/oauth.py
───────────────────────────
Facebook Login for Business — the server half of the OAuth flow.

Why any of this is server-side: exchanging the `code` for an access token
requires the app SECRET. Doing that in the browser would publish a credential
that can post as the business and read its ad accounts, so the browser only ever
sees the authorize URL and, at the end, a success flag.

The flow

  1. Frontend asks for an authorize URL  →  GET /marketing/oauth/facebook/start
     (super-admin only). We build the dialog URL with the configuration id and a
     SIGNED state.
  2. The admin consents on facebook.com.
  3. Facebook redirects the BROWSER to our callback with ?code&state. That
     callback cannot carry a Clerk token — Facebook controls the request — so the
     signed state is what proves the redirect belongs to a flow we started, for a
     known user, within the last few minutes.
  4. We exchange code → short-lived user token → long-lived user token, then read
     /me/accounts to get one PAGE token per Page.

Page tokens, not the user token, are what actually publish. `/me/accounts`
returns a token per Page that does not expire as long as the long-lived user
token that minted it stays valid, which is why we bother with the long-lived
exchange rather than storing the ~1 hour token the code exchange returns.

State signing uses MKT_SECRET_KEY (already required for storing the resulting
tokens) via plain hmac/hashlib — no new dependency.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests

from . import config

logger = logging.getLogger(__name__)

GRAPH_VERSION = os.getenv("FACEBOOK_API_VERSION", "v23.0")
DIALOG_URL = f"https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"

APP_ID = os.getenv("FACEBOOK_APP_ID", "")
APP_SECRET = os.getenv("FACEBOOK_APP_SECRET", "")
CONFIG_ID = os.getenv("FACEBOOK_CONFIG_ID", "")

# Scopes are declared by the Login-for-Business configuration (config_id), but
# Facebook still wants them on the URL and they must not exceed what the config
# grants. These are the three the publishing adapter needs.
# Pages only. These are known-good against the live app.
#
# The Instagram scopes are deliberately NOT here. Meta validates the scope list
# as a whole: one permission the app cannot grant rejects the ENTIRE dialog with
# "Invalid Scopes", so folding Instagram in here took working Facebook login
# down with it. They live on their own purpose below, so a missing Instagram
# product can only ever break Instagram.
DEFAULT_SCOPES = os.getenv(
    "FACEBOOK_SCOPES",
    "pages_show_list,pages_manage_posts,pages_read_engagement",
)

# Instagram is NOT a separate login: an IG Business account is reached through
# the Facebook Page it is linked to, using that PAGE's token. But Meta only
# reveals the link when instagram_basic is granted — without it,
# instagram_business_account is omitted from /me/accounts entirely.
#
# These permissions only exist for an app that has the **Instagram** product
# added (App dashboard → Add product → Instagram). Without it Meta reports
# "Invalid Scopes" and refuses the dialog.
INSTAGRAM_SCOPES = os.getenv(
    "FACEBOOK_INSTAGRAM_SCOPES",
    "pages_show_list,pages_manage_posts,pages_read_engagement,"
    "instagram_basic,instagram_content_publish",
)

# Meta Ads rides the SAME app — same id, same secret, same redirect URI — just a
# different set of scopes. That is what makes connecting an ad account
# zero-configuration once Pages are working: nothing new to register anywhere.
ADS_SCOPES = os.getenv(
    "FACEBOOK_ADS_SCOPES", "ads_management,ads_read,business_management"
)

# What a login is FOR. Kept explicit rather than implied by scope strings so the
# callback knows which kind of connection to create.
PURPOSE_PAGES = "pages"
PURPOSE_ADS = "ads"
PURPOSE_INSTAGRAM = "instagram"
PURPOSES = {
    PURPOSE_PAGES: DEFAULT_SCOPES,
    PURPOSE_ADS: ADS_SCOPES,
    PURPOSE_INSTAGRAM: INSTAGRAM_SCOPES,
}

STATE_TTL_SECONDS = int(os.getenv("FACEBOOK_STATE_TTL_SECONDS", "600"))


class OAuthError(RuntimeError):
    """Anything that went wrong in the flow. Shown to the admin verbatim."""


def is_configured() -> Tuple[bool, str]:
    """Whether Facebook Login can be attempted, and what's missing if not."""
    missing = []
    if not APP_ID:
        missing.append("FACEBOOK_APP_ID")
    if not APP_SECRET:
        missing.append("FACEBOOK_APP_SECRET")
    if not config.SECRET_KEY:
        missing.append("MKT_SECRET_KEY")
    if missing:
        return False, (
            "Facebook Login is not configured on the server. Add "
            + ", ".join(missing)
            + " to backend/.env and restart."
        )
    return True, ""


# ── redirect URI ──────────────────────────────────────────────────────────────


def redirect_uri() -> str:
    """The callback URL, which must match a Valid OAuth Redirect URI in the app.

    Facebook compares this string EXACTLY — scheme, host, path, trailing slash.
    A mismatch is the single most common failure in this flow, so it is derived
    from one env var rather than assembled per call site.
    """
    explicit = os.getenv("FACEBOOK_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    base = (
        os.getenv("PUBLIC_BACKEND_URL")
        or os.getenv("BACKEND_PUBLIC_URL")
        or os.getenv("BASE_URL")
        or ""
    ).rstrip("/")
    if not base:
        raise OAuthError(
            "Cannot work out the redirect URI. Set FACEBOOK_REDIRECT_URI in "
            "backend/.env to the exact callback URL registered in the Meta app."
        )
    return f"{base}/marketing/oauth/facebook/callback"


# ── signed state ──────────────────────────────────────────────────────────────


def _sign(payload: bytes) -> str:
    return hmac.new(
        config.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256
    ).hexdigest()


def make_state(user_id: str, purpose: str = PURPOSE_PAGES) -> str:
    """A tamper-proof, time-limited state parameter.

    Carries who started the flow so the callback — which arrives with no session
    of its own — can attribute it, and a nonce + expiry so a captured state
    cannot be replayed later.
    """
    payload = json.dumps({
        "u": str(user_id or "")[:64],
        "p": purpose,
        "n": secrets.token_urlsafe(12),
        "exp": int(time.time()) + STATE_TTL_SECONDS,
    }, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{body}.{_sign(payload)}"


def read_state(state: str) -> Dict[str, Any]:
    """Verify and decode a state. Raises OAuthError if it is not ours."""
    try:
        body, signature = str(state or "").split(".", 1)
    except ValueError as exc:
        raise OAuthError("Malformed state parameter.") from exc
    padded = body + "=" * (-len(body) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise OAuthError("Malformed state parameter.") from exc

    # compare_digest, not ==, so a timing side-channel can't be used to forge one.
    if not hmac.compare_digest(_sign(payload), signature):
        raise OAuthError("State signature does not match — ignoring this callback.")

    data = json.loads(payload.decode("utf-8"))
    if int(data.get("exp") or 0) < int(time.time()):
        raise OAuthError("This login link has expired. Start the connection again.")
    return data


# ── the dialog URL ────────────────────────────────────────────────────────────


def authorize_url(
    user_id: str, *, purpose: str = PURPOSE_PAGES, scopes: Optional[str] = None
) -> str:
    ok, why = is_configured()
    if not ok:
        raise OAuthError(why)
    if purpose not in PURPOSES:
        raise OAuthError(f"Unknown login purpose '{purpose}'.")

    params = {
        "client_id": APP_ID,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "state": make_state(user_id, purpose),
    }

    if CONFIG_ID and purpose == PURPOSE_PAGES:
        # Facebook Login for Business.
        #
        # Two non-obvious requirements, both of which produce the same bare
        # "Sorry, something went wrong." with nothing in any log:
        #
        # 1. `scope` must NOT be sent. The configuration already declares which
        #    permissions and assets to request, so a scope alongside it
        #    contradicts the configuration.
        #
        # 2. `override_default_response_type=true` accompanies response_type=code
        #    in Meta's documented Login-for-Business flow: without it the
        #    configuration's own default response type is what applies. Sent for
        #    correctness — note it is NOT confirmed to fix the generic dialog
        #    error, because Facebook does not evaluate config_id until after the
        #    user authenticates (a deliberately invalid config_id is accepted
        #    identically before login), so that failure cannot be reproduced or
        #    ruled out from outside a logged-in session.
        params["config_id"] = CONFIG_ID
        params["override_default_response_type"] = "true"
    else:
        # Classic Facebook Login, where the URL carries the permissions itself.
        # Also the path every ADS login takes: the Pages configuration does not
        # grant ad scopes, so reusing it here would silently return a token that
        # cannot read an ad account.
        params["scope"] = scopes or PURPOSES[purpose]

    return f"{DIALOG_URL}?{urlencode(params)}"


# ── token exchange ────────────────────────────────────────────────────────────


def _graph_get(path: str, params: Dict[str, Any], context: str) -> Dict[str, Any]:
    try:
        resp = requests.get(f"{GRAPH_BASE}/{path.lstrip('/')}", params=params, timeout=60)
        body = resp.json()
    except requests.RequestException as exc:
        raise OAuthError(f"{context}: could not reach Facebook ({exc})") from exc
    except ValueError as exc:
        raise OAuthError(f"{context}: Facebook sent a non-JSON response") from exc

    if isinstance(body, dict) and body.get("error"):
        err = body["error"]
        message = err.get("error_user_msg") or err.get("message") or str(err)
        raise OAuthError(f"{context}: {message}")
    if resp.status_code >= 400:
        raise OAuthError(f"{context}: HTTP {resp.status_code} — {str(body)[:300]}")
    return body


def exchange_code(code: str) -> str:
    """code → short-lived user access token."""
    body = _graph_get(
        "oauth/access_token",
        {
            "client_id": APP_ID,
            "client_secret": APP_SECRET,
            "redirect_uri": redirect_uri(),
            "code": code,
        },
        "exchanging the login code",
    )
    token = body.get("access_token")
    if not token:
        raise OAuthError("Facebook returned no access token for that code.")
    return str(token)


def long_lived_token(short_token: str) -> str:
    """short-lived → long-lived (~60 day) user token.

    Worth the extra call: the Page tokens minted from a long-lived user token
    keep working, whereas ones minted from the ~1 hour token expire with it and
    posting silently starts failing an hour after connecting.
    """
    body = _graph_get(
        "oauth/access_token",
        {
            "grant_type": "fb_exchange_token",
            "client_id": APP_ID,
            "client_secret": APP_SECRET,
            "fb_exchange_token": short_token,
        },
        "upgrading to a long-lived token",
    )
    return str(body.get("access_token") or short_token)


def list_pages(user_token: str) -> List[Dict[str, Any]]:
    """Pages this user administers, each with its own Page access token."""
    body = _graph_get(
        "me/accounts",
        {
            "access_token": user_token,
            "fields": "id,name,access_token,tasks,instagram_business_account{id,username}",
            "limit": 100,
        },
        "listing your Facebook Pages",
    )
    pages = []
    for row in body.get("data") or []:
        if not row.get("id") or not row.get("access_token"):
            continue
        pages.append({
            "id": str(row["id"]),
            "name": str(row.get("name") or row["id"]),
            "access_token": str(row["access_token"]),
            "tasks": row.get("tasks") or [],
            "instagram": (row.get("instagram_business_account") or {}) or None,
        })
    return pages


def complete_login(code: str) -> List[Dict[str, Any]]:
    """Run the whole exchange and return the Pages with their tokens."""
    ok, why = is_configured()
    if not ok:
        raise OAuthError(why)
    user_token = long_lived_token(exchange_code(code))
    pages = list_pages(user_token)
    if not pages:
        raise OAuthError(
            "That account administers no Facebook Pages, or the Page permissions "
            "were not granted. Re-run the login and make sure the Page is ticked."
        )
    return pages


def list_ad_accounts(user_token: str) -> List[Dict[str, Any]]:
    """Ad accounts this user can manage.

    Unlike Pages, ad accounts have no per-account token — every call uses the
    user token, so that is what gets stored on the connection.
    """
    body = _graph_get(
        "me/adaccounts",
        {
            "access_token": user_token,
            "fields": "id,account_id,name,currency,account_status",
            "limit": 100,
        },
        "listing your ad accounts",
    )
    accounts = []
    for row in body.get("data") or []:
        if not row.get("id"):
            continue
        accounts.append({
            "id": str(row["id"]),                       # act_<digits>
            "account_id": str(row.get("account_id") or ""),
            "name": str(row.get("name") or row["id"]),
            "currency": row.get("currency"),
            # 1 = ACTIVE. Anything else cannot spend, which is worth surfacing
            # before somebody authorises a budget against it.
            "active": row.get("account_status") == 1,
        })
    return accounts


def complete_ads_login(code: str) -> List[Dict[str, Any]]:
    """Exchange the code and return the ad accounts, with the token to use."""
    ok, why = is_configured()
    if not ok:
        raise OAuthError(why)
    user_token = long_lived_token(exchange_code(code))
    accounts = list_ad_accounts(user_token)
    if not accounts:
        raise OAuthError(
            "That account manages no ad accounts, or the ads permissions were not "
            "granted. Note ads_management usually requires Meta App Review unless "
            "you have a role on the app."
        )
    for account in accounts:
        account["access_token"] = user_token
    return accounts
