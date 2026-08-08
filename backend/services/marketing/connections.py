"""
services/marketing/connections.py
─────────────────────────────────
The one place the suite learns about the outside world: ad accounts, social
handles, WhatsApp, and MCP servers — all rows in mkt_connections, all rendered by
one Connections screen.

Secrets never leave here in the clear. Routes get `public()` shapes; only the
adapters that actually make the call get `secret_for()`.

Connection kinds and what they need
  meta_ads     ad account id + a token with ads_management        (Ad Agent)
  google_ads   customer id + OAuth refresh token + developer token (Ad Agent)
  instagram    IG Business user id + a Page token                  (Social)
  facebook     Page id + Page token                                (Social)
  youtube      channel id + OAuth refresh token                    (Social)
  whatsapp     WABA id — the token already lives in .env           (Social)
  mcp          base URL + optional auth header                     (all agents)

Nothing here performs an OAuth redirect; that lives in routes/marketing_oauth.py.
This module owns storage, validation and the "is this usable right now?" answer.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from . import config, crypto, mcp_client, store

logger = logging.getLogger(__name__)

STATUS_CONNECTED = "connected"
STATUS_DISCONNECTED = "disconnected"
STATUS_ERROR = "error"

# What each kind needs before it can be called, and what it is for. Drives both
# validation and the Connections screen's form.
KIND_SPECS: Dict[str, Dict[str, Any]] = {
    config.CONN_META_ADS: {
        "label": "Meta Ads",
        "summary": "Run Facebook and Instagram ad campaigns.",
        "account_label": "Ad account ID",
        "account_hint": "act_1234567890",
        "secret_fields": ["access_token"],
        "agents": [config.AGENT_ADS],
        "supports_live_toggle": True,
        "docs": "Needs a Meta app with the ads_management permission (App Review).",
    },
    config.CONN_GOOGLE_ADS: {
        "label": "Google Ads",
        "summary": "Run Google Search and Performance Max campaigns.",
        "account_label": "Customer ID",
        "account_hint": "123-456-7890",
        "secret_fields": ["refresh_token", "developer_token", "client_id", "client_secret"],
        "agents": [config.AGENT_ADS],
        "supports_live_toggle": True,
        "docs": "Needs a developer token with Basic Access — apply early, review takes weeks.",
    },
    config.CONN_INSTAGRAM: {
        "label": "Instagram",
        "summary": "Publish images and captions to an Instagram Business account.",
        "account_label": "IG Business user ID",
        "account_hint": "17841400000000000",
        "secret_fields": ["access_token"],
        "agents": [config.AGENT_SOCIAL],
        "supports_live_toggle": True,
        # Instagram is connected THROUGH Facebook: an IG Business account has no
        # credential of its own and publishes with its linked Page's token. So
        # its one-click button runs the Facebook login, which returns both.
        # Pasting a token here by hand almost never works — whatever people find
        # in Graph Explorer is usually a user token, which Meta rejects at
        # publish time with "Cannot parse access token".
        "oauth_provider": "facebook",
        "oauth_start_path": "/marketing/oauth/facebook/start",
        "docs": "Connected through Facebook — an Instagram Business account "
                "publishes with its linked Page's token, so signing in with "
                "Facebook connects both at once.",
    },
    config.CONN_FACEBOOK: {
        "label": "Facebook Page",
        "summary": "Publish posts to a Facebook Page.",
        "account_label": "Page ID",
        "account_hint": "1234567890",
        "secret_fields": ["access_token"],
        "agents": [config.AGENT_SOCIAL],
        "supports_live_toggle": True,
        # Facebook Login for Business: the admin signs in and we mint a Page
        # token server-side, so nobody has to hunt one down in Graph Explorer.
        # Manual entry stays available as a fallback for when the app is not
        # configured, or for a token issued out-of-band.
        "oauth_provider": "facebook",
        "oauth_start_path": "/marketing/oauth/facebook/start",
        "docs": "Sign in with Facebook and pick your Page — a Page access token "
                "is created for you. Manual token entry still works if you have one.",
    },
    config.CONN_YOUTUBE: {
        "label": "YouTube",
        "summary": "Upload videos and Shorts to a channel.",
        "account_label": "Channel ID",
        "account_hint": "UC...",
        "secret_fields": ["refresh_token", "client_id", "client_secret"],
        "agents": [config.AGENT_SOCIAL],
        "supports_live_toggle": True,
        "docs": "Google OAuth with the youtube.upload scope.",
    },
    config.CONN_WHATSAPP: {
        "label": "WhatsApp Marketing",
        "summary": "Send approved marketing templates to opted-in customers.",
        "account_label": "WhatsApp Business Account ID",
        "account_hint": "1234567890",
        # The send token already lives in .env (services/whatsapp_service.py); this
        # row only records which WABA the templates belong to.
        "secret_fields": [],
        "agents": [config.AGENT_SOCIAL],
        "supports_live_toggle": True,
        "docs": "Templates need Meta approval, and recipients must have opted in.",
    },
    config.CONN_INDIAMART: {
        "label": "IndiaMART Leads",
        "summary": "Bring buyer enquiries from IndiaMART Lead Manager into the "
                   "IndiaMART tab, and message them on WhatsApp.",
        "account_label": "IndiaMART registered mobile",
        "account_hint": "9311886444",
        # The CRM key IS the credential — IndiaMART's pull API takes nothing else,
        # so a leaked key is a leak of every lead the account has ever received.
        # Hence the same encrypted store as the ad tokens rather than a config file.
        "secret_fields": ["crm_key"],
        # Nothing autonomous acts on this: leads are worked by a person in the
        # IndiaMART tab, so there is no "let an agent spend on it" decision to make.
        "agents": [],
        "supports_live_toggle": False,
        "docs": "Get the key from Lead Manager → Import/Export Leads → API. "
                "One call every 5 minutes is IndiaMART's own limit, and a key "
                "goes stale after 7 days with no calls.",
    },
    config.CONN_MCP: {
        "label": "MCP Server",
        "summary": "Expose an external tool server to the agents.",
        "account_label": "Server URL",
        "account_hint": "https://example.com/mcp",
        "secret_fields": ["auth_header"],
        "agents": list(config.AGENT_IDS),
        "supports_live_toggle": False,
        "docs": "Remote HTTP servers only. The auth header is sent verbatim, e.g. 'Bearer sk-...'.",
    },
}


def describe_kinds() -> List[Dict[str, Any]]:
    """The Connections screen's catalogue of what can be connected."""
    return [
        {"kind": kind, **{k: v for k, v in spec.items()}}
        for kind, spec in KIND_SPECS.items()
    ]


