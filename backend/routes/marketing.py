"""
routes/marketing.py
───────────────────
Super-admin API for the marketing agent suite. Every route is gated by
require_marketing at the router level — hiding a nav item is not access
control, so the server enforces it too (same reasoning as routes/reels.py).

Endpoints
    GET    /marketing/config                    — agents, kinds, statuses, flags
    GET    /marketing/agents                    — live per-agent config
    PUT    /marketing/agents/{id}               — model / autonomy / prompt / cap
    POST   /marketing/agents/{id}/reset         — back to shipped defaults
    POST   /marketing/agents/{id}/run           — run one agent now, ad hoc
    GET    /marketing/models                    — OpenRouter text-model catalogue
    GET    /marketing/products                  — catalogue, for the product picker
    GET    /marketing/wallet                    — spend, ceiling, breakdown
    PUT    /marketing/wallet                    — ceiling, kill switch, caps
    GET    /marketing/work                      — the board
    GET    /marketing/work/{id}                 — one item
    POST   /marketing/work/{id}/approve         — release a gated action
    GET    /marketing/work/{id}/image-prompt    — the prompt a creative will render from
    PUT    /marketing/work/{id}/image-prompt    — edit it before approving
    PUT    /marketing/work/{id}/campaign        — edit budget/objective before authorising
    POST   /marketing/work/{id}/reject          — decline it
    DELETE /marketing/work/{id}                 — remove an item
    GET    /marketing/connections               — accounts + MCP servers
    GET    /marketing/connections/kinds         — what can be connected
    POST   /marketing/connections               — create / update
    POST   /marketing/connections/{id}/test     — verify it works
    POST   /marketing/connections/{id}/live     — draft ⇄ live toggle
    DELETE /marketing/connections/{id}          — remove
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional, Set

from fastapi import (
    APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile,
    WebSocket, WebSocketDisconnect,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from auth.clerk_auth import require_marketing, require_super_admin
from database import get_db
from services.marketing import (
    agents as agent_registry,
    config,
    connections,
    crypto,
    manager,
    products,
    runtime,
    store,
    wallet,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/marketing",
    tags=["Marketing"],
    dependencies=[Depends(require_marketing)],
)


def _actor(user: dict) -> str:
    return str((user or {}).get("sub") or (user or {}).get("user_id") or "")[:64]


# ── Live board updates ────────────────────────────────────────────────────────
# The Marketing tab used to need a manual refresh to see an agent finish, which
# makes a working agent look broken. Pushing the change is not as simple as
# broadcasting from whoever did the work: the backend runs several gunicorn
# workers, and the browser is holding a socket to one of them while the agent ran
# in another. A counter in MySQL is the only thing all of them can see.
#
#   1. every mkt_work write bumps mkt_meta.version (services/marketing/store.py);
#   2. the writing worker rings its own clients immediately (0 ms);
#   3. a watcher on every other worker notices the counter move and rings theirs;
#   4. a client whose websocket cannot connect falls back to polling /version.
#
# Step 4 is not hypothetical — the Apache vhost needs an explicit ProxyPass for
# each websocket path, and until one is added for this route every client takes
# the polling path. It stays correct either way, just less instant.
#
# The socket is unauthenticated and carries ONLY a version number, exactly like
# the orders and wholesale-price hubs, so it leaks nothing. Clients refetch the
# board through the authenticated REST endpoints.

BOARD_WATCH_SECONDS = max(
    0.5, float(os.getenv("MKT_BOARD_WATCH_SECONDS", "2") or 2)
)

# No router-level auth here: a browser websocket cannot send a bearer header, and
# there is nothing on this socket worth protecting.
ws_router = APIRouter(prefix="/marketing", tags=["Marketing"])


class BoardHub:
    def __init__(self) -> None:
        self.clients: Set[WebSocket] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        # Highest version this worker has already announced, so the watcher does
        # not re-broadcast a change its own request path just pushed.
        self.last_seen: int = 0

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        self.clients.add(websocket)
        await websocket.send_json(
            {"type": "marketing_connected", "version": self.last_seen}
        )

    def disconnect(self, websocket: WebSocket) -> None:
        self.clients.discard(websocket)

    async def broadcast(self, payload: dict) -> None:
        dead = []
        for websocket in list(self.clients):
            try:
                await websocket.send_json(payload)
            except Exception:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)


board_hub = BoardHub()


def notify_board_change(version: int) -> None:
    """Ring this worker's clients now. Other workers pick it up from the counter.

    Called from services/marketing/store.py on every write, which runs in the
    worker's thread pool rather than the event loop — hence run_coroutine_threadsafe.
    """
    if version > board_hub.last_seen:
        board_hub.last_seen = version
    if not board_hub.clients:
        return
    loop = board_hub.loop
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(
            board_hub.broadcast({"type": "marketing_changed", "version": version}),
            loop,
        )


async def _watch_board_version() -> None:
    """Notice work done on other workers and ring this worker's clients.

    Only probes while someone is connected, so an idle worker costs nothing.
    """
    while True:
        try:
            await asyncio.sleep(BOARD_WATCH_SECONDS)
            if not board_hub.clients:
                continue
            version = await asyncio.to_thread(store.board_version)
            if version > board_hub.last_seen:
                board_hub.last_seen = version
                await board_hub.broadcast(
                    {"type": "marketing_changed", "version": version}
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - the watcher must never die
            logger.warning("marketing: board watcher error: %s", exc)


_BOARD_WATCHER: Optional[asyncio.Task] = None


def start_marketing_board_watcher() -> None:
    global _BOARD_WATCHER
    if _BOARD_WATCHER and not _BOARD_WATCHER.done():
        return
    try:
        _BOARD_WATCHER = asyncio.get_event_loop().create_task(_watch_board_version())
        logger.info("marketing: board watcher started (%.1fs)", BOARD_WATCH_SECONDS)
    except RuntimeError:
        logger.warning("marketing: no running loop — board watcher not started")


@ws_router.websocket("/ws")
async def marketing_ws(websocket: WebSocket):
    await board_hub.connect(websocket)
    try:
        while True:
            # Nothing is expected from the client; this keeps the socket open and
            # gives us a clean disconnect signal.
            await websocket.receive_text()
    except WebSocketDisconnect:
        board_hub.disconnect(websocket)
    except Exception:
        board_hub.disconnect(websocket)


@router.get("/version")
def get_board_version(_=Depends(require_marketing)):
    """Polling fallback for clients that cannot hold a websocket."""
    return {"version": store.board_version()}


# ── Config ────────────────────────────────────────────────────────────────────


@router.get("/config")
def marketing_config(_=Depends(require_marketing)):
    """Everything the UI needs to render itself without hardcoding vocabulary."""
    return {
        "agents": agent_registry.describe(),
        "autonomy_levels": list(config.AUTONOMY_LEVELS),
        "work_kinds": list(config.WORK_KINDS),
        "work_statuses": list(config.WORK_STATUSES),
        "connection_kinds": connections.describe_kinds(),
        "default_model": config.DEFAULT_AGENT_MODEL,
        "image_model": config.DEFAULT_IMAGE_MODEL,
        # So the Content tab can price "Approve & generate" without asking per
        # row — an image is a flat charge, so one number serves every card.
        "image_cost_inr": round(config.usd_to_inr(config.IMAGE_COST_USD), 2),
        "max_tool_hops": config.MAX_TOOL_HOPS,
        "secrets_configured": crypto.available(),
        "openrouter_configured": bool(config.OPENROUTER_API_KEY),
        "worker_enabled": config.WORKER_ENABLED,
        "manager_hour": config.MANAGER_HOUR,
    }


# ── Agents ────────────────────────────────────────────────────────────────────


class AgentUpdate(BaseModel):
    model: Optional[str] = None
    autonomy: Optional[str] = None
    enabled: Optional[bool] = None
    system_prompt: Optional[str] = None
    daily_cap_inr: Optional[float] = None


@router.get("/agents")
def list_agents(_=Depends(require_marketing)):
    return {"agents": agent_registry.describe()}


@router.put("/agents/{agent_id}")
def update_agent(agent_id: str, body: AgentUpdate, _=Depends(require_marketing)):
    if agent_id not in config.AGENT_IDS:
        raise HTTPException(status_code=404, detail=f"Unknown agent '{agent_id}'")
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to update")
    if "autonomy" in patch and patch["autonomy"] not in config.AUTONOMY_LEVELS:
        raise HTTPException(
            status_code=400,
            detail=f"autonomy must be one of: {', '.join(config.AUTONOMY_LEVELS)}",
        )
    updated = agent_registry.update_agent(agent_id, patch)
    if updated is None:
        raise HTTPException(status_code=500, detail="Could not save the agent settings")
    return {"agent": agent_id, "config": updated}


@router.post("/agents/{agent_id}/reset")
def reset_agent(agent_id: str, _=Depends(require_marketing)):
    if agent_id not in config.AGENT_IDS:
        raise HTTPException(status_code=404, detail=f"Unknown agent '{agent_id}'")
    return {"agent": agent_id, "config": agent_registry.reset_agent(agent_id)}


@router.get("/products")
def list_catalogue_products(
    query: str = "", limit: int = 24, _=Depends(require_marketing)
):
    """The catalogue the admin picks from when briefing an agent.

    Reads services/marketing/products.py — the same module behind the agents'
    `list_products` tool, so what a human can select is exactly what the agent
    can see.
    """
    return {"products": products.search(query, limit=limit)}


class AgentRunRequest(BaseModel):
    instruction: str
    run_now: bool = False
    # Products the admin picked in the UI. Resolved server-side against the
    # catalogue rather than trusted from the browser: the whole point of the
    # picker is that the agent works from verified products, so accepting names
    # or prices from the client would give that away.
    product_ids: List[int] = []


@router.post("/agents/{agent_id}/run")
def run_agent_now(
    agent_id: str, body: AgentRunRequest, user=Depends(require_marketing)
):
    """Give an agent a one-off instruction.

    Queued by default so it goes through the same worker, claim and wallet path
    as everything else. `run_now=true` runs it inline — handy for trying a prompt,
    but it blocks the request for as long as the agent takes.
    """
    if agent_id not in config.AGENT_IDS:
        raise HTTPException(status_code=404, detail=f"Unknown agent '{agent_id}'")
    instruction = (body.instruction or "").strip()
    if not instruction:
        raise HTTPException(status_code=400, detail="An instruction is required")
    if not agent_registry.is_enabled(agent_id):
        raise HTTPException(
            status_code=409,
            detail=f"{agent_registry.display_name(agent_id)} is switched off",
        )

    # Validated now so a bad id fails at the click, not silently an hour later in
    # the worker. Only the ids and a light row are stored: the ids are what pin
    # the selection, and re-reading the full catalogue record at run time keeps
    # mkt_work rows small instead of freezing every spec and benefit into each one.
    selected = products.by_ids(body.product_ids)
    if body.product_ids and not selected:
        raise HTTPException(
            status_code=400,
            detail="None of the selected products are in the visible catalogue.",
        )
    selected_ids = [item["product_id"] for item in selected]

    work_id = store.create_work(
        kind=config.KIND_TASK,
        agent=agent_id,
        title=instruction[:200],
        status=config.STATUS_QUEUED,
        payload={"instruction": instruction, "summary": instruction[:200],
                 "requested_by": _actor(user), "source": "manual",
                 "product_ids": selected_ids, "products": selected},
    )
    if not work_id:
        raise HTTPException(status_code=500, detail="Could not queue the task")

    if not body.run_now:
        return {"work_id": work_id, "status": config.STATUS_QUEUED,
                "products": selected,
                "message": "Queued — the worker will pick it up shortly."}

    if not store.claim_work(work_id, "inline"):
        return {"work_id": work_id, "status": config.STATUS_QUEUED,
                "message": "The worker claimed it first; watch the board."}
    try:
        result = runtime.run_agent(
            agent_id, instruction, work_id=work_id, actor=_actor(user),
            # detail(), not the light rows: the agent can only write true copy if
            # it can see the real key_benefits, use_cases and specifications.
            extra_context=products.as_context_block(products.detail(selected_ids)),
        )
    except runtime.AgentError as exc:
        store.finish_work(work_id, status=config.STATUS_FAILED, error=str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    store.merge_payload(work_id, {
        "reply": result.reply, "hops": result.hops, "model": result.model,
        "cost_inr": result.cost_inr,
        "tool_calls": [{"name": c["name"], "result": c["result"][:300]}
                       for c in result.tool_calls],
    })
    store.finish_work(work_id, status=config.STATUS_DONE)
    return {
        "work_id": work_id, "status": config.STATUS_DONE, "reply": result.reply,
        "hops": result.hops, "model": result.model, "cost_inr": result.cost_inr,
        "tool_calls": result.tool_calls,
        "halted": result.halted, "halt_reason": result.halt_reason,
    }


@router.post("/manager/run-daily")
def run_daily_review(_=Depends(require_marketing)):
    """Queue the Top Manager's review now instead of waiting for the schedule."""
    work_id = manager.queue_daily_review(force=True)
    if not work_id:
        raise HTTPException(
            status_code=409, detail="The Top Manager is switched off"
        )
    return {"work_id": work_id, "status": config.STATUS_QUEUED}


