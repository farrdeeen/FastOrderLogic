"""
services/chat_summary_scheduler.py
───────────────────────────────────
Fires services.chat_summary_service.generate_daily_summary() once a day at
8 PM server-local time (mirrors the asyncio-task + env-configurable pattern of
chat_followup_poller.py / affiliate_lead_poller.py — no cron/APScheduler dep).

On startup it also backfills yesterday's summary if missing, so a fresh deploy
(no SSH access needed) produces a report without waiting for the next 8 PM.
"""

import asyncio
import logging
import os
from datetime import date, datetime, timedelta
from typing import Optional

from database import SessionLocal
from services.chat_summary_service import generate_daily_summary, summary_exists

logger = logging.getLogger(__name__)

_TASK: Optional[asyncio.Task] = None


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _seconds_until_next_run(hour: int) -> float:
    now = datetime.now()
    run_at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if run_at <= now:
        run_at += timedelta(days=1)
    return (run_at - now).total_seconds()


async def _catch_up_yesterday() -> None:
    """One-shot backfill on startup — covers the 'push code, get a report
    without touching the server' requirement."""
    try:
        yesterday = date.today() - timedelta(days=1)
        db = SessionLocal()
        try:
            exists = summary_exists(db, yesterday)
        finally:
            db.close()
        if exists:
            return
        logger.info("chat_summary: backfilling missing summary for %s", yesterday)
        await asyncio.to_thread(generate_daily_summary, yesterday)
    except Exception as exc:
        logger.exception("chat_summary: startup catch-up failed: %s", exc)


async def _loop(hour: int) -> None:
    while True:
        try:
            await asyncio.sleep(_seconds_until_next_run(hour))
            logger.info("chat_summary: running scheduled %d:00 generation for %s", hour, date.today())
            await asyncio.to_thread(generate_daily_summary, date.today())
        except Exception as exc:
            logger.exception("chat_summary: scheduled run failed: %s", exc)
            # Don't spin on a persistent failure (e.g. OpenRouter down) — back off
            # an hour and let the next day's slot (or a restart) try again.
            await asyncio.sleep(3600)


def start_daily_chat_summary_scheduler() -> Optional[asyncio.Task]:
    global _TASK
    if not _env_bool("CHAT_SUMMARY_SCHEDULER_ENABLED", True):
        logger.info("chat_summary scheduler disabled by CHAT_SUMMARY_SCHEDULER_ENABLED")
        return None
    hour = _env_int("CHAT_SUMMARY_HOUR", 20, minimum=0)
    asyncio.create_task(_catch_up_yesterday())
    if _TASK and not _TASK.done():
        return _TASK
    _TASK = asyncio.create_task(_loop(hour))
    logger.info("chat_summary scheduler started — daily run at %02d:00", hour)
    return _TASK
