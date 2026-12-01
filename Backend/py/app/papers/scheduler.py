"""Background research-paper job started with the API server.

Every PAPERS_REVIEW_MINUTES (default 30) it reviews papers still waiting for the AI, so a refresh never
leaves a backlog for long. Set PAPERS_AUTO_REVIEW=false to turn it off. Safe with several API workers:
only one run can be 'running' at a time (see refresh._claim).
"""
import os
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.papers.refresh import close_stale_runs, start_review
from app.utils.logger import logger

_scheduler: AsyncIOScheduler | None = None


async def _review_waiting() -> None:
    try:
        run = await start_review()
        if run:
            logger.info(f"Papers: background review started (run {run['id']})")
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Papers: background review could not start: {error}")


async def start_paper_jobs() -> None:
    global _scheduler
    try:
        await close_stale_runs()
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Papers: jobs off ({error}). Run python -m app.migrations.run (migrations 17 and 18).")
        return
    if os.getenv("PAPERS_AUTO_REVIEW", "true") == "false":
        return
    minutes = max(5, int(os.getenv("PAPERS_REVIEW_MINUTES", "30")))
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _review_waiting, IntervalTrigger(minutes=minutes), id="papers-review", max_instances=1, coalesce=True,
        next_run_time=datetime.now() + timedelta(minutes=1),
    )
    _scheduler.start()
    logger.info(f"Papers: waiting papers are reviewed every {minutes} minutes")