@router.get("/roas")
def get_roas(days: int = 30, _=Depends(require_marketing)):
    """Account-level ROAS plus the caveat that makes it honest."""
    from services.marketing import insights

    return insights.compute_roas(max(1, min(int(days or 30), 365)))


@router.get("/ads/metrics")
def ads_metrics(days: int = 30, _=Depends(require_marketing)):
    """Meta and Google account performance, for the Team tab and the Ad Agent.

    Reported per platform even when a platform is missing or not live, because
    "Google is not connected" and "Google spent nothing" look identical if the
    absent one is simply left out, and they need different actions.
    """
    from services.marketing import insights

    return insights.account_metrics(max(1, min(int(days or 30), 365)))


@router.post("/insights/refresh")
def refresh_insights(days: int = 7, _=Depends(require_marketing)):
    """Pull ad metrics now instead of waiting for the daily run.

    Safe to call repeatedly: ingestion is keyed on (platform, campaign, date) and
    skips anything already recorded, so this cannot double-count spend.
    """
    from services.marketing import insights

    return insights.ingest_all(days=max(1, min(int(days or 7), 90)))


@router.get("/whatsapp/templates")
async def whatsapp_templates(all_statuses: int = Query(0, alias="all"), _=Depends(require_marketing)):
    """WhatsApp templates on the WABA.

    Default: approved only, the shape the Social tab has always consumed (agents
    can only name an approved template). `?all=1` is the WhatsApp Templates tab —
    every status, with Meta's rejection reason, so a pending one is visible.
    """
    from services import whatsapp_templates as wt
    from services.marketing.channels import whatsapp_marketing

    try:
        templates = await wt.list_templates(approved_only=not all_statuses)
    except wt.TemplateError as exc:
        if all_statuses:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"templates": [], "message": str(exc)}
    out: Dict[str, Any] = {"templates": templates}
    if not all_statuses:
        out.update({
            "opt_in_window_days": whatsapp_marketing.OPTIN_WINDOW_DAYS,
            "max_audience": whatsapp_marketing.MAX_AUDIENCE,
            "audience_size": len(
                whatsapp_marketing.opted_in_numbers(whatsapp_marketing.MAX_AUDIENCE)
            ),
        })
    return out


