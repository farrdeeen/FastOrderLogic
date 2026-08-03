"""
services/marketing/google_oauth.py
──────────────────────────────────
Google OAuth for YouTube and Google Ads — one click, with the app credentials
entered through the UI rather than backend/.env.

Why credentials are needed at all: OAuth has no anonymous mode. Connecting a
Google account requires a client id and secret issued by Google to *your* Cloud
project, and nothing can remove that step. What CAN be removed is editing .env
and restarting the server for it — so the pair is entered once in the Connections
screen and kept encrypted in brain_config (`mkt_google_oauth`), the same store
the agent settings use. After that, connecting is a button.

Google Ads needs one thing beyond OAuth: a **developer token**, which Google
issues after a review that takes weeks. The OAuth half works without it; the
adapter refuses clearly until it is present (see ads/google_ads.py).

Scopes
  youtube      https://www.googleapis.com/auth/youtube.upload  (+ readonly to
               name the channel)
  google_ads   https://www.googleapis.com/auth/adwords

`access_type=offline` + `prompt=consent` is what makes Google return a REFRESH
token. Without both, a re-authorisation silently returns only an access token
that dies in an hour, and uploads start failing the next day with no clue why.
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

from services import brain_db

from . import config, crypto

logger = logging.getLogger(__name__)

CONFIG_KEY = "mkt_google_oauth"

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
ADS_CUSTOMERS_URL_TMPL = (
    "https://googleads.googleapis.com/{version}/customers:listAccessibleCustomers"
)

SCOPES = {
    "youtube": [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly",
    ],
    "google_ads": ["https://www.googleapis.com/auth/adwords"],
}

STATE_TTL_SECONDS = int(os.getenv("GOOGLE_STATE_TTL_SECONDS", "600"))


class GoogleOAuthError(RuntimeError):
    """Shown to the admin verbatim."""


# ── stored app credentials ────────────────────────────────────────────────────


def save_credentials(client_id: str, client_secret: str) -> Tuple[bool, str]:
    """Store the Google Cloud OAuth client, encrypted. Replaces any previous."""
    client_id = (client_id or "").strip()
    client_secret = (client_secret or "").strip()
    if not client_id or not client_secret:
        return False, "Both the client ID and client secret are required."
    if not client_id.endswith(".apps.googleusercontent.com"):
        # Not fatal — Google has used other shapes — but almost always a paste error.
        logger.info("marketing: google client id has an unusual shape")
    if not crypto.available():
        return False, (
            "MKT_SECRET_KEY is not set on the server, so the client secret cannot "
            "be stored securely."
        )
    brain_db.set_config(CONFIG_KEY, crypto.encrypt(
        {"client_id": client_id, "client_secret": client_secret}
    ))
    return True, "Google credentials saved."


def get_credentials() -> Dict[str, str]:
    """The stored client id/secret, or {} if none. Never logged."""
    raw = brain_db.get_config(CONFIG_KEY, "")
    if not raw:
        return {}
    return crypto.decrypt(raw, default={}) or {}


def forget_credentials() -> None:
    brain_db.set_config(CONFIG_KEY, "")


def is_configured() -> Tuple[bool, str]:
    creds = get_credentials()
    if creds.get("client_id") and creds.get("client_secret"):
        return True, ""
    return False, (
        "Google isn't set up yet. Add an OAuth client ID and secret from your "
        "Google Cloud project — you only do this once, and it is stored encrypted "
        "on the server rather than in a config file."
    )


# ── redirect + state ──────────────────────────────────────────────────────────


def redirect_uri() -> str:
    """Must match an Authorised redirect URI on the Google OAuth client exactly."""
    explicit = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    base = (
        os.getenv("PUBLIC_BACKEND_URL")
        or os.getenv("BACKEND_PUBLIC_URL")
        or os.getenv("BASE_URL")
        or ""
    ).rstrip("/")
    if not base:
        raise GoogleOAuthError(
            "Cannot work out the redirect URI. Set BASE_URL (or GOOGLE_REDIRECT_URI) "
            "in backend/.env."
        )
    return f"{base}/marketing/oauth/google/callback"


def _sign(payload: bytes) -> str:
    return hmac.new(
        config.SECRET_KEY.encode("utf-8"), payload, hashlib.sha256
    ).hexdigest()


def make_state(user_id: str, purpose: str) -> str:
    payload = json.dumps({
        "u": str(user_id or "")[:64],
        "p": purpose,
        "n": secrets.token_urlsafe(12),
        "exp": int(time.time()) + STATE_TTL_SECONDS,
    }, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{body}.{_sign(payload)}"


def read_state(state: str) -> Dict[str, Any]:
    try:
        body, signature = str(state or "").split(".", 1)
    except ValueError as exc:
        raise GoogleOAuthError("Malformed state parameter.") from exc
    padded = body + "=" * (-len(body) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise GoogleOAuthError("Malformed state parameter.") from exc
    if not hmac.compare_digest(_sign(payload), signature):
        raise GoogleOAuthError("State signature does not match — ignoring.")
    data = json.loads(payload.decode("utf-8"))
    if int(data.get("exp") or 0) < int(time.time()):
        raise GoogleOAuthError("This login link has expired. Start again.")
    if data.get("p") not in SCOPES:
        raise GoogleOAuthError(f"Unknown purpose '{data.get('p')}'.")
    return data


# ── the dialog ────────────────────────────────────────────────────────────────


def authorize_url(user_id: str, purpose: str) -> str:
    ok, why = is_configured()
    if not ok:
        raise GoogleOAuthError(why)
    if purpose not in SCOPES:
        raise GoogleOAuthError(f"Unknown purpose '{purpose}'.")
    creds = get_credentials()
    params = {
        "client_id": creds["client_id"],
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": " ".join(SCOPES[purpose]),
        "state": make_state(user_id, purpose),
        # Both are required to get a refresh token back. access_type alone is not
        # enough on a re-authorisation: Google remembers the earlier consent and
        # returns only an access token, which expires in an hour and takes the
        # integration down a day later with a misleading error.
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


# ── token exchange ────────────────────────────────────────────────────────────


def exchange_code(code: str) -> Dict[str, Any]:
    creds = get_credentials()
    try:
        resp = requests.post(TOKEN_URL, data={
            "code": code,
            "client_id": creds.get("client_id"),
            "client_secret": creds.get("client_secret"),
            "redirect_uri": redirect_uri(),
            "grant_type": "authorization_code",
        }, timeout=60)
        body = resp.json()
    except requests.RequestException as exc:
        raise GoogleOAuthError(f"Could not reach Google ({exc})") from exc
    except ValueError as exc:
        raise GoogleOAuthError("Google sent a non-JSON token response") from exc

    if resp.status_code >= 400:
        detail = body.get("error_description") or body.get("error") or resp.text[:200]
        raise GoogleOAuthError(f"Google refused the login ({detail}).")
    if not body.get("refresh_token"):
        raise GoogleOAuthError(
            "Google returned no refresh token, so access would expire within the "
            "hour. Remove this app at myaccount.google.com/permissions and connect "
            "again so it re-prompts for consent."
        )
    return body


def _bearer(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def list_youtube_channels(access_token: str) -> List[Dict[str, Any]]:
    try:
        resp = requests.get(
            YOUTUBE_CHANNELS_URL,
            headers=_bearer(access_token),
            params={"part": "snippet,contentDetails", "mine": "true"},
            timeout=60,
        )
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise GoogleOAuthError(f"Could not list YouTube channels ({exc})") from exc
    if resp.status_code >= 400:
        raise GoogleOAuthError(
            f"Could not list YouTube channels: "
            f"{(body.get('error') or {}).get('message') or resp.text[:200]}"
        )
    out = []
    for item in body.get("items") or []:
        snippet = item.get("snippet") or {}
        out.append({"id": item.get("id"), "name": snippet.get("title") or item.get("id")})
    if not out:
        raise GoogleOAuthError(
            "That Google account has no YouTube channel. Create one, then connect "
            "again."
        )
    return out


def list_ads_customers(access_token: str, developer_token: str = "") -> List[Dict[str, Any]]:
    """Accessible Google Ads customer ids.

    Needs the developer token, so with none stored yet this returns [] rather
    than failing — the account is still worth connecting; it simply cannot be
    enumerated until Google approves the token.
    """
    if not developer_token:
        return []
    version = os.getenv("GOOGLE_ADS_API_VERSION", "v18")
    try:
        resp = requests.get(
            ADS_CUSTOMERS_URL_TMPL.format(version=version),
            headers={**_bearer(access_token), "developer-token": developer_token},
            timeout=60,
        )
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("marketing: could not list Google Ads customers (%s)", exc)
        return []
    if resp.status_code >= 400:
        logger.warning("marketing: Google Ads list failed: %s", str(body)[:200])
        return []
    out = []
    for resource in body.get("resourceNames") or []:
        digits = str(resource).split("/")[-1]
        out.append({"id": digits, "name": f"Google Ads {digits}"})
    return out
