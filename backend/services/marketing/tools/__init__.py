"""
services/marketing/tools
────────────────────────
The tool registry the agents call through, and the autonomy gate.

This is the first real tool-calling in the codebase. Everywhere else (see
services/ai_service.py) the model returns structured JSON that Python then
branches on; here the model genuinely asks for a tool and gets a result back.

The autonomy gate
  Exactly one place decides whether an agent may act on the world:
  `dispatch()`. Any tool marked `outward=True` is intercepted when the agent's
  dial is not 'auto' — it becomes a pending_approval row in mkt_work and the
  model is told, truthfully, that a human has to sign it off. No adapter can
  bypass this, because no adapter is reachable except through dispatch().

  That matters more than it sounds: it means the dial in the UI is not advice to
  the model (which could ignore it) but a hard property of the runtime.

Tool results are strings. Anything longer than MAX_TOOL_RESULT_CHARS is truncated
with a marker, so one chatty tool can't blow the context window and the budget.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import agents as agent_registry
from .. import config, store

logger = logging.getLogger(__name__)


@dataclass
class ToolContext:
    """Everything a handler may need about the run it is part of."""

    agent: str
    work_id: Optional[str] = None
    actor: str = ""  # Clerk user id of whoever started the run, when known
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any], ToolContext], Any]
    agents: Tuple[str, ...]
    # outward=True means "this spends money, publishes, or otherwise touches the
    # world". These are the ones the autonomy dial gates.
    outward: bool = False
    # What lands in mkt_work when the gate intercepts an outward call.
    creates_kind: Optional[str] = None
    approval_title: Optional[str] = None
    # House rules applied to the model's arguments before anything else sees
    # them — the approval gate included.
    #
    # It has to run here rather than inside the handler, because for an agent on
    # 'approve' the handler never runs at all: dispatch intercepts the call and
    # the RAW arguments become the pending row (see _queue_for_approval). Three
    # of the four agents default to 'approve', so a rule enforced only in the
    # handler is a rule that is off by default — which is how a post the admin
    # approved for two platforms went out on one.
    normalise: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    # Pre-flight checks, run before the gate for the same reason `normalise` is.
    # Returns an error string to hand back to the model, or None to proceed.
    #
    # Validation that lived only in the handler was validation that did not run
    # for an agent on 'approve'. The Social Media Manager was asked to post a
    # product and passed `creative_id: "107"` — the PRODUCT id. The handler's
    # "no creative found with id 107" check never fired, so a post with no image
    # was queued for a human to approve; it would have failed on Instagram, which
    # has no text-only post, and published as bare text on Facebook.
    validate: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None


_REGISTRY: Dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in _REGISTRY:
        raise ValueError(f"duplicate marketing tool: {tool.name}")
    _REGISTRY[tool.name] = tool
    return tool


def get(name: str) -> Optional[Tool]:
    return _REGISTRY.get(name)


def all_tools() -> Dict[str, Tool]:
    return dict(_REGISTRY)


def tools_for(agent: str) -> List[Tool]:
    return [t for t in _REGISTRY.values() if agent in t.agents]


def schema_for(agent: str) -> List[Dict[str, Any]]:
    """The OpenAI/OpenRouter `tools` array for one agent."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools_for(agent)
    ]


# ── dispatch + the gate ───────────────────────────────────────────────────────


def _truncate(value: Any) -> str:
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            value = str(value)
    limit = config.MAX_TOOL_RESULT_CHARS
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n…[truncated at {limit} characters]"


def _subject_of(args: Dict[str, Any]) -> str:
    """What a gated call is *about*, for the row's title.

    Without this every held creative is titled "Creative awaiting approval" —
    identical for all of them. That is unreadable on the Content tab, and it also
    starved the Social Media Manager: asked to post the latest creative, it found
    a row whose title named no product, could not tell which creative it was, and
    burned its whole hop budget searching instead of posting.
    """
    for key in ("product", "name", "title", "objective", "caption"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:120]
    return ""


def _queue_for_approval(tool: Tool, args: Dict[str, Any], ctx: ToolContext) -> str:
    """Turn a blocked outward call into a reviewable row and tell the model."""
    base = tool.approval_title or f"{tool.name} (awaiting approval)"
    subject = _subject_of(args)
    title = f"{base}: {subject}" if subject else base
    work_id = store.create_work(
        kind=tool.creates_kind or config.KIND_TASK,
        agent=ctx.agent,
        title=title[:200],
        status=config.STATUS_PENDING_APPROVAL,
        payload={
            "tool": tool.name,
            "arguments": args,
            "requested_by": ctx.actor or "agent",
        },
        parent_id=ctx.work_id,
    )
    if not work_id:
        return (
            "Could not queue this for approval (the database was unavailable). "
            "Nothing was actioned."
        )
    return (
        f"Queued for approval as {work_id}. {agent_registry.display_name(ctx.agent)} "
        "is set to require sign-off, so nothing has been published, launched or "
        "charged. A super admin will approve or reject it in the Marketing tab. "
        "Continue with the rest of your plan; do not retry this call."
    )


def dispatch(name: str, args: Dict[str, Any], ctx: ToolContext) -> str:
    """Run one tool call. Always returns a string for the model — a failure is
    reported to the model rather than raised, so one bad call doesn't abort a run
    the agent could still finish usefully."""
    tool = _REGISTRY.get(name)
    if tool is None:
        return f"No such tool '{name}'. Use only the tools you were given."

    if ctx.agent not in tool.agents:
        return (
            f"'{name}' is not available to {agent_registry.display_name(ctx.agent)}. "
            "Delegate to the agent that owns it instead."
        )

    args = dict(args or {})
    if tool.normalise is not None:
        try:
            args = tool.normalise(args)
        except Exception:  # noqa: BLE001 — a house rule must never break the run
            logger.exception("marketing: normalise failed for %s", name)

    # Refuse before the gate, so a call that cannot succeed never becomes a row
    # a human is asked to approve. The model is told why and can correct itself
    # within the same run.
    if tool.validate is not None:
        try:
            problem = tool.validate(args)
        except Exception:  # noqa: BLE001
            logger.exception("marketing: validate failed for %s", name)
            problem = None
        if problem:
            logger.info("marketing: refused %s for %s — %s", name, ctx.agent, problem)
            return problem

    # ── the gate ──
    if tool.outward and agent_registry.requires_approval(ctx.agent):
        logger.info(
            "marketing: gated %s for %s (autonomy=%s)",
            name, ctx.agent, agent_registry.autonomy_for(ctx.agent),
        )
        return _queue_for_approval(tool, args, ctx)

    try:
        return _truncate(tool.handler(args, ctx))
    except Exception as exc:  # noqa: BLE001
        logger.warning("marketing: tool %s failed: %s", name, exc, exc_info=True)
        return f"Tool '{name}' failed: {exc}"


# Importing the modules is what registers their tools. Kept at the bottom so the
# registry helpers above are defined before the handlers reference them.
from . import analytics  # noqa: E402,F401  (side-effect import)
from . import workflow  # noqa: E402,F401  (side-effect import)
