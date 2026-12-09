import os
import time
from typing import Any, Dict, List, Optional

import requests

ALL_PAGE_IDS = [
    "dashboard",
    "orders",
    "create-order",
    "device-entry",
    "serial-search",
    "chat",
    "knowledge",
    "marketing",
    "calling",
    "inbox",
]

PAGE_ALIASES = {
    "dashboard": {"dashboard", "home"},
    "orders": {"orders", "order"},
    "create-order": {"create-order", "create_order", "createorder", "orders:create"},
    "device-entry": {"device-entry", "device_entry", "deviceentry", "bulk-device"},
    "serial-search": {"serial-search", "serial_search", "serialsearch", "serial"},
    "chat": {"chat", "support", "whatsapp"},
    "knowledge": {"knowledge", "kb", "rag", "knowledge-base", "training"},
    # "product-reels" is kept as an alias: the AI-video tab grew into the full
    # marketing suite, and any Clerk metadata still granting the old id should
    # keep working rather than silently losing access.
    "marketing": {
        "marketing", "ai-agents", "ai_agents", "agents",
        "product-reels", "product_reels", "reels",
    },
    # The Calling module. An id missing from this map is not merely ungated — it
    # is unreachable, because canAccessPage() rejects anything normalizePage()
    # does not recognise.
    "calling": {"calling", "calls", "voice", "telephony", "phone"},
    # Super-admin Inbox: the store's sales@ mailbox + its official WhatsApp number.
    "inbox": {"inbox", "mail", "email"},
}

ALIAS_TO_PAGE = {
    alias: page
    for page, aliases in PAGE_ALIASES.items()
    for alias in ({page} | aliases)
}

# Feature-level permissions. Pages answer "which screens?"; features answer
# "which parts of a screen?" — admin keeps the Dashboard page but loses the
# historical ranges and the three ops tabs on it.
ALL_FEATURE_IDS = [
    "dashboard:history",  # this-month / 15d / 3m / 6m / 12m (today is always allowed)
    "ai-failures",
    "invoice-pending",
    "stock-recon",
    "payment-recon",  # applies bank-feed matches into Zoho — super admin by default
    "wholesale-pricing:edit",  # view is open to every dashboard user; editing is not
    # Retail is a separate grant, deliberately: a wholesale slab is a number a
    # staffer quotes, while this one is what the storefront charges at checkout.
    "retail-pricing:edit",
    # Raw SELECT/UPDATE on the live DB from the dashboard — super admin by default.
    "sql-query",
    # Approve / reject buyer reviews before mtm-store shows them.
    "review-moderation",
    # Corporate quotation PDFs from store products — super admin by default.
    "quotation",
]

# The only features a demo account loses. Everything else matches super admin.
# Twin of DEMO_DENIED_FEATURES in frontend/src/auth/accessControl.js.
DEMO_DENIED_FEATURES = {"stock-recon", "invoice-pending", "sql-query", "inbox"}

FEATURE_ALIASES = {
    "dashboard:history": {"dashboard:history", "dashboard_history", "history", "reports"},
    "ai-failures": {"ai-failures", "ai_failures", "aifailures", "failures"},
    "invoice-pending": {"invoice-pending", "invoice_pending", "invoicepending", "invoice"},
    "stock-recon": {"stock-recon", "stock_recon", "stockrecon", "recon"},
    "payment-recon": {
        "payment-recon", "payment_recon", "paymentrecon", "payments",
        "bank-recon", "bank_recon", "bankrecon",
    },
    "wholesale-pricing:edit": {
        "wholesale-pricing:edit",
        "wholesale_pricing_edit",
        "wholesalepricing:edit",
        "wholesale-pricing",
        "wholesale_pricing",
        "wholesalepricing",
        "wholesale",
    },
    "retail-pricing:edit": {
        "retail-pricing:edit",
        "retail_pricing_edit",
        "retailpricing:edit",
        "retail-pricing",
        "retail_pricing",
        "retailpricing",
        "retail",
    },
    "sql-query": {"sql-query", "sql_query", "sqlquery", "sql"},
    "review-moderation": {"review-moderation", "review_moderation", "reviewmoderation", "reviews"},
    "quotation": {"quotation", "quotations", "quote"},
}

ALIAS_TO_FEATURE = {
    alias: feature
    for feature, aliases in FEATURE_ALIASES.items()
    for alias in ({feature} | aliases)
}

