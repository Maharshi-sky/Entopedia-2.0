"""Refresh research papers: search OpenAlex, save new papers, then have the AI review every unreviewed one.

Two kinds of run, logged in paper_refresh_runs so the page can show progress from any API worker:
  - search: an admin's "Refresh papers" (OpenAlex search, then review)
  - review: the background job (app/papers/scheduler.py) reviewing papers still waiting
Only one run at a time (a unique index allows a single 'running' row). Reviews go in batches until none
are left or Groq's free-tier limit is reached; then the background job carries on later.
"""
import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import asyncpg
import httpx

from app.db.connection import db
from app.papers import openalex, review
from app.services.groq_service import GroqRateLimited, api_key
from app.utils.logger import logger
from app.utils.tasks import spawn

STALE_MINUTES = 15  # no heartbeat for this long = the API restarted mid-run
MAX_REVIEW_PER_RUN = 300
RATE_LIMIT_WAIT_S = 30
PENDING_SQL = "relevance IS NULL AND openalex_id IS NOT NULL"


class PaperRefreshRunning(RuntimeError):
    def __init__(self, run: Optional[dict]):
        super().__init__("A papers refresh is already running")
        self.run = run


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def latest_run() -> Optional[dict]:
    return await db.query_one("SELECT * FROM paper_refresh_runs ORDER BY id DESC LIMIT 1", [])


async def pending_count() -> int:
    row = await db.query_one(f"SELECT count(*) AS n FROM research_papers WHERE {PENDING_SQL}", [])
    return int(row["n"])


async def close_stale_runs() -> None:
    await db.execute(
        """UPDATE paper_refresh_runs SET status = 'failed', finished_at = NOW(), error = 'Stopped (the API restarted)'
            WHERE status = 'running' AND COALESCE(heartbeat_at, started_at) < NOW() - make_interval(mins => $1)""",
        [STALE_MINUTES],
    )


async def _claim(kind: str, user_id: Optional[str], years: Optional[int]) -> dict:
    """Insert the running row; the unique index turns a second concurrent run into PaperRefreshRunning."""
    await close_stale_runs()
    running = await db.query_one("SELECT * FROM paper_refresh_runs WHERE status = 'running' LIMIT 1", [])
    if running:
        raise PaperRefreshRunning(running)
    try:
        return await db.query_one(
            """INSERT INTO paper_refresh_runs (status, kind, started_by, years, heartbeat_at)
               VALUES ('running', $1, $2, $3, NOW()) RETURNING *""",
            [kind, user_id, years],
        )
    except asyncpg.UniqueViolationError:
        running = await db.query_one("SELECT * FROM paper_refresh_runs WHERE status = 'running' LIMIT 1", [])
        raise PaperRefreshRunning(running)


async def start_refresh(user_id: Optional[str], years: int = 3) -> dict:
    run = await _claim("search", user_id, years)
    spawn(_run_search(run["id"], years))
    return run


async def start_review() -> Optional[dict]:
    """Background review of waiting papers. None when there is nothing to do or a run is already going."""
    if not api_key() or await pending_count() == 0:
        return None
    try:
        run = await _claim("review", None, None)
    except PaperRefreshRunning:
        return None
    spawn(_run_review(run["id"]))
    return run


async def _progress(run_id: int, **fields) -> None:
    fields["heartbeat_at"] = _now()
    sets = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(fields))
    await db.execute(f"UPDATE paper_refresh_runs SET {sets} WHERE id = $1", [run_id, *fields.values()])


async def _save(works: list[openalex.Work]) -> int:
    """Insert new papers; for known ones refresh the citation count. Returns how many were new."""
    if not works:
        return 0
    known = await db.query_many(
        "SELECT openalex_id FROM research_papers WHERE openalex_id = ANY($1::text[])",
        [[w.openalex_id for w in works]],
    )
    known_ids = {r["openalex_id"] for r in known}
    new = 0
    for w in works:
        if w.openalex_id in known_ids:
            await db.execute(
                "UPDATE research_papers SET cited_by = $2, open_access = $3, updated_at = NOW() WHERE openalex_id = $1",
                [w.openalex_id, w.cited_by, w.open_access],
            )
            continue
        await db.execute(
            """INSERT INTO research_papers
                   (title, authors, journal, publisher, year, published_date, doi, url, abstract, open_access,
                    cited_by, openalex_id, search_query, pests, actives, created_at, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, '{}', '{}', NOW(), NOW())
               ON CONFLICT (openalex_id) DO NOTHING""",
            [w.title, w.authors, w.journal, w.publisher, w.year, w.published_date, w.doi, w.url, w.abstract,
             w.open_access, w.cited_by, w.openalex_id, w.query],
        )
        new += 1
    return new