class WaTemplateSpec(BaseModel):
    name: str
    language: str = "en"
    category: str = "MARKETING"
    header: Optional[Dict[str, Any]] = None
    body: str = ""
    body_samples: Optional[List[str]] = None
    footer: str = ""
    buttons: Optional[List[Dict[str, Any]]] = None
    otp: Optional[Dict[str, Any]] = None


@router.post("/whatsapp/templates")
async def whatsapp_create_template(spec: WaTemplateSpec, _=Depends(require_marketing)):
    """Create a template on the WABA — Meta puts it into review immediately."""
    from services import whatsapp_templates as wt

    try:
        return await wt.create_template(spec.dict())
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class WaAudienceQuery(BaseModel):
    sql: str


@router.post("/whatsapp/audience/preview", dependencies=[Depends(require_super_admin)])
def whatsapp_audience_preview(payload: WaAudienceQuery):
    """Run the admin's SELECT read-only and show who it would reach."""
    from services import whatsapp_templates as wt

    try:
        out = wt.audience_from_sql(payload.sql, wt.audience_cap())
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    out["cap"] = wt.audience_cap()
    out["count"] = len(out["recipients"])
    out["phones"] = [r["phone"] for r in out["recipients"]]
    out.pop("recipients", None)
    return out


class WaSendPayload(BaseModel):
    template_name: str
    values: Optional[Dict[str, Any]] = None
    sql: str
    scheduled_for: Optional[str] = None  # ISO datetime; blank = now