# Three tiers below super admin. Keep this block and its twin in
# frontend/src/auth/accessControl.js in step — they must agree, or the UI hides a
# page the API still serves (or worse, shows one it refuses).
#
#   super admin  everything, including the Knowledge Base
#   manager      everything except the Knowledge Base
#   admin        manager's pages minus Bulk Device In/Out and Marketing
#
# Only the Knowledge Base is now super-admin-only: it edits the core system
# prompt, which is the one surface that changes how the assistant behaves for
# every customer. Marketing moved down to manager — its agents still spend from a
# shared AI wallet and can publish in the store's name, so granting `manager` is
# a real delegation of authority, not a view-only role.
# The Inbox reads the store's real mail and WhatsApp — super admin only, and
# not even a demo account (which otherwise mirrors super admin).
SUPER_ADMIN_ONLY_PAGE_IDS = {"knowledge", "inbox"}

# Bulk Device In/Out writes serial-number stock movements that nothing else in
# the app can undo, so it is a manager-and-above action.
# Calling sits with Marketing: a voice agent can send WhatsApp templates in the
# store's name and its recordings carry customer conversations, so it is a real
# delegation of authority rather than a view-only screen.
MANAGER_ONLY_PAGE_IDS = {"device-entry", "marketing", "calling"}

MANAGER_PAGE_IDS = [page for page in ALL_PAGE_IDS if page not in SUPER_ADMIN_ONLY_PAGE_IDS]
ADMIN_PAGE_IDS = [page for page in MANAGER_PAGE_IDS if page not in MANAGER_ONLY_PAGE_IDS]

SUPER_ADMIN_ROLES = {"superadmin", "super_admin", "super-admin", "owner"}
MANAGER_ROLES = {"manager"}
ADMIN_ROLES = {"admin"}

_USER_CACHE: Dict[str, tuple[float, dict]] = {}


def _truthy(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "allow", "allowed"}
    return False


def _normalize_page(value: Any) -> Optional[str]:
    if not value:
        return None
    return ALIAS_TO_PAGE.get(str(value).strip().lower().replace(" ", "-"))


def _parse_access_value(value: Any) -> Optional[List[str]]:
    if value is None:
        return None

    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"admin", "all", "full", "full_access"}:
            return list(ALL_PAGE_IDS)
        pages = [_normalize_page(item) for item in value.split(",")]
        return [page for page in pages if page]

    if isinstance(value, list):
        pages = [_normalize_page(item) for item in value]
        return [page for page in pages if page]

    if isinstance(value, dict):
        pages = [_normalize_page(page) for page, allowed in value.items() if _truthy(allowed)]
        return [page for page in pages if page]

    return None


def _normalize_feature(value: Any) -> Optional[str]:
    if not value:
        return None
    return ALIAS_TO_FEATURE.get(str(value).strip().lower().replace(" ", "-"))


def _parse_feature_value(value: Any) -> Optional[List[str]]:
    if value is None:
        return None

    if isinstance(value, str):
        if value.strip().lower() in {"all", "full", "full_access"}:
            return list(ALL_FEATURE_IDS)
        feats = [_normalize_feature(item) for item in value.split(",")]
        return [f for f in feats if f]

    if isinstance(value, list):
        feats = [_normalize_feature(item) for item in value]
        return [f for f in feats if f]

    if isinstance(value, dict):
        feats = [_normalize_feature(f) for f, allowed in value.items() if _truthy(allowed)]
        return [f for f in feats if f]

    return None


def _extra_features(meta: dict) -> List[str]:
    """Features granted individually via `fol_features`, for non-super-admins."""
    raw = (
        meta.get("fol_features")
        if "fol_features" in meta
        else meta.get("features")
        if "features" in meta
        else meta.get("extra_features")
    )
    return list(dict.fromkeys(_parse_feature_value(raw) or []))


