"""
services/marketing/mcp_client.py
────────────────────────────────
A minimal Model Context Protocol client, so an admin can point the agents at an
MCP server from the Connections screen and its tools appear in the agent's tool
list.

Scope, deliberately narrow
  • REMOTE servers only, over HTTP (the Streamable HTTP transport, including the
    text/event-stream responses servers may reply with). stdio servers are not
    supported and are not a gap: a stdio server means spawning a subprocess on
    the production VM, which is not something a web UI should be able to do.
  • Three calls of the protocol — `initialize`, `tools/list`, `tools/call`. That
    is everything the agent runtime consumes. Resources, prompts and sampling are
    not implemented.

Why hand-rolled instead of the official `mcp` SDK: the SDK is an async-first
package with its own transport stack, and this codebase's rule (stated in
requirements.txt and the reels commit) is that a feature ships without new pip
deps where it reasonably can. This is ~200 lines against `requests`, which is
already pinned, and runs synchronously inside the worker thread that needs it.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

import requests

from . import config

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "fastorderlogic-marketing", "version": "1.0.0"}


class MCPError(RuntimeError):
    """Any failure talking to an MCP server. Carries a human-readable reason."""


class MCPClient:
    """One connection to one remote MCP server.

    Not thread-safe by design — the worker creates one per call site. Sessions
    are cheap: a single `initialize` round trip.
    """

    def __init__(
        self,
        base_url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: int = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise MCPError(
                f"MCP server URL must start with http:// or https:// (got {base_url!r})"
            )
        self.timeout = timeout or config.MCP_TIMEOUT_SECONDS
        self._headers = {
            "Content-Type": "application/json",
            # Servers pick their transport from Accept; offering both lets a
            # Streamable-HTTP server reply with either JSON or an SSE stream.
            "Accept": "application/json, text/event-stream",
            **(headers or {}),
        }
        self._session_id: Optional[str] = None
        self._next_id = 0
        self._lock = threading.Lock()

    # ── transport ────────────────────────────────────────────────────────────

    def _rpc_id(self) -> int:
        with self._lock:
            self._next_id += 1
            return self._next_id

    @staticmethod
    def _parse_sse(body: str) -> Optional[dict]:
        """Pull the first JSON payload out of an SSE response body.

        A Streamable HTTP server may answer a POST with `text/event-stream`
        containing one `data:` line per message; we want the first one that
        parses as a JSON-RPC envelope.
        """
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if not chunk or chunk == "[DONE]":
                continue
            try:
                parsed = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
        return None

    def _post(self, method: str, params: Optional[dict] = None) -> dict:
        payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id(),
            "method": method,
            "params": params or {},
        }
        headers = dict(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            resp = requests.post(
                self.base_url, json=payload, headers=headers, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise MCPError(f"{method}: could not reach MCP server ({exc})") from exc

        # The server assigns a session on initialize; carry it on every later call.
        session = resp.headers.get("Mcp-Session-Id")
        if session:
            self._session_id = session

        if resp.status_code >= 400:
            raise MCPError(
                f"{method}: MCP server returned HTTP {resp.status_code} — "
                f"{resp.text[:300]}"
            )

        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in content_type:
            body = self._parse_sse(resp.text)
            if body is None:
                raise MCPError(f"{method}: MCP server sent an empty event stream")
        else:
            try:
                body = resp.json()
            except ValueError as exc:
                raise MCPError(
                    f"{method}: MCP server sent a non-JSON response — {resp.text[:200]}"
                ) from exc

        if not isinstance(body, dict):
            raise MCPError(f"{method}: unexpected MCP envelope {str(body)[:200]}")
        if body.get("error"):
            err = body["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise MCPError(f"{method}: {message}")
        return body.get("result") or {}

    def _notify(self, method: str, params: Optional[dict] = None) -> None:
        """Fire-and-forget notification (no id, no response expected)."""
        headers = dict(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            requests.post(
                self.base_url,
                json={"jsonrpc": "2.0", "method": method, "params": params or {}},
                headers=headers,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            # A server that rejects the notification still works for tools/list.
            logger.debug("mcp: notification %s failed (%s)", method, exc)

    # ── protocol ─────────────────────────────────────────────────────────────

    def initialize(self) -> Dict[str, Any]:
        result = self._post(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "clientInfo": CLIENT_INFO,
            },
        )
        # Required by the spec before any other request.
        self._notify("notifications/initialized")
        return result

    def list_tools(self) -> List[Dict[str, Any]]:
        """Every tool the server exposes, following `nextCursor` pagination."""
        tools: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(10):  # bounded: a server paginating forever is a bug
            params = {"cursor": cursor} if cursor else {}
            result = self._post("tools/list", params)
            batch = result.get("tools") or []
            if isinstance(batch, list):
                tools.extend(t for t in batch if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not cursor or len(tools) >= config.MCP_MAX_TOOLS_PER_SERVER:
                break
        return tools[: config.MCP_MAX_TOOLS_PER_SERVER]

    def call_tool(self, name: str, arguments: Optional[dict] = None) -> str:
        """Invoke one tool and flatten its content blocks to text for the model."""
        result = self._post("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            return f"Tool error: {_flatten_content(result.get('content'))}"
        structured = result.get("structuredContent")
        if structured is not None:
            return json.dumps(structured, ensure_ascii=False, default=str)
        return _flatten_content(result.get("content"))


def _flatten_content(content: Any) -> str:
    """MCP returns a list of typed blocks; the model wants a string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    parts: List[str] = []
    for block in content or []:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append(str(block.get("text") or ""))
        elif btype in {"image", "audio"}:
            # Never inline base64 blobs into a prompt — that is pure token burn.
            parts.append(f"[{btype} content omitted: {block.get('mimeType') or 'unknown'}]")
        elif btype == "resource":
            resource = block.get("resource") or {}
            parts.append(str(resource.get("text") or resource.get("uri") or ""))
        else:
            parts.append(json.dumps(block, ensure_ascii=False, default=str))
    return "\n".join(p for p in parts if p).strip()


# ── convenience used by connections.py / the tool registry ────────────────────


def probe(base_url: str, headers: Optional[Dict[str, str]] = None) -> Tuple[bool, str, List[Dict[str, Any]]]:
    """Try to connect and list tools. Returns (ok, message, tools).

    Used by the Connections screen's "Test" button, so an admin finds out the URL
    or token is wrong at setup time rather than mid-run.
    """
    try:
        client = MCPClient(base_url, headers=headers)
        info = client.initialize()
        tools = client.list_tools()
        server = (info.get("serverInfo") or {}).get("name") or "MCP server"
        return True, f"Connected to {server} — {len(tools)} tool(s)", tools
    except MCPError as exc:
        return False, str(exc), []
    except Exception as exc:  # noqa: BLE001 — surface anything to the admin
        return False, f"Unexpected error: {exc}", []