@router.post("/whatsapp/send", dependencies=[Depends(require_super_admin)])
async def whatsapp_send(
    payload: WaSendPayload,
    background: BackgroundTasks,
    user=Depends(require_marketing),
    db: Session = Depends(get_db),
):
    """Queue one batch: the query is re-run at send time, so the row only keeps
    the SQL. Due now → runs in the background of this request; later → the
    scheduler loop (services/whatsapp_templates.start_wa_send_scheduler)."""
    from datetime import datetime

    from services import whatsapp_templates as wt

    try:
        template = await wt.get_template(payload.template_name.strip())
        if not template or str(template.get("status") or "").upper() != "APPROVED":
            raise wt.TemplateError(f"'{payload.template_name}' is not an approved template.")
        audience = wt.audience_from_sql(payload.sql, wt.audience_cap())
        if not audience["recipients"]:
            raise wt.TemplateError("The query returned no valid mobile numbers.")
        # Validate the values against the template now (filled from the first
        # row, so `{name}` placeholders count), so a missing field is a 400 here
        # and not a failure on every recipient an hour from now.
        wt.build_send_components(
            template, wt.fill_values(payload.values or {}, audience["recipients"][0]["row"])
        )
    except wt.TemplateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    when = store.now()
    if payload.scheduled_for:
        try:
            when = store.to_ist(datetime.fromisoformat(payload.scheduled_for.replace("Z", "+00:00")))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="scheduled_for must be an ISO datetime.") from exc
        if when < store.now():
            raise HTTPException(status_code=400, detail="The scheduled time is in the past.")

    job_id = wt.create_job(
        db, template_name=template["name"], sql=wt.check_sql(payload.sql),
        values=payload.values or {}, scheduled_for=when,
        total=len(audience["recipients"]), created_by=_actor(user),
    )
    due_now = when <= store.now()
    if due_now and wt.claim_job(db, job_id):
        background.add_task(wt.run_batch, job_id)
    return {"job_id": job_id, "total": len(audience["recipients"]),
            "scheduled_for": when.isoformat(), "started": due_now}


