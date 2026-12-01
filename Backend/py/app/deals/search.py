"""Find deal news on Google News: acquisitions, stakes, funding rounds and IPOs around household insecticides,
personal repellents, crop protection and natural/bio actives. Pest-control *service* companies are out of scope.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.news.google_news import dedupe, search_google_news
from app.news.types import Story
from app.utils.logger import logger

DEAL_WORDS = "(acquisition OR acquires OR acquire OR stake OR merger OR invests OR investment OR funding OR raises OR IPO)"

# Companies whose deals the team follows (household insecticide and repellent brand owners, actives makers).
COMPANIES = [
    "Godrej Consumer Products",
    "Reckitt",
    "SC Johnson",
    "Jyothy Labs",
    "Dabur",
    "Spectrum Brands",
    "Sumitomo Chemical",
    "Bayer Crop Science",
    "BASF Agricultural",
    "Syngenta",
    "UPL",
    "PI Industries",
    "Dhanuka Agritech",
    "Rallis India",
    "FMC Corporation",
    "Corteva",
    "Best Agrolife",
]

TOPICS = [
    "mosquito repellent brand acquisition",
    "household insecticide company acquisition",
    "mosquito repellent startup raises funding",
    "insect repellent company acquires",
    "biopesticide startup raises funding",
    "biopesticide company acquisition",
    "agrochemical company acquisition India",
    "agrochemical company IPO India",
    "crop protection company stake acquisition",
]


def queries() -> list[str]:
    return [f'"{c}" {DEAL_WORDS}' for c in COMPANIES] + TOPICS


def published_at(story: Story) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(story.published) if story.published else None
    except ValueError:
        return None


def recent(items: list[Story], days: int, now: Optional[datetime] = None) -> list[Story]:
    """Google ignores `when:` on some queries, so the date window is enforced here."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    out = []
    for s in items:
        when = published_at(s)
        if when and when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when and when >= cutoff:
            out.append(s)
    return out


# Google blocks a network that searches too fast ("We're sorry... automated queries"), which also blocks people
# on that network opening Google News links. So searches are spaced out, and a run stops once Google refuses.
PAUSE_S = 3.0
STOP_AFTER_FAILURES = 3


async def gather(days: int, country: str = "IN", pause_s: float = PAUSE_S) -> tuple[list[Story], int]:
    """All deal-looking stories from the last `days` days. Returns (stories, failed or skipped query count)."""
    found: list[Story] = []
    failed = in_a_row = 0
    qs = queries()
    for n, q in enumerate(qs):
        if in_a_row >= STOP_AFTER_FAILURES:
            logger.warning("Deals: Google News keeps refusing; the remaining searches wait for the next run")
            return recent(dedupe(found), days), failed + (len(qs) - n)
        try:
            items, _via = await search_google_news(q, days, country)
            found.extend(items)
            in_a_row = 0
        except Exception as error:  # noqa: BLE001
            failed += 1
            in_a_row += 1
            logger.warning(f"Deals: Google News search failed for {q!r}: {error}")
        await asyncio.sleep(pause_s)
    return recent(dedupe(found), days), failed
