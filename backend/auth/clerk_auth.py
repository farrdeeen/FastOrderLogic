# auth/clerk_auth.py

import os
import time

import requests
from fastapi import Depends, Request, HTTPException
from jose import jwt, JWTError

from services.access_control import (
    DEMO_DENIED_FEATURES,
    access_from_metadata,
    fetch_clerk_metadata,
    metadata_from_jwt,
)


# The Clerk instance that signs session tokens.
#
# A *development* instance (`pk_test_` / `sk_test_`, issuer `*.clerk.accounts.dev`)
# keeps the session on Clerk's own domain, so every token refresh needs a
# third-party-cookie handshake against the app domain. Safari blocks that, and an
# iOS home-screen PWA has its own partitioned cookie jar — which is why the app
# was restarting roughly once a second on an iPhone. A *production* instance sets
# `__session` first-party on the app's own domain and needs no handshake.
#
# Moving to one is a config change, not a code change: set CLERK_ISSUER to
# https://clerk.<your-domain> and swap the two keys. Nothing below is pinned to
# an instance.
CLERK_ISSUER = os.getenv(
    "CLERK_ISSUER",
    "https://prompt-piranha-26.clerk.accounts.dev",
).strip().rstrip("/")

JWKS_URL = f"{CLERK_ISSUER}/.well-known/jwks.json"

ALGORITHMS = ["RS256"]

# Swapping the keys but not the issuer 401s every request in the entire app, and
# "Invalid or expired token" gives no hint why. Say it once, loudly, at startup.
if os.getenv("CLERK_SECRET_KEY", "").strip().startswith("sk_live_") and (
    ".clerk.accounts.dev" in CLERK_ISSUER
):
    print(
        "CLERK CONFIG MISMATCH: CLERK_SECRET_KEY is a production key but "
        f"CLERK_ISSUER is still the development instance ({CLERK_ISSUER}). "
        "Set CLERK_ISSUER=https://clerk.<your-domain> or every token will be "
        "rejected.",
        flush=True,
    )

# Clerk rotates its signing keys, and the key set changes outright when the
# instance does. Both used to be fatal here: the JWKS was fetched once at import
# (so a Clerk blip during a deploy stopped the app from starting at all) and then
# cached for the life of the process (so a rotated key 401'd every single request
# until somebody restarted gunicorn). Fetch lazily, keep the last good copy, and
# re-fetch when a token arrives signed by a key we have not seen.
_JWKS_CACHE = {"keys": None, "fetched_at": 0.0}
_JWKS_REFETCH_COOLDOWN = 60  # seconds


def get_jwks(force: bool = False) -> dict:
    """The Clerk key set, cached; *force* re-fetches (rate-limited)."""
    cached = _JWKS_CACHE["keys"]
    now = time.time()

    if cached is not None and not force:
        return cached
    if force and now - _JWKS_CACHE["fetched_at"] < _JWKS_REFETCH_COOLDOWN:
        # A token signed by a genuinely bogus key must not turn into one Clerk
        # request per API call — that is a self-inflicted flood.
        return cached or {"keys": []}

    try:
        response = requests.get(JWKS_URL, timeout=10)
        response.raise_for_status()
        fetched = response.json()
    except Exception:
        if cached is not None:
            return cached  # a Clerk outage must not sign everyone out
        raise HTTPException(status_code=503, detail="Clerk JWKS unavailable")

    _JWKS_CACHE["keys"] = fetched
    _JWKS_CACHE["fetched_at"] = now
    return fetched


def _signing_key(kid: str):
    """The JWK for *kid*, re-fetching once if the key set looks stale."""
    for source in (get_jwks(), get_jwks(force=True)):
        key = next((k for k in source.get("keys", []) if k.get("kid") == kid), None)
        if key:
            return key
    return None


def get_current_user(request: Request):
    auth_header = request.headers.get("authorization")

    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")

    token = auth_header.replace("Bearer ", "").strip()

    try:
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")

        key = _signing_key(kid)
        if not key:
            raise HTTPException(status_code=401, detail="Invalid token key")

        payload = jwt.decode(
            token,
            key,
            algorithms=ALGORITHMS,
            audience=None,  # Clerk does not require aud validation
            issuer=CLERK_ISSUER,
        )

        user_id = payload["sub"]
        metadata = metadata_from_jwt(payload)
        try:
            clerk_metadata = fetch_clerk_metadata(user_id)
            if clerk_metadata:
                metadata = {**metadata, **clerk_metadata}
        except Exception:
            # If CLERK_SECRET_KEY is missing or Clerk API is unavailable, fall back
            # to token metadata. Empty metadata remains denied by default.
            pass

        access = access_from_metadata(metadata, default_allowed=False)
        if not access["is_admin"] and not access["allowed_pages"]:
            raise HTTPException(status_code=403, detail="Access not assigned")

        request.state.user_id = user_id
        request.state.user_access = access
        payload["fol_access"] = access["allowed_pages"]
        payload["fol_features"] = access["features"]
        payload["fol_is_admin"] = access["is_admin"]
        payload["fol_is_super_admin"] = access["is_super_admin"]
        payload["fol_is_manager"] = access["is_manager"]
        payload["fol_is_demo"] = access["is_demo"]
        payload["fol_name"] = metadata.get("fol_display_name") or ""
        return payload

    except HTTPException:
        raise
    except JWTError as e:
        print("Clerk auth error:", e)
        raise HTTPException(status_code=401, detail="Invalid or expired token")


def require_page(page: str):
    """Dependency factory gating a route behind page access."""

    def _dependency(user=Depends(get_current_user)):
        if page not in (user.get("fol_access") or []):
            raise HTTPException(status_code=403, detail=f"No access to {page}")
        return user

    return _dependency


def require_admin(user=Depends(get_current_user)):
    """Dependency gating a route behind admin tier and above.

    Unlike require_page, this isn't about which pages a role holds — plain
    dashboard users with page-level `fol_access` never carry `fol_is_admin`, so
    this is the check for "admin, manager or super admin" regardless of page grants.
    """
    if not user.get("fol_is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def require_feature(feature: str):
    """Dependency factory gating a route behind a super-admin feature.

    Server-side twin of the UI gating — hiding a tab is not access control.
    """

    def _dependency(user=Depends(get_current_user)):
        # Before the super-admin short-circuit — a demo account carries
        # fol_is_super_admin so it reaches everything else, and this is the one
        # gate that must still bite.
        if user.get("fol_is_demo") and feature in DEMO_DENIED_FEATURES:
            raise HTTPException(status_code=403, detail=f"No access to {feature}")
        if user.get("fol_is_super_admin"):
            return user
        if feature in (user.get("fol_features") or []):
            return user
        raise HTTPException(status_code=403, detail="Super admin access required")

    return _dependency


require_super_admin = require_feature("__super_admin_only__")

# Page-gated dependencies for the two surfaces a manager gets and an admin does
# not. Gating on the PAGE rather than on a role keeps one source of truth: change
# who holds "marketing" in access_control.py and both the nav and the API follow.
# Super admins hold every page id, so they still pass.
require_marketing = require_page("marketing")
require_device_entry = require_page("device-entry")