# ── read ──────────────────────────────────────────────────────────────────────


def find_existing(kind: str, account_ref: str):
    """The connection already stored for this account, if any."""
    return store.find_connection(kind, (account_ref or "").strip())


def public(conn: Dict[str, Any]) -> Dict[str, Any]:
    """A connection shaped for an API response — never carries the secret."""
    if not conn:
        return {}
    spec = KIND_SPECS.get(conn.get("kind"), {})
    cfg = conn.get("config") or {}
    return {
        "id": conn.get("id"),
        "kind": conn.get("kind"),
        "kind_label": spec.get("label") or conn.get("kind"),
        "label": conn.get("label"),
        "status": conn.get("status"),
        "account_ref": conn.get("account_ref"),
        "config": {k: v for k, v in cfg.items() if not _is_secretish(k)},
        "has_secret": bool(conn.get("has_secret")),
        "live_enabled": bool(cfg.get("live_enabled")),
        "expires_at": conn.get("expires_at"),
        "last_error": conn.get("last_error"),
        "created_at": conn.get("created_at"),
        "updated_at": conn.get("updated_at"),
    }


def _is_secretish(key: str) -> bool:
    lowered = str(key).lower()
    return any(
        marker in lowered
        for marker in ("token", "secret", "password", "key", "auth_header")
    )


def list_public(kind: Optional[str] = None) -> List[Dict[str, Any]]:
    return [public(c) for c in store.list_connections(kind)]


def secret_for(connection_id: str) -> Dict[str, Any]:
    """The decrypted secret bundle. Only adapters call this."""
    conn = store.get_connection(connection_id, include_secret=True)
    if not conn:
        return {}
    return crypto.decrypt(conn.get("secret_enc"), default={}) or {}


def usable(connection_id: str, *, require_live: bool = False) -> Tuple[bool, str]:
    """Can this connection be called right now, and if not, why not?

    `require_live` is the extra gate on anything that spends money or publishes:
    a connection can be authenticated and still deliberately parked in draft mode.
    """
    conn = store.get_connection(connection_id)
    if not conn:
        return False, "Connection not found"
    if conn.get("status") != STATUS_CONNECTED:
        return False, f"{conn.get('label')} is {conn.get('status')} — reconnect it first"
    spec = KIND_SPECS.get(conn.get("kind"), {})
    if spec.get("secret_fields") and not conn.get("has_secret"):
        return False, f"{conn.get('label')} has no stored credentials"
    if require_live and spec.get("supports_live_toggle"):
        if not (conn.get("config") or {}).get("live_enabled"):
            return False, (
                f"{conn.get('label')} is in draft mode — turn on 'Live' in "
                "Connections to let an agent act on it"
            )
    return True, ""


# ── write ─────────────────────────────────────────────────────────────────────


