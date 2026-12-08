"""
Five years of topic news, a month at a time (python -m app.news.cli backfill).

Every topic x country x month is a row of news_backfill_windows. The backfill takes the newest month still
pending, searches it, saves what it keeps, marks the row done and prints one line, so it can be stopped
(Ctrl+C) and started again and carries on where it was. When Google refuses searches the window goes back to
pending and the backfill waits (5, 15, 30, then 60 minutes) before carrying on.
"""
import asyncio
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional

from app.db.connection import db
from app.news.classifier import ai_available
from app.news.google_news import search_range
from app.news.store import assign_clusters
from app.news.topic_news import GoogleRefused, Search, TopicResult, pause_ms, search_topic
from app.news.topics import Topic

STALE_MINUTES = 15
REFUSAL_WAITS_MIN = [5, 15, 30, 60]

Printer = Callable[[str], None]


def months_back(today: date, years: int) -> list[date]:
    """First day of this month and of each month before it, `years` years in all, newest first."""
    out = []
    y, m = today.year, today.month
    for _ in range(years * 12):
        out.append(date(y, m, 1))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


def month_end(month: date) -> date:
    """The first day of the next month (the search runs up to, not including, it)."""
    return date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def window_line(done: int, total: int, w: dict, r: Optional[TopicResult]) -> str:
    """
    One terminal line per window searched:
      [  12/1560] 2026-11 | Mosquitoes                  | IN | 1 search  | found 42 | related 31 (28 new)
    A month in which nothing about the topic was found shows "related NA".
    """
    head = f"[{str(done).rjust(len(str(total)))}/{total}] {w['month']:%Y-%m} | {w['topic']:<28} | {w['country']}"
    if r is None:
        return head
    searches = f"{r.searches} search{'es' if r.searches != 1 else ''}"
    related = f"related {r.kept} ({r.saved} new)" if r.kept else "related NA"
    return f"{head} | {searches:<11} | found {str(r.found).ljust(3)} | {related}"


async def plan(topics: list[Topic], countries: list[str], months: list[date]) -> int:
    """Adds the windows not planned yet. Returns how many were added."""
    rows = [(m, t.name, c) for m in months for t in topics for c in countries]
    result = await db.execute(
        """INSERT INTO news_backfill_windows (month, topic, country)
           SELECT * FROM unnest($1::date[], $2::text[], $3::text[])
           ON CONFLICT (topic, country, month) DO NOTHING""",
        [[r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]],
    )
    return int((result or "0").split()[-1])


async def reset_stale() -> int:
    """Windows left 'running' by a backfill that stopped go back to pending."""
    result = await db.execute(
        """UPDATE news_backfill_windows SET status = 'pending', claimed_at = NULL
            WHERE status = 'running' AND claimed_at < NOW() - make_interval(mins => $1)""",
        [STALE_MINUTES],
    )
    return int((result or "0").split()[-1])


async def retry_failed(topics: list[Topic], countries: list[str]) -> int:
    result = await db.execute(
        """UPDATE news_backfill_windows SET status = 'pending', error = NULL
            WHERE status = 'failed' AND topic = ANY($1::text[]) AND country = ANY($2::text[])""",
        [[t.name for t in topics], countries],
    )
    return int((result or "0").split()[-1])


async def claim_next(topics: list[Topic], countries: list[str], oldest: date) -> Optional[dict]:
    """The newest pending window, marked running (two backfills never take the same window)."""
    return await db.query_one(
        """UPDATE news_backfill_windows SET status = 'running', claimed_at = NOW()
            WHERE id = (SELECT id FROM news_backfill_windows
                         WHERE status = 'pending' AND topic = ANY($1::text[]) AND country = ANY($2::text[])
                           AND month >= $3
                         ORDER BY month DESC, id LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING *""",
        [[t.name for t in topics], countries, oldest],
    )


async def _release(window_id: int) -> None:
    await db.execute("UPDATE news_backfill_windows SET status = 'pending', claimed_at = NULL WHERE id = $1", [window_id])


async def _finish(window_id: int, r: TopicResult) -> None:
    await db.execute(
        """UPDATE news_backfill_windows SET status = 'done', searches = $2, found = $3, kept = $4, saved = $5,
                  error = NULL, finished_at = NOW() WHERE id = $1""",
        [window_id, r.searches, r.found, r.kept, r.saved],
    )


async def _fail(window_id: int, error: str) -> None:
    await db.execute(
        "UPDATE news_backfill_windows SET status = 'failed', error = $2, finished_at = NOW() WHERE id = $1",
        [window_id, error[:1000]],
    )


