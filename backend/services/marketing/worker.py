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
from . import config, runtime, store, wallet

logger = logging.getLogger(__name__)

_TASK: Optional[asyncio.Task] = None
_WORKER_ID = f"{socket.gethostname()[:40]}:{os.getpid()}"

# Kinds the worker knows how to execute today. Creatives, posts and campaigns
# become executable when their channel adapters land; until then they sit in the
# queue and the UI shows them as awaiting that integration, which is honest —
# better than marking them done or failing them.
_EXECUTABLE_KINDS = {config.KIND_TASK}


def _execute(work: dict) -> None:
    """Run one claimed row to completion. Never raises — the caller records."""
    work_id = work["id"]
    kind = work.get("kind")
    agent = work.get("agent")
    payload = work.get("payload") or {}

    if kind not in _EXECUTABLE_KINDS:
        store.update_work(
            work_id,
            status=config.STATUS_QUEUED,
            claimed_by=None,
            claimed_at=None,
            error=(
                f"'{kind}' work is not executable yet — the {kind} adapter ships with "
                "its phase. Nothing was lost; this stays on the board."
            ),
        )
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
        )
    except runtime.AgentError as exc:
        # Wallet halts and rate limits are transient by nature: leave the row
        # queued so it retries once the admin resumes, rather than burying it.
        message = str(exc)
        transient = any(
            marker in message.lower()
            for marker in ("rate-limit", "could not reach", "kill switch", "ceiling",
                           "daily cap", "switched off")
        )
        if transient:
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
