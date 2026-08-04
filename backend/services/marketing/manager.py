"""
services/marketing/manager.py
─────────────────────────────
The Top Manager's daily run.

Follows services/chat_summary_scheduler.py: sleep until the configured hour, do
the work, sleep again. It runs in every gunicorn worker, so the run itself is
queued as an mkt_work row and picked up through the ordinary claim — two workers
waking at 09:00 produce one report, not two.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from . import agents as agent_registry
from . import config, store

logger = logging.getLogger(__name__)

_TASK: Optional[asyncio.Task] = None

DAILY_TASK_PREFIX = "Daily review"


def _seconds_until_next_run(hour: int) -> float:
    """Seconds until the next occurrence of `hour` in server local time."""
    now = datetime.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(60.0, (target - now).total_seconds())


def _run_date() -> datetime:
    """The date this review belongs to, in the clock the schedule is set in.

    MANAGER_HOUR is server-local, so the day boundary must be local too.
    store.now() is naive UTC; in IST (UTC+5:30) a review scheduled before 05:30
    local falls on the previous UTC day, so a UTC-derived date would label — and
    key — the run as yesterday's.
    """
    return datetime.now()


def queue_daily_review(*, force: bool = False) -> Optional[str]:
    """Put today's review on the board. Returns the work id, or None if skipped.

    The scheduler runs inside every gunicorn worker, so this is called once per
    worker at the same instant. It used to guard with a read ("has anyone queued
    today's yet?") followed by an insert, which is a plain time-of-check race:
    on 04 Aug 2026 both workers read an empty board at 09:00:00 and both inserted,
    and the store got two identical daily reports.

    The fix is to let the database arbitrate. The scheduled run derives its id
    from the date, so the second worker's INSERT collides on the primary key and
    returns None. A forced run (the admin's "Run one now") keeps a random id, so
    an admin can still ask for a second review the same day — which is the reason
    the original check deliberately exempted manual runs.
    """
    if not agent_registry.is_enabled(config.AGENT_MANAGER):
        logger.info("marketing manager: Top Manager is switched off — skipping")
        return None

    run_date = _run_date()
    today = run_date.strftime("%d %b %Y")
    work_id = None if force else f"daily-review-{run_date.strftime('%Y-%m-%d')}"

    created = store.create_work(
        work_id=work_id,
        kind=config.KIND_TASK,
        agent=config.AGENT_MANAGER,
        title=f"{DAILY_TASK_PREFIX} — {today}",
        status=config.STATUS_QUEUED,
        payload={
            "instruction": (
                "Run today's review. Read the sales overview for this month, the "
                "wallet status, and the campaign metrics for the last 30 days. Then "
                "call write_report with: revenue, orders placed and approved, new vs "
                "repeat customers, AI spend, and ROAS if — and only if — the campaign "
                "metrics gave you ad spend to compute it from. If a number was not "
                "available, say so in the summary instead of estimating it. Finally, "
                "delegate at most two specific pieces of follow-up work, each "
                "justified by a number you actually read."
            ),
            "summary": f"Top Manager daily review for {today}",
            "source": "manual" if force else "scheduler",
        },
    )
    if created is None and not force:
        # Expected on every worker but the first: the row for today already
        # exists. Not a failure, and specifically not something to retry.
        logger.info("marketing manager: today's review is already on the board")
    return created


async def _loop() -> None:
    hour = max(0, min(config.MANAGER_HOUR, 23))
    while True:
        await asyncio.sleep(_seconds_until_next_run(hour))
        try:
            work_id = await asyncio.to_thread(queue_daily_review)
            if work_id:
                logger.info("marketing manager: queued daily review %s", work_id)
        except Exception:
            logger.exception("marketing manager: failed to queue the daily review")
        # Step past the trigger hour so the recomputed delay lands on tomorrow.
        await asyncio.sleep(60)


def start_marketing_manager_scheduler() -> Optional[asyncio.Task]:
    global _TASK
    if not config.MANAGER_ENABLED:
        logger.info("marketing manager scheduler disabled by MKT_MANAGER_ENABLED")
        return None
    if _TASK and not _TASK.done():
        return _TASK
    _TASK = asyncio.create_task(_loop())
    logger.info(
        "marketing manager scheduler started (daily at %02d:00 server time)",
        config.MANAGER_HOUR,
    )
    return _TASK