async def progress(topics: list[Topic], countries: list[str], oldest: date) -> dict:
    """Windows by status, and the stories found, kept and saved so far."""
    row = await db.query_one(
        """SELECT COUNT(*)::int AS total,
                  COUNT(*) FILTER (WHERE status = 'done')::int AS done,
                  COUNT(*) FILTER (WHERE status = 'failed')::int AS failed,
                  COUNT(*) FILTER (WHERE status = 'pending')::int AS pending,
                  COUNT(*) FILTER (WHERE status = 'running')::int AS running,
                  COUNT(*) FILTER (WHERE status = 'done' AND kept = 0)::int AS empty,
                  COALESCE(SUM(searches), 0)::int AS searches, COALESCE(SUM(found), 0)::int AS found,
                  COALESCE(SUM(kept), 0)::int AS kept, COALESCE(SUM(saved), 0)::int AS saved
             FROM news_backfill_windows
            WHERE topic = ANY($1::text[]) AND country = ANY($2::text[]) AND month >= $3""",
        [[t.name for t in topics], countries, oldest],
    )
    return row or {}


@dataclass
class BackfillOptions:
    topics: list[Topic]
    countries: list[str]
    years: int = 5
    ai: bool = False
    retry_failed: bool = False


async def run_backfill(options: BackfillOptions, out: Printer = print, search: Search = search_range) -> dict:
    """Searches every pending window, newest month first, printing a line for each. Returns the progress."""
    months = months_back(date.today(), options.years)
    oldest = months[-1]
    added = await plan(options.topics, options.countries, months)
    stale = await reset_stale()
    again = await retry_failed(options.topics, options.countries) if options.retry_failed else 0

    ai_model: Optional[str] = None
    if options.ai:
        ai = await ai_available()
        ai_model = ai["model"] if ai["ok"] else None
        if not ai_model:
            out(f"AI not available ({ai.get('reason')}); headlines are judged by the rules only")

    p = await progress(options.topics, options.countries, oldest)
    total = p["total"]
    done = p["done"] + p["failed"]
    out(
        f"Backfill: {len(options.topics)} topics x {', '.join(options.countries)} x {len(months)} months "
        f"({oldest:%Y-%m} to {months[0]:%Y-%m}) = {total} windows; {p['done']} done, {p['failed']} failed, "
        f"{p['pending'] + p['running']} to go"
        + (f" ({added} new)" if added else "") + (f"; {stale} interrupted windows taken up again" if stale else "")
        + (f"; {again} failed windows tried again" if again else "")
    )
    out(f"Judged by {'the rules, then ' + ai_model if ai_model else 'the rules (no AI)'}; "
        f"{pause_ms() / 1000:g} s between searches. Ctrl+C stops; run the same command to carry on.")

    refusals = 0
    pause = pause_ms()
    while True:
        w = await claim_next(options.topics, options.countries, oldest)
        if not w:
            break
        topic = next(t for t in options.topics if t.name == w["topic"])
        try:
            r = await search_topic(topic, w["month"], month_end(w["month"]), w["country"], ai_model, search=search)
        except GoogleRefused as error:
            await _release(w["id"])
            wait = REFUSAL_WAITS_MIN[min(refusals, len(REFUSAL_WAITS_MIN) - 1)]
            refusals += 1
            out(f"{window_line(done, total, w, None)} | Google refused the search ({error}); waiting {wait} min, then carrying on")
            await asyncio.sleep(wait * 60)
            continue
        except asyncio.CancelledError:
            await _release(w["id"])
            raise
        except Exception as error:  # noqa: BLE001
            done += 1
            await _fail(w["id"], str(error))
            out(f"{window_line(done, total, w, None)} | failed: {error}")
            await asyncio.sleep(pause / 1000)
            continue
        refusals = 0
        done += 1
        await _finish(w["id"], r)
        out(window_line(done, total, w, r))
        await asyncio.sleep(pause / 1000)

    out("All windows searched. Grouping stories that report the same event…")
    changed = await assign_clusters(days=options.years * 366 + 31)
    out(f"{changed} stories grouped.")
    return await progress(options.topics, options.countries, oldest)


def summary_line(p: dict) -> str:
    return (
        f"Windows: {p.get('done', 0)}/{p.get('total', 0)} done, {p.get('failed', 0)} failed, "
        f"{p.get('pending', 0) + p.get('running', 0)} to go, {p.get('empty', 0)} with nothing related · "
        f"{p.get('searches', 0)} searches · {p.get('found', 0)} found · {p.get('kept', 0)} related · "
        f"{p.get('saved', 0)} new stories saved"
    )
