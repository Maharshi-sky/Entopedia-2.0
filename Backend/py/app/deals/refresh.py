"""Refresh deals: search Google News, let the AI read each new headline, save the deals.

A run is logged in deal_refresh_runs (one at a time, even with several API workers). Every headline the AI
read is remembered in deal_articles, so later runs only send new headlines to Groq. One deal reported by
several outlets is one row (deal_key), with every outlet in `sources`.
"""
import asyncio
from decimal import Decimal
from datetime import datetime, timezone
from typing import Optional

import asyncpg

from app.db.connection import db
from app.deals import alerts, extract, search
from app.news.images import resolve_google
from app.news.types import Story
from app.services.groq_service import GroqRateLimited, api_key
from app.utils.logger import logger
from app.utils.tasks import spawn

STALE_MINUTES = 15
RATE_LIMIT_WAIT_S = 30
MAX_CHECK_PER_RUN = 400


class DealRefreshRunning(RuntimeError):
    def __init__(self, run: Optional[dict]):
        super().__init__("A deals refresh is already running")
        self.run = run


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def latest_run() -> Optional[dict]:
    return await db.query_one("SELECT * FROM deal_refresh_runs ORDER BY id DESC LIMIT 1", [])


async def close_stale_runs() -> None:
    await db.execute(
        """UPDATE deal_refresh_runs SET status = 'failed', finished_at = NOW(), error = 'Stopped (the API restarted)'
            WHERE status = 'running' AND COALESCE(heartbeat_at, started_at) < NOW() - make_interval(mins => $1)""",
        [STALE_MINUTES],
    )


async def start_refresh(user_id: Optional[str], years: int = 2) -> dict:
    await close_stale_runs()
    running = await db.query_one("SELECT * FROM deal_refresh_runs WHERE status = 'running' LIMIT 1", [])
    if running:
        raise DealRefreshRunning(running)
    try:
        run = await db.query_one(
            "INSERT INTO deal_refresh_runs (status, started_by, years, heartbeat_at) VALUES ('running', $1, $2, NOW()) RETURNING *",
            [user_id, years],
        )
    except asyncpg.UniqueViolationError:
        raise DealRefreshRunning(await db.query_one("SELECT * FROM deal_refresh_runs WHERE status = 'running' LIMIT 1", []))
    spawn(_run(run["id"], years))
    return run


async def _progress(run_id: int, **fields) -> None:
    fields["heartbeat_at"] = _now()
    sets = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(fields))
    await db.execute(f"UPDATE deal_refresh_runs SET {sets} WHERE id = $1", [run_id, *fields.values()])


async def _unseen(stories: list[Story]) -> list[Story]:
    if not stories:
        return []
    seen = await db.query_many("SELECT url FROM deal_articles WHERE url = ANY($1::text[])", [[s.url for s in stories]])
    known = {r["url"] for r in seen}
    return [s for s in stories if s.url not in known]


# How far apart two reports of one deal can be: an IPO is in the news from the first plan to listing, and an
# acquisition from signing to closing, often over a year. Beyond 90 days extract.same_deal is stricter.
MATCH_WINDOW_DAYS = 400


async def _existing_match(e: extract.Extracted, when: datetime) -> Optional[dict]:
    """A saved deal this headline reports too (other outlets name it differently or report it later)."""
    types = ["Acquisition", "Investment"] if e.type in ("Acquisition", "Investment") else [e.type]
    candidates = await db.query_many(
        """SELECT id, deal_key, deal_type, company, counterparties, deal_date FROM deals
            WHERE deal_type = ANY($1::text[])
              AND deal_date BETWEEN $2::date - $3::int AND $2::date + $3::int
            -- a listed deal first; a dismissed one still matches, so a deal marked not relevant stays hidden
            ORDER BY dismissed, (deal_type = $4) DESC, abs(deal_date - $2::date)""",
        [types, when.date(), MATCH_WINDOW_DAYS, e.type],
    )
    return next((c for c in candidates
                 if extract.same_deal(e, c, (c["deal_date"] - when.date()).days)), None)


async def known_parties() -> list[str]:
    rows = await db.query_many("SELECT DISTINCT unnest(counterparties) AS name FROM deals", [])
    return sorted((r["name"] for r in rows if r["name"]), key=len)


LINK_PAUSE_S = 1.5


async def publisher_link(url: str) -> Optional[str]:
    """The publisher's own link behind a news.google.com link, so readers never go through Google (which
    blocks a network after many automated searches). None when Google does not answer (try again later)."""
    if "news.google.com" not in (url or ""):
        return url or None
    try:
        link = await resolve_google(url)
    except Exception as error:  # noqa: BLE001 -- blocked or offline: keep the Google link for now
        logger.info(f"Deals: could not resolve a Google News link ({error})")
        return None
    finally:
        await asyncio.sleep(LINK_PAUSE_S)
    return link if link and "news.google.com" not in link else None