def save(
    *,
    kind: str,
    label: str,
    account_ref: Optional[str] = None,
    secret: Optional[Dict[str, Any]] = None,
    conf: Optional[Dict[str, Any]] = None,
    connection_id: Optional[str] = None,
) -> Tuple[Optional[str], str]:
    """Create or update a connection. Returns (connection_id, error_message)."""
    if kind not in KIND_SPECS:
        return None, f"Unknown connection kind '{kind}'"
    if not (label or "").strip():
        return None, "A label is required"

    spec = KIND_SPECS[kind]
    if spec.get("secret_fields") and not account_ref and not connection_id:
        return None, f"{spec['account_label']} is required"

    secret_enc = None
    if secret:
        # Drop empty strings so a partial edit can't blank a stored token.
        cleaned = {k: v for k, v in secret.items() if str(v or "").strip()}
        if cleaned:
            if not crypto.available():
                return None, (
                    "MKT_SECRET_KEY is not configured on the server, so credentials "
                    "cannot be stored securely. Set it in backend/.env and restart."
                )
            try:
                secret_enc = crypto.encrypt(cleaned)
            except crypto.SecretsUnavailable as exc:
                return None, str(exc)

    conf = dict(conf or {})

    # Carry the Live decision across a reconnect. Re-running the OAuth flow is a
    # credential refresh for the SAME account (matched on kind+account_ref), not
    # a change of mind about whether agents may use it — dropping it back to
    # draft would silently stop scheduled posts with no visible cause. An
    # explicit live_enabled in `conf` still wins.
    if "live_enabled" not in conf:
        prior = (
            store.get_connection(connection_id) if connection_id
            else (find_existing(kind, account_ref) if account_ref else None)
        )
        if prior and (prior.get("config") or {}).get("live_enabled"):
            conf["live_enabled"] = True

    conn_id = store.upsert_connection(
        kind=kind,
        label=label.strip(),
        account_ref=(account_ref or "").strip() or None,
        conf=conf,
        secret_enc=secret_enc,
        status=STATUS_DISCONNECTED,
        connection_id=connection_id,
    )
    if not conn_id:
        return None, "Could not save the connection (database unavailable)"
    return conn_id, ""


def set_live(connection_id: str, live: bool) -> bool:
    """Flip the draft/live toggle without touching credentials.

    Kept separate from save() on purpose: 'this account is authenticated' and
    'agents may act on this account' are different decisions, and the second one
    is the one that spends money.
    """
    conn = store.get_connection(connection_id)
    if not conn:
        return False
    cfg = dict(conn.get("config") or {})
    cfg["live_enabled"] = bool(live)
    return bool(
        store.upsert_connection(
            kind=conn["kind"],
            label=conn["label"],
            account_ref=conn.get("account_ref"),
            conf=cfg,
            secret_enc=None,  # leave the stored token alone
            status=conn.get("status") or STATUS_DISCONNECTED,
            connection_id=connection_id,
        )
    )


def delete(connection_id: str) -> bool:
    return store.delete_connection(connection_id)


# ── test ──────────────────────────────────────────────────────────────────────


def test(connection_id: str) -> Tuple[bool, str]:
    """Verify a connection actually works, and record the verdict on the row.

    Only MCP is fully implemented here; the ad/social adapters land with their
    phases, and until then report honestly that they are unverified rather than
    claiming success.
    """
    conn = store.get_connection(connection_id)
    if not conn:
        return False, "Connection not found"

    kind = conn.get("kind")
    if kind == config.CONN_MCP:
        secret = secret_for(connection_id)
        headers = {}
        auth = (secret or {}).get("auth_header")
        if auth:
            headers["Authorization"] = str(auth)
        ok, message, tools = mcp_client.probe(conn.get("account_ref") or "", headers)
        store.set_connection_status(
            connection_id,
            STATUS_CONNECTED if ok else STATUS_ERROR,
            None if ok else message,
        )
        if ok:
            # Cache the tool names so the Connections screen can show what the
            # agents gained without re-probing on every page load.
            cfg = dict(conn.get("config") or {})
            cfg["tool_names"] = [t.get("name") for t in tools if t.get("name")]
            store.upsert_connection(
                kind=kind, label=conn["label"], account_ref=conn.get("account_ref"),
                conf=cfg, secret_enc=None, status=STATUS_CONNECTED,
                connection_id=connection_id,
            )
        return ok, message

    spec = KIND_SPECS.get(kind, {})
    if spec.get("secret_fields") and not conn.get("has_secret"):
        store.set_connection_status(connection_id, STATUS_ERROR, "No credentials stored")
        return False, "No credentials stored for this connection"

    if kind == config.CONN_FACEBOOK:
        return _test_facebook_page(connection_id, conn)

    if kind == config.CONN_INDIAMART:
        return _test_indiamart(connection_id)

    # Credentials are present but this kind has no live verifier yet. Mark it
    # connected so the row is usable, and say plainly that it is unverified.
    store.set_connection_status(connection_id, STATUS_CONNECTED, None)
    return True, (
        f"Credentials stored for {spec.get('label') or kind}. Not verified against "
        "the live API yet — that check arrives with this channel's adapter."
    )