@router.get("/whatsapp/sends")
def whatsapp_sends(limit: int = Query(20, ge=1, le=100), _=Depends(require_marketing),
                   db: Session = Depends(get_db)):
    from services import whatsapp_templates as wt

    return {"jobs": wt.list_jobs(db, limit)}


@router.post("/whatsapp/sends/{job_id}/cancel", dependencies=[Depends(require_super_admin)])
def whatsapp_cancel_send(job_id: str, db: Session = Depends(get_db)):
    from services import whatsapp_templates as wt

    if not wt.cancel_job(db, job_id):
        raise HTTPException(status_code=409, detail="Only a scheduled batch can be cancelled.")
    return {"ok": True}


# ── Manual posting (the Compose tab) ──────────────────────────────────────────


@router.get("/compose/targets")
def compose_targets(_=Depends(require_marketing)):
    """Accounts a person can post to right now.

    Includes accounts that are not Live: "Live" governs whether AGENTS may act,
    and manual posting exists precisely to exercise a channel before agents are
    let near it.
    """
    from services.marketing import manual_post

    return {
        "targets": manual_post.available_targets(),
        "max_bytes": manual_post.MAX_BYTES,
        "image_types": sorted(manual_post.IMAGE_TYPES),
        "video_types": sorted(manual_post.VIDEO_TYPES),
    }


@router.post("/compose/upload")
async def compose_upload(
    file: UploadFile = File(...), _=Depends(require_marketing)
):
    """Store a photo or video and return its public URL.

    Uploading is separate from posting so the composer can show a preview, and
    so a large video is transferred once even if the post is retried.
    """
    from services.marketing import manual_post

    data = await file.read()
    try:
        return manual_post.save_upload(file.filename or "", file.content_type or "", data)
    except manual_post.ManualPostError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ComposeRequest(BaseModel):
    connection_ids: List[str]
    caption: str = ""
    media_url: Optional[str] = None
    media_kind: str = "none"
    title: Optional[str] = None


@router.post("/compose/publish")
def compose_publish(body: ComposeRequest, user=Depends(require_marketing)):
    """Post now, to each selected account."""
    from services.marketing import manual_post

    try:
        result = manual_post.publish(
            connection_ids=body.connection_ids,
            caption=body.caption,
            media_url=body.media_url,
            media_kind=body.media_kind or "none",
            actor=_actor(user),
            extra={"title": body.title} if body.title else None,
        )
    except manual_post.ManualPostError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/models")
def list_models(_=Depends(require_marketing)):
    """OpenRouter's live catalogue, for the per-agent model picker."""
    try:
        return {"models": runtime.list_models()}
    except runtime.AgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ── Wallet ────────────────────────────────────────────────────────────────────


class WalletUpdate(BaseModel):
    ceiling_inr: Optional[float] = None
    kill_switch: Optional[bool] = None
    alert_at_pct: Optional[int] = None
    per_agent_caps: Optional[Dict[str, float]] = None


@router.get("/wallet")
def get_wallet(days: int = 30, _=Depends(require_marketing)):
    return wallet.status(days=days)


