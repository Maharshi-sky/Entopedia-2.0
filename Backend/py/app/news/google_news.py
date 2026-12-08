"""Google News search for one brand (port of news_scraper.py: google_news, mentions, dedupe, gather)."""
import hashlib
import os
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import quote

from bs4 import BeautifulSoup

from app.news.http_client import fetch_with_fallback, sleep
from app.news.types import NewsBrand, Story

# Google News edition per country: (hl, gl, ceid)
EDITIONS: dict[str, tuple[str, str, str]] = {
    "IN": ("en-IN", "IN", "IN:en"),
    "US": ("en-US", "US", "US:en"),
    "UK": ("en-GB", "GB", "GB:en"),
    "AU": ("en-AU", "AU", "AU:en"),
    "SA": ("en-SA", "SA", "SA:en"),
    "DE": ("de", "DE", "DE:de"),
}


def _google_base() -> str:
    return (os.getenv("GOOGLE_NEWS_BASE_URL") or "https://news.google.com").rstrip("/")


def _search_pause_ms() -> int:
    return int(os.getenv("NEWS_SEARCH_PAUSE_MS", "1000"))


def search_url(query: str, days: int, country: str) -> str:
    hl, gl, ceid = EDITIONS[country]
    return f"{_google_base()}/rss/search?q={quote(f'{query} when:{days}d')}&hl={hl}&gl={gl}&ceid={ceid}"


def parse_feed(xml: str, query: str) -> list[Story]:
    soup = BeautifulSoup(xml, "xml")
    items: list[Story] = []
    for node in soup.find_all("item"):
        title_tag = node.find("title")
        link_tag = node.find("link")
        raw_title = " ".join((title_tag.get_text() if title_tag else "").split())
        link = (link_tag.get_text() if link_tag else "").strip()
        if not raw_title or not link:
            continue
        source_tag = node.find("source")
        publisher = (source_tag.get_text() if source_tag else "").strip()
        title = raw_title
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -(len(publisher) + 3)].strip()  # Google appends " - Publisher"
        pub_date_tag = node.find("pubDate")
        published: Optional[str] = None
        if pub_date_tag:
            try:
                dt = parsedate_to_datetime(pub_date_tag.get_text().strip())
                published = dt.isoformat()
            except (TypeError, ValueError):
                published = None
        items.append(Story(title=title, publisher=publisher, url=link, published=published, query=query))
    return items


def range_url(query: str, start: date, end: date, country: str) -> str:
    """A search for stories published from `start` up to, not including, `end` (Google's after:/before:)."""
    hl, gl, ceid = EDITIONS[country]
    q = f"{query} after:{start.isoformat()} before:{end.isoformat()}"
    return f"{_google_base()}/rss/search?q={quote(q)}&hl={hl}&gl={gl}&ceid={ceid}"


def _published_at(it: Story) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(it.published) if it.published else None
    except ValueError:
        return None


def within(items: list[Story], start: datetime, end: Optional[datetime] = None) -> list[Story]:
    """
    Stories published from `start` (up to `end`), and stories without a date. Google does not always keep to
    the dates asked for (with OR groups it ignores when:30d), so the feed is checked here.
    """
    out = []
    for it in items:
        at = _published_at(it)
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if at is None or (at >= start and (end is None or at < end)):
            out.append(it)
    return out


async def search_google_news(query: str, days: int, country: str) -> tuple[list[Story], str]:
    page, via = await fetch_with_fallback(search_url(query, days, country))
    # A day's slack for time zones; anything older than that was not asked for.
    since = datetime.now(timezone.utc) - timedelta(days=days + 1)
    return within(parse_feed(page.text, query), since), via


async def search_range(query: str, start: date, end: date, country: str) -> tuple[list[Story], str]:
    """Stories published from `start` up to `end` (a day's slack either side for time zones)."""
    page, via = await fetch_with_fallback(range_url(query, start, end, country))
    lo = datetime.combine(start, datetime.min.time(), timezone.utc) - timedelta(days=1)
    hi = datetime.combine(end, datetime.min.time(), timezone.utc) + timedelta(days=1)
    return within(parse_feed(page.text, query), lo, hi), via


def _escape_re(s: str) -> str:
    return re.escape(s)


def mentions(name: str, title: str) -> bool:
    """The headline names the brand as a word ("All Out", "All-Out", "Allout")."""
    parts = [_escape_re(p) for p in name.split() if p]
    # A name written in capitals ("HIT") is matched in capitals only: "Hit or Miss" and "hit-and-run" are
    # not the brand. Other names match in any case ("Mortein", "MORTEIN").
    case_sensitive = bool(re.match(r"^[^a-z]*[A-Z]{2,}[^a-z]*$", name))
    pattern = r"\b" + r"[\s\-]?".join(parts) + r"\b"
    flags = 0 if case_sensitive else re.I
    return bool(re.search(pattern, title, flags))


def normalise_headline(title: str) -> str:
    """Lower case, anything but letters and digits as a space, single spaces."""
    return re.sub(r"[^\w]+", " ", title.lower(), flags=re.UNICODE).strip()


def dedupe(items: list[Story]) -> list[Story]:
    """The same headline from several searches or outlets, once."""
    seen: set[str] = set()
    out = []
    for it in items:
        key = hashlib.md5(normalise_headline(it.title).encode()).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


# Product words any brand story may use; added to the brand's own terms in one OR group.
_CONTEXT_WORDS = ["mosquito", "cockroach", "repellent", "insecticide", "spray"]


def brand_queries(brand: NewsBrand) -> list[str]:
    """
    The searches for one brand, each followed by its exclusions as -term (Google News leaves those out):

      '"Name" (term OR term OR … OR Company)'   the brand with any of its product words or its company
      '"Name"'                                  the name alone too, unless it is an everyday word ("HIT")

    One OR group instead of one search per term: '"HIT" "cockroach spray"' needed both exact phrases and found
    almost nothing. Irrelevant stories are filtered afterwards (app/news/rules.py).
    """
    excluded = " ".join(f"-{t}" if t.startswith('"') or " " not in t else f'-"{t}"' for t in brand.exclude_terms)
    suffix = f" {excluded}" if excluded else ""
    context: list[str] = []
    for term in [*brand.search_terms, *_CONTEXT_WORDS, *([brand.company.split()[0]] if brand.company else [])]:
        t = term.strip()
        if t and t.lower() not in {c.lower() for c in context} and t.lower() != brand.name.lower():
            context.append(t)
    queries = [f'"{brand.name}" ({" OR ".join(context)}){suffix}']
    if not brand.requires_context:
        queries.append(f'"{brand.name}"{suffix}')
    return queries


async def gather(brand: NewsBrand, days: int, country: str) -> tuple[list[Story], list[str]]:
    """All searches for one brand, duplicates removed. `searches` notes each query's count or failure."""
    items: list[Story] = []
    searches: list[str] = []
    queries = brand_queries(brand)
    for i, q in enumerate(queries):
        try:
            found, via = await search_google_news(q, days, country)
            items.extend(found)
            searches.append(f"{q}: {len(found)} ({via})")
        except Exception as error:  # noqa: BLE001
            searches.append(f"{q}: failed ({error})")
        if i < len(queries) - 1:
            await sleep(_search_pause_ms())
    return dedupe(items), searches
