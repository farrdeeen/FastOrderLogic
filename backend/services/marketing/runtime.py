"""
services/marketing/runtime.py
─────────────────────────────
The agent loop: model → tool calls → results → model, until the model answers in
prose or the hop budget runs out.

Three properties this is built around.

1. The model is resolved per call, not per process.
   services/ai_service.py reads OPENROUTER_MODEL once at import, so changing the
   chat model needs a restart. Here `agents.model_for()` reads through the brain
   version stamp, so switching an agent to a different OpenRouter slug from the
   UI takes effect on its very next run, on every gunicorn worker.

2. Money is guarded before each hop and recorded after it.
   `wallet.guard()` runs before every request, not just at the start: a long tool
   loop that crosses the ceiling mid-run stops there rather than finishing on the
   store's money. Every hop writes a ledger row, so a run that dies halfway is
   still accounted for.

3. Nothing outward happens here.
   The loop only ever calls tools.dispatch(), and the autonomy gate lives inside
   it. There is no path from this module to Meta, Instagram or an image model
   that skips that check.

Transport is `requests` rather than httpx: this runs inside the worker's thread
pool, where synchronous is simpler and matches services/reels/openrouter.py.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

from . import agents as agent_registry
from . import config, connections, tools, wallet

logger = logging.getLogger(__name__)


class AgentError(RuntimeError):
    """The run could not be completed. The message is shown to the admin.

    `transient` says whether a retry could succeed, and is set at the raise site
    rather than guessed from the message. A wallet halt carries the admin's own
    kill-switch reason ("paused over the weekend"), so keyword matching on the
    text silently marks work permanently failed that should simply have waited.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


@dataclass
class AgentRun:
    agent: str
    model: str
    reply: str = ""
    hops: int = 0
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    cost_inr: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    halted: bool = False
    halt_reason: str = ""


# ── MCP tools ─────────────────────────────────────────────────────────────────

_MCP_PREFIX = "mcp__"


def _mcp_toolset() -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Discover connected MCP servers' tools, namespaced so they can't collide
    with (or shadow) a built-in tool name."""
    schemas: List[Dict[str, Any]] = []
    handlers: Dict[str, Any] = {}
    for conn, client in connections.mcp_clients():
        label = "".join(
            ch if ch.isalnum() else "_" for ch in str(conn.get("label") or "mcp")
        ).strip("_").lower() or "mcp"
        allowlist = set((conn.get("config") or {}).get("tool_allowlist") or [])
        try:
            discovered = client.list_tools()
        except Exception as exc:
            logger.warning("marketing: tools/list failed for %s (%s)", label, exc)
            continue
        for tool in discovered:
            raw_name = tool.get("name")
            if not raw_name or (allowlist and raw_name not in allowlist):
                continue
            qualified = f"{_MCP_PREFIX}{label}__{raw_name}"[:64]
            schemas.append({
                "type": "function",
                "function": {
                    "name": qualified,
                    "description": (tool.get("description") or f"{raw_name} via {label}")[:1024],
                    "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
                },
            })
            handlers[qualified] = (client, raw_name)
    return schemas, handlers


# ── the loop ──────────────────────────────────────────────────────────────────


def _post_completion(model: str, messages: List[dict], tool_schemas: List[dict]) -> dict:
    if not config.OPENROUTER_API_KEY:
        raise AgentError(
            "OPENROUTER_API_KEY is not set on the server, so no agent can run."
        )
    payload: Dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.3}
    if tool_schemas:
        payload["tools"] = tool_schemas
        payload["tool_choice"] = "auto"
    try:
        resp = requests.post(
            f"{config.OPENROUTER_BASE_URL}{config.CHAT_ENDPOINT}",
            headers={
                "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=config.HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise AgentError(f"Could not reach OpenRouter: {exc}", transient=True) from exc

    if resp.status_code == 429:
        raise AgentError("OpenRouter rate-limited this run. It will be retried.",
                         transient=True)
    if resp.status_code >= 400:
        # OpenRouter answers 404 "No endpoints found that support tool use" when
        # the chosen slug has no provider that accepts `tools`. The raw body sends
        # the reader after the tool it happens to name ("try disabling
        # get_sales_overview"), which is the wrong fix — the tools are fine, the
        # model cannot call any of them. Say what actually has to change.
        if resp.status_code == 404 and "support tool use" in resp.text:
            raise AgentError(
                f"'{model}' cannot call tools on OpenRouter, so this agent has no "
                "way to read the catalogue or queue work. Pick a tool-capable "
                "model in the agent's settings (the picker lists only those)."
            )
        raise AgentError(
            f"OpenRouter returned HTTP {resp.status_code}: {resp.text[:300]}"
        )
    try:
        return resp.json()
    except ValueError as exc:
        raise AgentError(f"OpenRouter sent a non-JSON response: {resp.text[:200]}") from exc


def _parse_args(raw: Any) -> Dict[str, Any]:
    """Tool arguments arrive as a JSON string and are not always valid JSON."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except (json.JSONDecodeError, TypeError):
        return {}


