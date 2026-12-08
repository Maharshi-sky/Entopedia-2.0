"""Background checks of the official registers, started with the API server.

Both Ingredients Watch and Registration Radar mark runs left 'running' by a stopped server as failed. With
REGULATORY_AUTO_CHECK=true (default off) both also run on REGULATORY_CHECK_CRON (default Monday 06:00, India time,
REGULATORY_CHECK_TIMEZONE): the registers change a few times a year to a few times a week, so weekly is plenty.
"""
import os

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.regulatory.ingredients import pipeline as ingredients
from app.regulatory.radar import pipeline as radar
from app.utils.logger import logger

_scheduler: AsyncIOScheduler | None = None


async def _check_ingredients() -> None:
    try:
        await ingredients.start_check(None)
    except ingredients.CheckRunning:
        logger.info("Ingredients: scheduled check skipped, one is already running")
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Ingredients: scheduled check could not start: {error}")


async def _check_radar() -> None:
    try:
        await radar.start_check(None)
    except radar.CheckRunning:
        logger.info("Radar: scheduled check skipped, one is already running")
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Radar: scheduled check could not start: {error}")


async def start_regulatory_jobs() -> None:
    global _scheduler
    try:
        await ingredients.close_stale_runs()
        await radar.close_stale_runs()
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Regulatory: jobs off ({error}). Run python -m app.migrations.run (migration 24).")
        return
    if os.getenv("REGULATORY_AUTO_CHECK", "false") != "true":
        return
    expression = os.getenv("REGULATORY_CHECK_CRON") or "0 6 * * 1"
    try:
        trigger = CronTrigger.from_crontab(expression, timezone=os.getenv("REGULATORY_CHECK_TIMEZONE") or "Asia/Kolkata")
    except ValueError:
        logger.error(f'Regulatory: REGULATORY_CHECK_CRON "{expression}" is not a valid cron expression; automatic check is off')
        return
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(_check_ingredients, trigger, id="ingredients-check", max_instances=1, coalesce=True)
    _scheduler.add_job(_check_radar, trigger, id="radar-check", max_instances=1, coalesce=True)
    _scheduler.start()
    logger.info(f'Regulatory: automatic register checks on "{expression}"')