async def save_deal(e: extract.Extracted, story: Story) -> tuple[str, bool]:
    """Insert the deal, or add this outlet to the one already saved. Returns (deal id, inserted)."""
    when = search.published_at(story) or _now()
    link = await publisher_link(story.url) or story.url
    source = {"source": story.publisher, "url": link, "published": when.isoformat()}
    parties = extract.canonical_parties(e.counterparties, await known_parties())
    match = await _existing_match(e, when)
    key = match["deal_key"] if match else extract.deal_key(e, when.date().isoformat())
    row = await db.query_one(
        """INSERT INTO deals (deal_key, deal_date, deal_type, company, counterparties, headline, amount, currency,
                              stake_percent, stage, segment, region, sources, ai_model, status, status_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $16, $17)
           ON CONFLICT (deal_key) DO UPDATE SET
               sources = CASE WHEN deals.sources @> jsonb_build_array(jsonb_build_object('url', $15::text))
                              THEN deals.sources ELSE deals.sources || EXCLUDED.sources END,
               -- an admin's edit is kept; otherwise new outlets may name more buyers/investors
               counterparties = CASE WHEN deals.edited_at IS NULL
                                     THEN ARRAY(SELECT DISTINCT unnest(deals.counterparties || EXCLUDED.counterparties))
                                     ELSE deals.counterparties END,
               amount = COALESCE(deals.amount, EXCLUDED.amount),
               currency = CASE WHEN deals.amount IS NULL THEN EXCLUDED.currency ELSE deals.currency END,
               stake_percent = COALESCE(deals.stake_percent, EXCLUDED.stake_percent),
               deal_date = CASE WHEN deals.edited_at IS NULL THEN LEAST(deals.deal_date, EXCLUDED.deal_date)
                                ELSE deals.deal_date END,
               -- the newest article says where the deal stands now
               status = CASE WHEN deals.edited_at IS NULL
                                  AND (deals.status_at IS NULL OR EXCLUDED.status_at >= deals.status_at)
                             THEN EXCLUDED.status ELSE deals.status END,
               status_at = GREATEST(deals.status_at, EXCLUDED.status_at),
               updated_at = NOW()
           RETURNING id, (xmax = 0) AS inserted""",
        [key, when.date(), e.type, e.company, parties,
         e.headline or story.title, None if e.amount is None else Decimal(str(e.amount)), e.currency, e.stake_percent,
         e.stage, e.segment, e.region, [source], extract.model(), link, e.status, when],
    )
    if row["inserted"]:
        try:
            await alerts.alert_deal_id(str(row["id"]))
        except Exception as error:  # noqa: BLE001 -- an alert must never break saving a deal
            logger.warning(f"Deals: competitor alert failed: {error}")
    return str(row["id"]), bool(row["inserted"])


async def tidy_saved(link_limit: int = 30) -> dict:
    """Bring saved deals up to the current rules: one name per buyer/investor, publisher links instead of
    Google links (a few per run, while Google allows), and a status for deals saved before statuses existed."""
    # 1. buyer/investor names, shortest first so "BASF" is known before "BASF Agricultural Solutions"
    rows = await db.query_many("SELECT id, counterparties FROM deals", [])
    known: list[str] = []
    for name in sorted({n for r in rows for n in (r["counterparties"] or [])}, key=len):
        known.append(extract.canonical_party(name, known))
    renamed = 0
    for r in rows:
        fixed = extract.canonical_parties(r["counterparties"] or [], known)
        if fixed != (r["counterparties"] or []):
            await db.execute("UPDATE deals SET counterparties = $2, updated_at = NOW() WHERE id = $1", [r["id"], fixed])
            renamed += 1

    # 2. publisher links
    resolved = 0
    blocked = False
    for r in await db.query_many("SELECT id, sources FROM deals WHERE sources::text LIKE '%news.google.com%'", []):
        sources = list(r["sources"] or [])
        changed = False
        for src in sources:
            if resolved >= link_limit or blocked or "news.google.com" not in str(src.get("url", "")):
                continue
            link = await publisher_link(src["url"])
            if link is None:
                blocked = True  # Google refused: stop asking until the next run
                continue
            src["url"] = link
            resolved += 1
            changed = True
        if changed:
            await db.execute("UPDATE deals SET sources = $2, updated_at = NOW() WHERE id = $1", [r["id"], sources])

    # 3. statuses for deals saved before statuses existed
    statused = 0
    todo = await db.query_many(
        """SELECT d.id, d.headline, d.deal_type,
                  (SELECT a.title FROM deal_articles a WHERE a.deal_id = d.id
                    ORDER BY a.published DESC NULLS LAST LIMIT 1) AS latest
             FROM deals d WHERE d.status IS NULL""",
        [],
    )
    if todo and api_key():
        for start in range(0, len(todo), extract.BATCH):
            batch = todo[start:start + extract.BATCH]
            try:
                found = await extract.status_batch(
                    [{"id": str(i), "type": d["deal_type"], "title": d["latest"] or d["headline"]} for i, d in enumerate(batch)]
                )
            except Exception as error:  # noqa: BLE001
                logger.warning(f"Deals: status check failed: {error}")
                break
            for i, d in enumerate(batch):
                if str(i) in found:
                    await db.execute("UPDATE deals SET status = $2, updated_at = NOW() WHERE id = $1", [d["id"], found[str(i)]])
                    statused += 1
    return {"renamed": renamed, "links": resolved, "links_blocked": blocked, "statused": statused}