def run_agent(
    agent: str,
    task: str,
    *,
    work_id: Optional[str] = None,
    actor: str = "",
    extra_context: str = "",
) -> AgentRun:
    """Run one agent against one task and return what happened.

    Raises AgentError for conditions the caller should surface (agent disabled,
    wallet halted before the first hop, OpenRouter unreachable). Tool failures are
    not errors — they are fed back to the model, which can adapt.
    """
    if agent not in config.AGENT_IDS:
        raise AgentError(f"Unknown agent '{agent}'")
    if not agent_registry.is_enabled(agent):
        raise AgentError(f"{agent_registry.display_name(agent)} is switched off.",
                         transient=True)

    model = agent_registry.model_for(agent)
    run = AgentRun(agent=agent, model=model)

    # Fail before the first token if the wallet is already stopped.
    try:
        wallet.guard(agent)
    except wallet.WalletHalted as exc:
        raise AgentError(str(exc), transient=True) from exc

    mcp_schemas, mcp_handlers = _mcp_toolset()
    tool_schemas = tools.schema_for(agent) + mcp_schemas
    ctx = tools.ToolContext(agent=agent, work_id=work_id, actor=actor)

    system = agent_registry.system_prompt_for(agent)
    autonomy = agent_registry.autonomy_for(agent)
    if autonomy != config.AUTONOMY_AUTO:
        # Tell the model the truth about its own permissions. The gate enforces
        # this regardless, but a model that knows it will be queued writes better
        # proposals than one that thinks it is publishing.
        system += (
            "\n\nYou are currently set to REQUIRE APPROVAL. Anything you create, "
            "schedule or launch will be held for a super admin to sign off. Make "
            "your proposals complete and self-explanatory, and do not retry a call "
            "that comes back queued."
        )
    if extra_context:
        system += f"\n\n{extra_context}"

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": task},
    ]

    for hop in range(config.MAX_TOOL_HOPS):
        try:
            wallet.guard(agent)
        except wallet.WalletHalted as exc:
            run.halted, run.halt_reason = True, str(exc)
            logger.warning("marketing: %s halted mid-run — %s", agent, exc)
            break

        started = time.monotonic()
        data = _post_completion(model, messages, tool_schemas)
        run.hops = hop + 1

        usage = data.get("usage") or {}
        event_id = wallet.record_llm_usage(
            agent=agent, model=model, usage=usage, work_id=work_id,
            reported_cost_usd=usage.get("cost"),
        )
        run.tokens_in += int(usage.get("prompt_tokens") or 0)
        run.tokens_out += int(usage.get("completion_tokens") or 0)

        choices = data.get("choices") or []
        message = (choices[0].get("message") if choices else {}) or {}
        tool_calls = message.get("tool_calls") or []

        logger.info(
            "marketing: %s hop %s (%s) — %s tool call(s) in %.1fs",
            agent, run.hops, model, len(tool_calls), time.monotonic() - started,
        )

        if not tool_calls:
            content = message.get("content") or ""
            if isinstance(content, list):  # some models return content blocks
                content = "\n".join(
                    str(part.get("text") or "") if isinstance(part, dict) else str(part)
                    for part in content
                )
            run.reply = str(content).strip()
            break

        # Echo the assistant turn back verbatim — the tool results that follow are
        # only valid as replies to these exact tool_call ids.
        messages.append({
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": tool_calls,
        })

        for call in tool_calls:
            fn = (call or {}).get("function") or {}
            name = fn.get("name") or ""
            args = _parse_args(fn.get("arguments"))

            if name in mcp_handlers:
                client, raw_name = mcp_handlers[name]
                try:
                    result = client.call_tool(raw_name, args)
                except Exception as exc:  # noqa: BLE001
                    result = f"MCP tool '{raw_name}' failed: {exc}"
            else:
                result = tools.dispatch(name, args, ctx)

            run.tool_calls.append({"name": name, "arguments": args, "result": result[:500]})
            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id"),
                "name": name,
                "content": result,
            })
    else:
        # Loop exhausted without the model settling on an answer.
        run.reply = run.reply or (
            f"Stopped after {config.MAX_TOOL_HOPS} tool rounds without a final "
            "answer. The work that was queued along the way is still on the board."
        )

    run.cost_inr = _run_cost(run)
    return run


