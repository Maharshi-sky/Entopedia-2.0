"""Background deals refresh started with the API server.

With DEALS_AUTO_REFRESH (default true) a refresh runs on DEALS_REFRESH_CRON (default 06:30 every day, India
time). Only headlines not read before go to the AI, so a daily run is cheap. Safe with several API workers:
only one run can be 'running' at a time.
"""
import os

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.deals.refresh import DealRefreshRunning, close_stale_runs, start_refresh
from app.services.groq_service import api_key
from app.utils.logger import logger

_scheduler: AsyncIOScheduler | None = None


async def _scheduled_refresh() -> None:
    if not api_key():
        return
    try:
        await start_refresh(None, years=1)
    except DealRefreshRunning:
        logger.info("Deals: scheduled refresh skipped, one is already running")
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Deals: scheduled refresh could not start: {error}")


async def start_deal_jobs() -> None:
    global _scheduler
    try:
        await close_stale_runs()
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Deals: jobs off ({error}). Run python -m app.migrations.run (migration 19).")
        return
    if os.getenv("DEALS_AUTO_REFRESH", "true") == "false":
        return
    expression = os.getenv("DEALS_REFRESH_CRON") or "30 6 * * *"
    try:
        trigger = CronTrigger.from_crontab(expression, timezone=os.getenv("DEALS_REFRESH_TIMEZONE") or "Asia/Kolkata")
    except ValueError:
        logger.error(f'Deals: DEALS_REFRESH_CRON "{expression}" is not a valid cron expression; automatic refresh is off')
        return
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(_scheduled_refresh, trigger, id="deals-refresh", max_instances=1, coalesce=True)
    _scheduler.start()
    logger.info(f'Deals: automatic refresh on "{expression}"')