async def _store_review(paper_id: str, r: review.Review) -> None:
    await db.execute(
        """UPDATE research_papers SET relevance = $2, theme = $3, summary = $4, insight = $5, pests = $6,
                  actives = $7, ai_model = $8, reviewed_at = NOW(), updated_at = NOW()
            WHERE id = $1""",
        [paper_id, r.relevance, r.theme, r.summary, r.insight, r.pests, r.actives, review.model()],
    )


async def review_pending(run_id: Optional[int] = None, limit: int = MAX_REVIEW_PER_RUN) -> dict:
    """Review waiting papers, newest first, batch by batch, until none are left, `limit` is reached or Groq
    says its limit is used up. Returns {reviewed, kept, note}."""
    if not api_key():
        return {"reviewed": 0, "kept": 0, "note": "AI review skipped: GROQ_API_KEY is not set"}
    reviewed = kept = 0
    note = None
    tried: set[str] = set()  # papers the AI skipped are not asked about again in this run
    while reviewed < limit:
        batch = await db.query_many(
            f"""SELECT id, title, abstract, journal, year FROM research_papers
                 WHERE {PENDING_SQL} AND NOT (id::text = ANY($1::text[]))
                 ORDER BY published_date DESC NULLS LAST LIMIT $2""",
            [list(tried), review.BATCH],
        )
        if not batch:
            break
        tried.update(str(p["id"]) for p in batch)
        try:
            try:
                results = await review.review_batch(batch)
            except GroqRateLimited:
                await asyncio.sleep(RATE_LIMIT_WAIT_S)
                results = await review.review_batch(batch)
        except GroqRateLimited:
            note = "Groq limit reached; the waiting papers are reviewed automatically later"
            break
        except Exception as error:  # noqa: BLE001 — one bad batch shouldn't stop the run
            logger.warning(f"Paper review batch failed: {error}")
            continue
        for paper_id, r in results.items():
            await _store_review(paper_id, r)
            reviewed += 1
            kept += r.relevance >= review.MIN_RELEVANCE
        if run_id is not None:
            await _progress(run_id, reviewed=reviewed, kept=kept, pending=await pending_count())
    return {"reviewed": reviewed, "kept": kept, "note": note}


async def _finish(run_id: int, result: dict, extra_note: Optional[str] = None) -> None:
    notes = [n for n in (result["note"], extra_note) if n]
    await _progress(
        run_id, status="done", finished_at=_now(), reviewed=result["reviewed"], kept=result["kept"],
        pending=await pending_count(), note="; ".join(notes) or None,
    )


async def _fail(run_id: int, error: Exception) -> None:
    logger.error(f"Papers run {run_id} failed: {error}")
    await _progress(run_id, status="failed", finished_at=_now(), error=str(error)[:500])


async def _run_search(run_id: int, years: int) -> None:
    try:
        since = date.today() - timedelta(days=365 * years)
        works: dict[str, openalex.Work] = {}
        failed = 0
        async with httpx.AsyncClient(timeout=30, headers={"User-Agent": openalex.USER_AGENT}) as client:
            for q in openalex.QUERIES:
                try:
                    for w in await openalex.search(q, since, client=client):
                        works.setdefault(w.openalex_id, w)
                except Exception as error:  # noqa: BLE001
                    failed += 1
                    logger.warning(f"OpenAlex search failed for {q!r}: {error}")
        if failed == len(openalex.QUERIES):
            raise RuntimeError("OpenAlex could not be reached (or its daily limit is used up)")

        saved = await _save([w for w in works.values() if openalex.is_on_topic(w)])
        await _progress(run_id, found=len(works), saved=saved, pending=await pending_count())
        result = await review_pending(run_id)
        await _finish(run_id, result, f"{failed} of {len(openalex.QUERIES)} searches failed" if failed else None)
    except Exception as error:  # noqa: BLE001
        await _fail(run_id, error)


async def _run_review(run_id: int) -> None:
    try:
        await _progress(run_id, pending=await pending_count())
        await _finish(run_id, await review_pending(run_id))
    except Exception as error:  # noqa: BLE001
        await _fail(run_id, error)