async def _remember(story: Story, verdict: str, deal_id: Optional[str]) -> None:
    await db.execute(
        """INSERT INTO deal_articles (url, title, source, published, query, deal_id, verdict)
           VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (url) DO NOTHING""",
        [story.url, story.title[:1000], story.publisher[:255], search.published_at(story), story.query, deal_id, verdict],
    )


async def check_stories(stories: list[Story], run_id: Optional[int] = None) -> dict:
    """Send headlines to the AI in batches and save what it finds. Returns counts and a note."""
    checked = new = updated = failed_saves = 0
    note = None
    for start in range(0, len(stories), extract.BATCH):
        batch = stories[start:start + extract.BATCH]
        articles = [{"id": str(i), "title": s.title, "source": s.publisher, "published": s.published or ""}
                    for i, s in enumerate(batch)]
        try:
            try:
                results = await extract.extract_batch(articles)
            except GroqRateLimited:
                await asyncio.sleep(RATE_LIMIT_WAIT_S)
                results = await extract.extract_batch(articles)
        except GroqRateLimited:
            note = "Groq limit reached; the remaining headlines are read on the next refresh"
            break
        except Exception as error:  # noqa: BLE001 — one bad batch shouldn't stop the run
            logger.warning(f"Deals: AI batch failed: {error}")
            continue
        for i, story in enumerate(batch):
            e = results.get(str(i))
            if e is None:
                continue  # the AI skipped it: try again next run
            deal_id = None
            if e.verdict == "deal":
                try:
                    deal_id, inserted = await save_deal(e, story)
                except Exception as error:  # noqa: BLE001 -- one bad save shouldn't stop the run
                    # Not remembered either, so the next refresh reads this headline again.
                    logger.warning(f"Deals: could not save '{story.title[:80]}': {error}")
                    failed_saves += 1
                    continue
                new += inserted
                updated += not inserted
            await _remember(story, e.verdict, deal_id)
            checked += 1
        if run_id is not None:
            await _progress(run_id, checked=checked, deals_new=new, deals_updated=updated)
    if failed_saves:
        saved_note = f"{failed_saves} deal(s) could not be saved (see the backend log); they are retried next refresh"
        note = f"{note}; {saved_note}" if note else saved_note
    return {"checked": checked, "new": new, "updated": updated, "note": note}


async def _run(run_id: int, years: int) -> None:
    try:
        if not api_key():
            raise RuntimeError("GROQ_API_KEY is not set, so headlines can't be read")
        stories, failed = await search.gather(365 * years)
        if failed == len(search.queries()):
            raise RuntimeError("Google News could not be reached")
        todo = (await _unseen(stories))[:MAX_CHECK_PER_RUN]
        await _progress(run_id, found=len(stories))
        result = await check_stories(todo, run_id)
        try:
            await tidy_saved()
        except Exception as error:  # noqa: BLE001 -- tidying must never fail the refresh
            logger.warning(f"Deals: tidy failed: {error}")
        notes = [n for n in (result["note"], f"{failed} of {len(search.queries())} searches failed" if failed else None) if n]
        await _progress(
            run_id, status="done", finished_at=_now(), checked=result["checked"], deals_new=result["new"],
            deals_updated=result["updated"], note="; ".join(notes) or None,
        )
    except Exception as error:  # noqa: BLE001
        logger.error(f"Deals refresh {run_id} failed: {error}")
        await _progress(run_id, status="failed", finished_at=_now(), error=str(error)[:500])