def rewrite_caption(caption: str, language_name: str) -> str:
    """Rewrite one caption in another language, keeping everything that is not prose.

    Used by the post preview's language switch, so it is a single completion with
    no tools — the copy already exists and every fact in it was checked when it
    was written. Re-running the agent would risk changing the claims as well as
    the language.

    Hashtags, emoji, the product name and the order URL are held fixed: they are
    identifiers, not sentences, and a translated hashtag reaches nobody while a
    translated URL 404s.
    """
    system = (
        "You rewrite Indian e-commerce social captions from one language into "
        "another. Keep the meaning, the structure, the line breaks, the emoji and "
        "the ✅ bullet markers exactly as they are.\n"
        "Do NOT translate: product names, model numbers, brand names, URLs, or "
        "hashtags — reproduce those characters for character. You may ADD a few "
        "hashtags in the target language, but keep every original one.\n"
        "Do not add a price, a claim or a fact that is not already in the text. "
        "Return only the rewritten caption, with no preamble or explanation."
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": f"Rewrite this caption in {language_name}:\n\n{caption}"},
    ]
    model = agent_registry.model_for(config.AGENT_SOCIAL)

    # Billed to the Social Media Manager, because this is its copy being reworked
    # and the wallet should show it under the agent whose output it is.
    try:
        wallet.guard(config.AGENT_SOCIAL)
    except wallet.WalletHalted as exc:
        raise AgentError(str(exc), transient=True) from exc

    data = _post_completion(model, messages, [])
    wallet.record_llm_usage(
        agent=config.AGENT_SOCIAL, model=model, usage=data.get("usage") or {},
        work_id=None, reported_cost_usd=(data.get("usage") or {}).get("cost"),
    )
    choices = data.get("choices") or []
    message = (choices[0].get("message") if choices else {}) or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "\n".join(
            str(part.get("text") or "") if isinstance(part, dict) else str(part)
            for part in content
        )
    rewritten = str(content).strip()
    if not rewritten:
        raise AgentError(f"{model} returned an empty caption.")
    return rewritten


def _run_cost(run: AgentRun) -> float:
    """What this run cost, from the tokens it actually used."""
    usd = (
        run.tokens_in / 1_000_000 * config.FALLBACK_COST_IN_PER_M
        + run.tokens_out / 1_000_000 * config.FALLBACK_COST_OUT_PER_M
    )
    return config.usd_to_inr(usd)


# ── model catalogue (for the settings drawer) ─────────────────────────────────


def list_models() -> List[Dict[str, Any]]:
    """OpenRouter's live text-model catalogue, for the per-agent model picker.

    Hermes models are surfaced first because they are the house default for
    tool-calling; everything else follows alphabetically.
    """
    if not config.OPENROUTER_API_KEY:
        raise AgentError("OPENROUTER_API_KEY is not set on the server.")
    try:
        resp = requests.get(
            f"{config.OPENROUTER_BASE_URL}{config.MODELS_ENDPOINT}",
            headers={"Authorization": f"Bearer {config.OPENROUTER_API_KEY}"},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as exc:
        raise AgentError(f"Could not fetch the model list: {exc}") from exc

    models = []
    for item in payload.get("data") or []:
        model_id = item.get("id")
        if not model_id:
            continue
        pricing = item.get("pricing") or {}
        models.append({
            "id": model_id,
            "name": item.get("name") or model_id,
            "context_length": item.get("context_length"),
            "prompt_usd_per_m": _per_million(pricing.get("prompt")),
            "completion_usd_per_m": _per_million(pricing.get("completion")),
            "supports_tools": "tools" in (item.get("supported_parameters") or []),
            "is_hermes": "hermes" in model_id.lower(),
        })
    models.sort(key=lambda m: (not m["is_hermes"], m["id"]))
    return models


def _per_million(value: Any) -> Optional[float]:
    """OpenRouter quotes price per token as a string; per-million reads better."""
    try:
        return round(float(value) * 1_000_000, 4)
    except (TypeError, ValueError):
        return None