@router.put("/wallet")
def update_wallet(body: WalletUpdate, user=Depends(require_marketing)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to update")
    wallet.update_policy(patch, updated_by=_actor(user))
    return wallet.status()


# ── The board ─────────────────────────────────────────────────────────────────


@router.get("/work")
def list_work(
    kind: Optional[str] = None,
    status: Optional[str] = None,
    agent: Optional[str] = None,
    limit: int = 100,
    _=Depends(require_marketing),
):
    if kind and kind not in config.WORK_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown kind '{kind}'")
    if status and status not in config.WORK_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status '{status}'")
    if agent and agent not in config.AGENT_IDS:
        raise HTTPException(status_code=400, detail=f"Unknown agent '{agent}'")
    return {
        "work": store.list_work(kind=kind, status=status, agent=agent, limit=limit),
        "pending_approval": len(
            store.list_work(status=config.STATUS_PENDING_APPROVAL, limit=200)
        ),
    }


@router.get("/work/{work_id}")
def get_work(work_id: str, _=Depends(require_marketing)):
    work = store.get_work(work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Not found")
    work["children"] = store.list_work(parent_id=work_id, limit=100)
    return work


@router.post("/work/{work_id}/approve")
def approve_work(work_id: str, user=Depends(require_marketing)):
    """Release a gated action.

    The row was created by the autonomy gate holding a tool call; approving it
    moves it to 'queued', where the worker picks it up and performs the action
    the agent originally asked for.
    """
    work = store.get_work(work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Not found")
    if work.get("status") != config.STATUS_PENDING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=f"This item is '{work.get('status')}', not awaiting approval",
        )
    payload = work.get("payload") or {}
    scheduled = payload.get("arguments", {}).get("scheduled_for")
    store.update_work(
        work_id,
        status=config.STATUS_APPROVED,
        approved_by=_actor(user),
        approved_at=store.now(),
        error=None,
    )
    return {
        "work_id": work_id,
        "status": config.STATUS_APPROVED,
        "scheduled_for": scheduled,
    }


class CaptionUpdate(BaseModel):
    caption: str
    language: Optional[str] = None


@router.put("/work/{work_id}/caption")
def update_caption(work_id: str, body: CaptionUpdate, _=Depends(require_marketing)):
    """Edit a post's caption before it is approved.

    Only while the item is still awaiting sign-off. Once approved it is on its way
    to a real audience, and quietly rewriting it after the fact would mean the
    caption a human approved is not the one that published.

    Writes into `arguments` when the row came through the approval gate, because
    that is where the executor reads it from — see executors.effective_payload.
    """
    work = store.get_work(work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Not found")
    if work.get("status") != config.STATUS_PENDING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This item is '{work.get('status')}', not awaiting approval — its "
                "caption can no longer be changed."
            ),
        )
    caption = (body.caption or "").strip()
    if not caption:
        raise HTTPException(status_code=400, detail="The caption cannot be empty")

    payload = dict(work.get("payload") or {})
    patch: Dict[str, Any] = {"summary": caption[:200]}
    language = (body.language or "").strip().lower()[:8]
    if isinstance(payload.get("arguments"), dict):
        arguments = dict(payload["arguments"])
        arguments["caption"] = caption
        if language:
            arguments["language"] = language
        patch["arguments"] = arguments
    else:
        patch["caption"] = caption
        if language:
            patch["language"] = language

    if not store.merge_payload(work_id, patch):
        raise HTTPException(status_code=500, detail="Could not save the caption")
    return {"work_id": work_id, "caption": caption, "language": language or None}


class CampaignUpdate(BaseModel):
    """The parts of a proposed campaign an admin may change before authorising it."""

    daily_budget_inr: Optional[float] = None
    objective: Optional[str] = None
    audience: Optional[str] = None
    name: Optional[str] = None


@router.put("/work/{work_id}/campaign")
def update_campaign(
    work_id: str, body: CampaignUpdate, user=Depends(require_marketing),
):
    """Edit a campaign proposal before authorising its budget.

    Approving a campaign is authorising real money on a real ad account, and the
    figure the agent proposed is a suggestion, not a decision. Rejecting a
    proposal because ₹1,500/day is too high — and waiting for the agent to
    propose ₹800 — wastes a round trip and a run; the admin already knows what
    they will accept.

    Only while it is still awaiting authorisation. Once approved the executor
    may already have created the campaign at the ad platform, and editing the
    row afterwards would leave our record disagreeing with what is live.

    Note this is the ONE place a budget may go up. The Ad Agent is refused
    increases in tools/workflow._adjust_campaign precisely so a persuasive
    prompt cannot raise its own ceiling — but a human authorising the spend is
    the person that rule exists to protect, not to constrain.
    """
    work = store.get_work(work_id)
    if not work or work.get("kind") != config.KIND_CAMPAIGN:
        raise HTTPException(status_code=404, detail="No such campaign")
    if work.get("status") != config.STATUS_PENDING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This campaign is '{work.get('status')}', not awaiting "
                "authorisation — it can no longer be edited here."
            ),
        )

    patch: Dict[str, Any] = {}
    if body.daily_budget_inr is not None:
        try:
            budget = float(body.daily_budget_inr)
        except (TypeError, ValueError):
            budget = 0.0
        if budget <= 0:
            raise HTTPException(
                status_code=400,
                detail="The daily budget must be a positive number of rupees.",
            )
        patch["daily_budget_inr"] = budget
    for field in ("objective", "audience", "name"):
        value = getattr(body, field, None)
        if value is not None:
            text_value = str(value).strip()
            if field == "objective" and not text_value:
                raise HTTPException(
                    status_code=400, detail="The objective cannot be empty.",
                )
            patch[field] = text_value[:500]

    if not patch:
        raise HTTPException(status_code=400, detail="Nothing to change.")

    payload = dict(work.get("payload") or {})
    merged = executors_effective(work)
    # Keep the human-readable summary honest — it is what the approval row shows,
    # and a stale "₹1,500/day" beside an edited ₹800 is worse than no summary.
    budget = patch.get("daily_budget_inr", merged.get("daily_budget_inr") or 0)
    objective = patch.get("objective", merged.get("objective") or "")
    label = merged.get("products_label") or ""
    patch["summary"] = (
        f"{merged.get('platform', '')} · ₹{float(budget or 0):.0f}/day · {objective}"
        + (f" · {label}" if label else "")
    )
    patch["edited_by"] = _actor(user)

    # Gated rows keep their fields under `arguments`, and effective_payload lets
    # those win — a top-level write would be silently ignored by the executor.
    if isinstance(payload.get("arguments"), dict):
        arguments = {**payload["arguments"]}
        for key, value in patch.items():
            arguments[key] = value
        store_patch: Dict[str, Any] = {"arguments": arguments, "summary": patch["summary"]}
    else:
        store_patch = patch

    if not store.merge_payload(work_id, store_patch):
        raise HTTPException(status_code=500, detail="Could not save the campaign")

    if patch.get("name"):
        store.update_work(work_id, title=str(patch["name"])[:200])

    refreshed = store.get_work(work_id) or work
    return {"work_id": work_id, "campaign": executors_effective(refreshed)}


