# auth/clerk_auth.py

import os
import requests
from fastapi import Depends, Request, HTTPException
from jose import jwt, JWTError

from services.access_control import (
    DEMO_DENIED_FEATURES,
    access_from_metadata,
    fetch_clerk_metadata,
    metadata_from_jwt,
)


CLERK_ISSUER = os.getenv(
    "CLERK_ISSUER",
    "https://prompt-piranha-26.clerk.accounts.dev",
)

JWKS_URL = f"{CLERK_ISSUER}/.well-known/jwks.json"

ALGORITHMS = ["RS256"]


def get_jwks():
    try:
        return requests.get(JWKS_URL).json()
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to fetch Clerk JWKS")


JWKS = get_jwks()


def get_current_user(request: Request):
    auth_header = request.headers.get("authorization")

    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Not authenticated")

    token = auth_header.replace("Bearer ", "").strip()

    try:
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")

        key = next((k for k in JWKS["keys"] if k["kid"] == kid), None)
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
        payload["fol_is_demo"] = access["is_demo"]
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