def access_from_metadata(metadata: Optional[dict], default_allowed: Optional[bool] = None) -> dict:
    meta = metadata or {}
    if default_allowed is None:
        default_allowed = os.getenv("CLERK_ACCESS_DEFAULT", "deny").strip().lower() == "allow"

    if meta.get("active") is False or _truthy(meta.get("blocked")) or _truthy(meta.get("disabled")):
        return {"allowed_pages": [], "features": [], "is_admin": False,
                "is_manager": False, "is_super_admin": False, "is_demo": False}

    role = str(meta.get("role") or meta.get("fol_role") or "").strip().lower()
    # Demo is either its own role, or a flag layered on any other role. It is the
    # super admin's app minus DEMO_DENIED_FEATURES (the order filter is UI-side).
    # Checked FIRST so a lower role carrying demo=true still gets the demo view.
    is_demo = role == "demo" or _truthy(meta.get("demo"))

    if is_demo:
        return {
            "allowed_pages": [p for p in ALL_PAGE_IDS if p != "inbox"],
            "features": [f for f in ALL_FEATURE_IDS if f not in DEMO_DENIED_FEATURES],
            "is_admin": True,
            "is_manager": True,
            "is_super_admin": True,
            "is_demo": True,
        }

    if role in SUPER_ADMIN_ROLES or _truthy(meta.get("is_super_admin")):
        return {
            "allowed_pages": list(ALL_PAGE_IDS),
            "features": list(ALL_FEATURE_IDS),
            "is_admin": True,
            "is_manager": True,
            "is_super_admin": True,
            "is_demo": is_demo,
        }

    # Manager sits between admin and super admin: admin's pages plus Bulk Device
    # In/Out and Marketing. Checked BEFORE the admin branch so a user carrying
    # both role=manager and the legacy is_admin flag gets the higher tier.
    if role in MANAGER_ROLES:
        return {
            "allowed_pages": list(MANAGER_PAGE_IDS),
            "features": _extra_features(meta),
            "is_admin": True,
            "is_manager": True,
            "is_super_admin": False,
            "is_demo": is_demo,
        }

    # Plain `admin` (and the legacy `is_admin` flag) is now the downgraded tier.
    if role in ADMIN_ROLES or _truthy(meta.get("is_admin")):
        return {
            "allowed_pages": list(ADMIN_PAGE_IDS),
            "features": _extra_features(meta),
            "is_admin": True,
            "is_manager": False,
            "is_super_admin": False,
            "is_demo": is_demo,
        }

    raw = (
        meta.get("fol_access")
        if "fol_access" in meta
        else meta.get("fastorder_access")
        if "fastorder_access" in meta
        else meta.get("allowed_pages")
        if "allowed_pages" in meta
        else meta.get("permissions")
        if "permissions" in meta
        else meta.get("pages")
        if "pages" in meta
        else meta.get("access")
    )
    parsed = _parse_access_value(raw)
    if parsed is not None:
        return {
            "allowed_pages": list(dict.fromkeys(parsed)),
            "features": _extra_features(meta),
            "is_admin": False,
            "is_manager": False,
            "is_super_admin": False,
            "is_demo": is_demo,
        }

    return {
        "allowed_pages": list(ADMIN_PAGE_IDS) if default_allowed else [],
        "features": [],
        "is_admin": False,
        "is_manager": False,
        "is_super_admin": False,
        "is_demo": is_demo,
    }


def has_feature(access: dict, feature: str) -> bool:
    if access.get("is_super_admin"):
        return True
    return _normalize_feature(feature) in (access.get("features") or [])


def _clerk_secret_key() -> str:
    return os.getenv("CLERK_SECRET_KEY", "").strip()


def fetch_clerk_metadata(user_id: str) -> dict:
    """Fetch Clerk public/private metadata when CLERK_SECRET_KEY is available."""
    secret = _clerk_secret_key()
    if not secret or not user_id:
        return {}

    ttl = int(os.getenv("CLERK_USER_CACHE_SECONDS", "300") or "300")
    now = time.time()
    cached = _USER_CACHE.get(user_id)
    if cached and now - cached[0] < ttl:
        return cached[1]

    response = requests.get(
        f"https://api.clerk.com/v1/users/{user_id}",
        headers={"Authorization": f"Bearer {secret}"},
        timeout=5,
    )
    response.raise_for_status()
    data = response.json()
    # unsafe_metadata is deliberately excluded: it is writable by the signed-in
    # user from the browser, so honouring it here would let anyone grant
    # themselves `role: superadmin`. Only public/private metadata — which only a
    # Clerk admin or the backend can set — may decide access.
    metadata = {
        **(data.get("public_metadata") or {}),
        **(data.get("private_metadata") or {}),
    }
    # Not an access key — the staffer's name, shown on their customer-app replies.
    metadata["fol_display_name"] = " ".join(
        p for p in ((data.get("first_name") or "").strip(), (data.get("last_name") or "").strip()) if p
    ) or (data.get("username") or "")
    _USER_CACHE[user_id] = (now, metadata)
    return metadata


def metadata_from_jwt(payload: dict) -> dict:
    """Support Clerk token templates that expose metadata as custom claims.

    Mirrors fetch_clerk_metadata: unsafe_metadata is never trusted for access.
    """
    return {
        **(payload.get("public_metadata") or {}),
        **(payload.get("private_metadata") or {}),
        **(payload.get("metadata") or {}),
    }