def executors_effective(work: dict) -> Dict[str, Any]:
    """`executors.effective_payload`, imported lazily to keep routes import-light."""
    from services.marketing import executors

    return executors.effective_payload(work)


class ImagePromptUpdate(BaseModel):
    prompt: str


def _creative_prompt_state(work: dict) -> Dict[str, Any]:
    """The prompt a creative will render from, plus the one it would build itself.

    For a creative that has already generated, `image_prompt` on the row is the
    historical record of what produced the picture. For one still awaiting
    approval nothing exists yet, so it is built here through exactly the path the
    executor uses — same catalogue lookup, same layout rules — otherwise the
    admin would be editing a prompt that is not the one that runs.
    """
    from services.marketing import executors, images

    payload = executors.effective_payload(work)
    generated = str(payload.get("image_prompt") or "")
    override = str(payload.get("image_prompt_override") or "")

    try:
        default = images.build_prompt(
            {**executors._creative_spec(payload), "image_prompt_override": ""}
        )
    except Exception:  # noqa: BLE001 — a preview must never 500 the tab
        logger.exception("marketing: could not build the preview prompt")
        default = ""

    fmt = str(payload.get("format") or "image").lower()
    spent = store.spend_for_work(str(work.get("id") or ""))

    return {
        "work_id": work.get("id"),
        "status": work.get("status"),
        # What will actually be sent: the admin's edit if there is one, else the
        # generated record, else what the builder produces right now.
        "prompt": override or generated or default,
        "default_prompt": default,
        "edited": bool(override),
        # Once it has rendered, the prompt is history rather than a control.
        "editable": work.get("status") == config.STATUS_PENDING_APPROVAL,
        "format": fmt,
        # What approving this will cost. An image is effectively a flat charge —
        # see config.IMAGE_COST_USD, which is measured rather than guessed — so
        # this is a real figure, not a range. Video goes through the reels
        # pipeline and is priced there, so it is not claimed here.
        "estimated_cost_inr": (
            None if fmt == "video" else round(config.usd_to_inr(config.IMAGE_COST_USD), 2)
        ),
        "cost_basis": (
            "Video is produced by the Product Reels pipeline and priced there."
            if fmt == "video"
            else f"One image on {config.DEFAULT_IMAGE_MODEL}."
        ),
        # If it has already run, the ledger figure beats any estimate.
        "actual_cost_inr": round(spent, 2) if spent else None,
    }


@router.get("/work/{work_id}/image-prompt")
def get_image_prompt(work_id: str, _=Depends(require_marketing)):
    """What the image model will be told to draw, before anyone spends on it."""
    work = store.get_work(work_id)
    if not work or work.get("kind") != config.KIND_CREATIVE:
        raise HTTPException(status_code=404, detail="No such creative")
    return _creative_prompt_state(work)


@router.put("/work/{work_id}/image-prompt")
def update_image_prompt(
    work_id: str, body: ImagePromptUpdate, _=Depends(require_marketing),
):
    """Replace the prompt a pending creative will render from.

    Only while it is still awaiting sign-off, for the same reason captions are:
    after approval the image is on its way to being generated and published, and
    editing the instruction afterwards would mean the picture nobody reviewed is
    the one that goes out.

    Stored as an override rather than overwriting the built prompt, so clearing
    the box falls back to the generated one instead of leaving the creative with
    no instruction at all.
    """
    work = store.get_work(work_id)
    if not work or work.get("kind") != config.KIND_CREATIVE:
        raise HTTPException(status_code=404, detail="No such creative")
    if work.get("status") != config.STATUS_PENDING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This creative is '{work.get('status')}', not awaiting approval — "
                "its prompt can no longer be changed."
            ),
        )

    prompt = (body.prompt or "").strip()
    if prompt and len(prompt) < 40:
        raise HTTPException(
            status_code=400,
            detail="That prompt is too short to render a usable creative.",
        )

    payload = dict(work.get("payload") or {})
    patch: Dict[str, Any] = {}
    if isinstance(payload.get("arguments"), dict):
        # Gated rows keep their fields under `arguments`, and effective_payload
        # lets those win — writing at the top level would be silently ignored.
        patch["arguments"] = {**payload["arguments"], "image_prompt_override": prompt}
    else:
        patch["image_prompt_override"] = prompt

    if not store.merge_payload(work_id, patch):
        raise HTTPException(status_code=500, detail="Could not save the prompt")

    refreshed = store.get_work(work_id) or work
    return _creative_prompt_state(refreshed)