def _test_facebook_page(connection_id: str, conn: dict) -> Tuple[bool, str]:
    """Ask Facebook whether this token can actually post to this Page.

    "The credentials are stored" is not the question anyone has — the question is
    "will the agent's post go out?". Two things answer it, and both are checked
    here rather than assumed:

      • `tasks` on the Page must include CREATE_CONTENT. That is Facebook's own
        statement of what this token may do, and it is what /{page_id}/photos
        enforces.
      • `pages_manage_posts` must be genuinely granted. Meta will happily show a
        consent screen and then withhold an advanced permission that has not
        passed App Review from anyone without a role on the app — so a
        successful-looking connection can still be unable to post.
    """
    from .channels import meta_graph
    from .channels.meta_graph import GraphError

    page_id = str(conn.get("account_ref") or "").strip()
    token = (secret_for(connection_id) or {}).get("access_token") or ""
    if not page_id or not token:
        store.set_connection_status(connection_id, STATUS_ERROR, "No Page ID or token")
        return False, "This connection has no Page ID or stored token."

    # NOTE: `tasks` is NOT a field on the Page node — asking for it there returns
    # "(#100) Tried accessing nonexisting field (tasks)". It exists only on the
    # /me/accounts edge, which needs the USER token we no longer hold once the
    # login is finished. So the live call verifies the token, and the task list
    # captured during OAuth (routes/marketing_oauth.py stores it on the
    # connection) supplies the capability.
    try:
        page = meta_graph.get(
            f"/{page_id}", token=token,
            params={"fields": "id,name"}, context="facebook page check",
        )
    except GraphError as exc:
        store.set_connection_status(connection_id, STATUS_ERROR, str(exc))
        return False, str(exc)

    name = page.get("name") or page_id
    tasks = [str(t).upper() for t in ((conn.get("config") or {}).get("tasks") or [])]

    if tasks and "CREATE_CONTENT" not in tasks:
        message = (
            f"“{name}” is reachable, but this token CANNOT post: Facebook granted "
            f"tasks {tasks} and publishing needs CREATE_CONTENT. Reconnect through "
            "Continue with Facebook and allow 'Create posts' for this Page."
        )
        store.set_connection_status(connection_id, STATUS_ERROR, message)
        return False, message

    if tasks:
        detail = "Facebook granted CREATE_CONTENT on this Page."
    else:
        # A manually pasted token carries no task list, so claiming it is verified
        # would be a guess. Say what is actually known.
        detail = (
            "The token is valid, but this connection has no recorded task list "
            "(it was entered by hand rather than through Continue with Facebook), "
            "so posting rights could not be confirmed in advance."
        )

    store.set_connection_status(connection_id, STATUS_CONNECTED, None)
    return True, (
        f"Connected to “{name}”. {detail} Switch it to Live when you want agents "
        "to publish there."
    )


def _test_indiamart(connection_id: str) -> Tuple[bool, str]:
    """Ask IndiaMART for a lead window and report what actually came back.

    A real call rather than "credentials stored": the key is the only thing that
    can be wrong, IndiaMART tells us plainly when it is, and a key that silently
    does not work looks identical to an account with no enquiries — which is the
    one failure nobody would think to investigate.

    The call goes through the same 5-minute lease the poller uses, so pressing
    Test cannot be the thing that gets the key locked out for 15 minutes.
    """
    from services import indiamart_leads

    ok, message = indiamart_leads.verify_key(connection_id)
    store.set_connection_status(
        connection_id, STATUS_CONNECTED if ok else STATUS_ERROR, None if ok else message
    )
    return ok, message


# ── MCP tool discovery for the runtime ────────────────────────────────────────


def mcp_clients() -> List[Tuple[Dict[str, Any], mcp_client.MCPClient]]:
    """Every connected MCP server, paired with a ready client.

    A server that fails to initialise is skipped and marked errored rather than
    taking the whole agent run down with it.
    """
    out: List[Tuple[Dict[str, Any], mcp_client.MCPClient]] = []
    for conn in store.list_connections(config.CONN_MCP, status=STATUS_CONNECTED):
        try:
            secret = secret_for(conn["id"])
            headers = {}
            if secret.get("auth_header"):
                headers["Authorization"] = str(secret["auth_header"])
            client = mcp_client.MCPClient(conn.get("account_ref") or "", headers=headers)
            client.initialize()
            out.append((conn, client))
        except Exception as exc:
            logger.warning(
                "marketing: MCP server %s unavailable (%s)", conn.get("label"), exc
            )
            store.set_connection_status(conn["id"], STATUS_ERROR, str(exc))
    return out
