"""
services/marketing/worker.py
────────────────────────────
The background loop that turns queued mkt_work rows into agent runs.

Runs in every gunicorn worker, like every other poller in this codebase
(services/affiliate_lead_poller.py, order_notification_poller.py). Safety comes
from the optimistic DB claim in store.claim_work(), not from arranging for only
one process to poll — `rowcount == 1` is the whole mutual-exclusion contract.

Why this is a poller and not services/reels/pipeline.py's ThreadPoolExecutor:
that executor holds its queue in process memory, so a redeploy mid-generation
strands the row at status='generating' with nothing to ever pick it up again.
Here the queue IS the table. A restart loses nothing: the claim goes stale and
the next pass reclaims it (store.due_work_ids / CLAIM_STALE_MINUTES).

The agent call is synchronous `requests`, so it goes through asyncio.to_thread —
the same shape services/chat_summary_scheduler.py uses — and never blocks the
event loop serving HTTP.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from typing import Optional

from . import agents as agent_registry
from . import config, executors, products, runtime, store, wallet

logger = logging.getLogger(__name__)

_TASK: Optional[asyncio.Task] = None
_WORKER_ID = f"{socket.gethostname()[:40]}:{os.getpid()}"

# Kinds the worker knows how to execute. `task` runs the agent loop; the rest
# are handled by services/marketing/executors.py. Metric and report rows are
# records, not work — nothing ever executes them.
_EXECUTABLE_KINDS = {
    config.KIND_TASK, config.KIND_CREATIVE, config.KIND_POST, config.KIND_CAMPAIGN,
}


def _execute(work: dict) -> None:
    """Run one claimed row to completion. Never raises — the caller records."""
    work_id = work["id"]
    kind = work.get("kind")
    agent = work.get("agent")
    payload = work.get("payload") or {}

    if kind not in _EXECUTABLE_KINDS:
        store.update_work(
            work_id,
            status=config.STATUS_DONE,
            claimed_by=None,
            claimed_at=None,
            error=None,
        )
        return

    # Creatives, posts and campaigns are actions, not conversations — they go to
    # their executor rather than the agent loop. A task row carrying an
    # action+campaign_id is a campaign adjustment wearing a task's clothes.
    if kind != config.KIND_TASK or executors.is_campaign_adjustment(work):
        _run_executor(work)
        return

    instruction = (
        payload.get("instruction")
        or payload.get("summary")
        or work.get("title")
        or ""
    ).strip()
    if not instruction:
        store.finish_work(work_id, status=config.STATUS_FAILED,
                          error="No instruction on this task.")
        return

    if agent not in config.AGENT_IDS:
        store.finish_work(work_id, status=config.STATUS_FAILED,
                          error=f"Unknown agent '{agent}'.")
        return

    if not agent_registry.is_enabled(agent):
        # Not a failure — an admin switched the agent off. Put it back so it runs
        # when they switch it on again.
        store.release_claim(work_id)
        return

    try:
        result = runtime.run_agent(
            agent, instruction, work_id=work_id,
            actor=str(payload.get("delegated_by") or payload.get("requested_by") or ""),
            # Products the admin picked when briefing this task. The payload pins
            # the ids; the full catalogue record (benefits, use cases, specs) is
            # read here so a queued task briefs the agent exactly as an inline run
            # would, without every mkt_work row carrying a frozen copy of it.
            extra_context=products.as_context_block(
                products.detail(
                    payload.get("product_ids")
                    or [p.get("product_id") for p in (payload.get("products") or [])]
                )
            ),
        )
    except runtime.AgentError as exc:
        # Wallet halts, rate limits and a switched-off agent are transient: leave
        # the row queued so it runs once the admin resumes, rather than burying
        # it. The raise site marks which — inferring it from the message failed
        # the moment an admin typed their own kill-switch reason.
        message = str(exc)
        if getattr(exc, "transient", False):
            store.update_work(work_id, status=config.STATUS_QUEUED, claimed_by=None,
                              claimed_at=None, error=message)
        else:
            store.finish_work(work_id, status=config.STATUS_FAILED, error=message)
        logger.warning("marketing worker: %s failed on %s — %s", agent, work_id, message)
        return
    except Exception as exc:  # noqa: BLE001
        store.finish_work(work_id, status=config.STATUS_FAILED, error=str(exc))
        logger.exception("marketing worker: unexpected failure on %s", work_id)
        return

    store.merge_payload(work_id, {
        "reply": result.reply,
        "hops": result.hops,
        "model": result.model,
        "cost_inr": result.cost_inr,
        "tool_calls": [
            {"name": c["name"], "result": c["result"][:300]} for c in result.tool_calls
        ],
        "halted": result.halted,
        "halt_reason": result.halt_reason,
    })
    store.finish_work(
        work_id,
        status=config.STATUS_DONE if not result.halted else config.STATUS_QUEUED,
        error=result.halt_reason or None,
    )
    logger.info(
        "marketing worker: %s finished %s in %s hop(s), ₹%.4f",
        agent, work_id, result.hops, result.cost_inr,
    )


def _run_executor(work: dict) -> None:
    """Hand a creative / post / campaign row to its executor and record the result.

    Executors return (status, error) rather than raising, so the two failure
    shapes stay distinct: STATUS_QUEUED means "try again later" (a wallet halt, a
    connection not yet live, a reel still rendering) and STATUS_FAILED means
    "this will not succeed on a retry".
    """
    work_id = work["id"]
    kind = work.get("kind")

    executor = (
        executors.execute_campaign_adjustment
        if executors.is_campaign_adjustment(work)
        else executors.EXECUTORS.get(kind)
    )
    if executor is None:
        store.finish_work(work_id, status=config.STATUS_FAILED,
                          error=f"No executor for '{kind}'.")
        return

    try:
        status, error = executor(work)
    except Exception as exc:  # noqa: BLE001 — a claimed row must never be stranded
        logger.exception("marketing worker: executor crashed on %s", work_id)
        store.finish_work(work_id, status=config.STATUS_FAILED, error=str(exc)[:2000])
        return

    if status == config.STATUS_QUEUED:
        # Back on the board, unclaimed, with the reason visible.
        store.update_work(work_id, status=config.STATUS_QUEUED, claimed_by=None,
                          claimed_at=None, error=error)
    else:
        store.finish_work(work_id, status=status, error=error)
    logger.info("marketing worker: %s %s → %s", kind, work_id, status)


def run_once() -> int:
    """One pass: claim what's due and run it. Returns how many rows ran."""
    if not store.ensure_schema():
        return 0

    # Don't even claim while the wallet is stopped — a claimed row would only be
    # released again, and each attempt costs a needless round trip.
    if wallet.get_policy().get("kill_switch"):
        return 0

    done = 0
    for work_id in store.due_work_ids(limit=config.WORKER_BATCH):
        if not store.claim_work(work_id, _WORKER_ID):
            continue  # another worker got there first
        work = store.get_work(work_id)
        if not work:
            continue
        try:
            _execute(work)
        except Exception:  # noqa: BLE001 — a claimed row must never be stranded
            logger.exception("marketing worker: execute crashed on %s", work_id)
            store.release_claim(work_id)
        done += 1
    return done


async def _loop() -> None:
    interval = config.WORKER_POLL_SECONDS
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            logger.exception("marketing worker: poll cycle failed")
        await asyncio.sleep(interval)


def start_marketing_worker() -> Optional[asyncio.Task]:
    global _TASK
    if not config.WORKER_ENABLED:
        logger.info("marketing worker disabled by MKT_WORKER_ENABLED")
        return None
    if _TASK and not _TASK.done():
        return _TASK
    _TASK = asyncio.create_task(_loop())
    logger.info(
        "marketing worker started id=%s interval=%ss batch=%s stale_reclaim=%smin",
        _WORKER_ID, config.WORKER_POLL_SECONDS, config.WORKER_BATCH,
        config.CLAIM_STALE_MINUTES,
    )
    return _TASK