class TranslateRequest(BaseModel):
    text: str
    language: str


@router.post("/caption/translate")
def translate_caption(body: TranslateRequest, _=Depends(require_marketing)):
    """Rewrite a caption in another language, for the preview's language switch.

    Rewrite rather than translate: a caption is marketing copy, so hashtags,
    emoji, the product name and the order link have to survive intact while the
    prose moves language. A literal translation mangles all four.
    """
    from services import language as language_service

    text_value = (body.text or "").strip()
    if not text_value:
        raise HTTPException(status_code=400, detail="Nothing to translate")

    code = (body.language or "").strip().lower()
    name = language_service.NAMES.get(code)
    if not name:
        raise HTTPException(
            status_code=400, detail=f"Unsupported language code '{body.language}'"
        )

    try:
        rewritten = runtime.rewrite_caption(text_value, name)
    except runtime.AgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"caption": rewritten, "language": code, "language_name": name}


@router.get("/caption/languages")
def caption_languages(_=Depends(require_marketing)):
    """The languages the caption switch offers.

    Sourced from services/language.py so this list cannot drift from the one the
    chat agent already detects and answers in.
    """
    from services import language as language_service

    return {
        "languages": [
            {"code": code, "name": name}
            for code, name in sorted(
                language_service.NAMES.items(), key=lambda kv: kv[1]
            )
        ]
    }


class RejectRequest(BaseModel):
    reason: Optional[str] = None


@router.post("/work/{work_id}/reject")
def reject_work(work_id: str, body: RejectRequest, user=Depends(require_marketing)):
    work = store.get_work(work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Not found")
    store.update_work(
        work_id,
        status=config.STATUS_REJECTED,
        approved_by=_actor(user),
        approved_at=store.now(),
        error=(body.reason or "Rejected by a super admin")[:2000],
    )
    return {"work_id": work_id, "status": config.STATUS_REJECTED}


@router.delete("/work/{work_id}")
def delete_work(work_id: str, _=Depends(require_marketing)):
    if not store.get_work(work_id):
        raise HTTPException(status_code=404, detail="Not found")
    store.update_work(work_id, status=config.STATUS_REJECTED, error="Deleted")
    return {"work_id": work_id, "deleted": True}


# ── Connections ───────────────────────────────────────────────────────────────


@router.get("/connections/kinds")
def connection_kinds(_=Depends(require_marketing)):
    """Declared above the /{id} routes on purpose — FastAPI matches in order, so a
    literal path registered after a parameterised one is never reached (the same
    landmine routes/knowledge.py and routes/reels.py document)."""
    return {
        "kinds": connections.describe_kinds(),
        "secrets_configured": crypto.available(),
    }


@router.get("/connections")
def list_connections(kind: Optional[str] = None, _=Depends(require_marketing)):
    return {"connections": connections.list_public(kind)}


class ConnectionSave(BaseModel):
    kind: str
    label: str
    account_ref: Optional[str] = None
    secret: Optional[Dict[str, Any]] = None
    config: Optional[Dict[str, Any]] = None
    connection_id: Optional[str] = None


@router.post("/connections")
def save_connection(body: ConnectionSave, _=Depends(require_marketing)):
    conn_id, error = connections.save(
        kind=body.kind,
        label=body.label,
        account_ref=body.account_ref,
        secret=body.secret,
        conf=body.config,
        connection_id=body.connection_id,
    )
    if error:
        raise HTTPException(status_code=400, detail=error)
    return {"connection": connections.public(store.get_connection(conn_id))}


@router.post("/connections/{connection_id}/test")
def test_connection(connection_id: str, _=Depends(require_marketing)):
    ok, message = connections.test(connection_id)
    return {
        "ok": ok,
        "message": message,
        "connection": connections.public(store.get_connection(connection_id)),
    }


class LiveToggle(BaseModel):
    live: bool


@router.post("/connections/{connection_id}/live")
def toggle_live(connection_id: str, body: LiveToggle, _=Depends(require_marketing)):
    """Authenticating an account and letting agents act on it are separate
    decisions; this is the second one, and it is the one that spends money."""
    if not connections.set_live(connection_id, body.live):
        raise HTTPException(status_code=404, detail="Connection not found")
    return {"connection": connections.public(store.get_connection(connection_id))}


@router.delete("/connections/{connection_id}")
def delete_connection(connection_id: str, _=Depends(require_marketing)):
    if not store.get_connection(connection_id):
        raise HTTPException(status_code=404, detail="Not found")
    connections.delete(connection_id)
    return {"deleted": True}
