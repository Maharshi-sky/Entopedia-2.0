"""
One topic, one country, one date range: search Google News, keep the headlines about the topic, save them.
Used by the five-year backfill (app/news/backfill.py, a month at a time) and by every news refresh (the last
few days).

  collect   searches the range; a range that returns nearly Google's 100-result limit is split in two and
            each half searched, so a busy month is not cut short
  judge     keeps a headline only if it names the topic, is not about crops, and is not a market report or
            from a blocked source; with the model on, the model then confirms it and picks the category
"""
import json
import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Awaitable, Callable, Optional

from app.news.classifier import is_market_report
from app.news.google_news import dedupe, search_range
from app.news.http_client import HttpError, sleep
from app.news.rules import is_blocked_source
from app.news.store import TOPIC_KEY, save_topic_stories, save_verdicts, stored_verdicts
from app.news.topics import TOPIC_CATEGORIES, Topic, is_crop_news, topic_category
from app.news.types import Story
from app.services import groq_service as groq
from app.services.groq_service import groq_service
from app.utils.logger import logger

TOPIC_PROMPT_VERSION = 1
SPLIT_AT = 90  # Google returns at most ~100 stories a search; a range this full is searched again in halves
MIN_SPLIT_DAYS = 4

Search = Callable[[str, date, date, str], Awaitable[tuple[list[Story], str]]]


class GoogleRefused(Exception):
    """Google answered a search with 403/429/503: too many searches; wait before searching again."""


def pause_ms() -> int:
    return int(os.getenv("NEWS_TOPIC_PAUSE_MS", "10000"))


def topic_countries() -> list[str]:
    """Google News editions searched for topic news: India and the international English edition."""
    return [c.strip().upper() for c in (os.getenv("NEWS_TOPIC_COUNTRIES") or "IN,US").split(",") if c.strip()]


@dataclass
class Collected:
    items: list[Story] = field(default_factory=list)
    searches: int = 0


async def collect(
    topic: Topic, start: date, end: date, country: str, search: Search = search_range, pause: Optional[int] = None,
) -> Collected:
    """Every story Google has for the topic from `start` up to `end`, duplicates removed."""
    wait = pause_ms() if pause is None else pause
    out = Collected()

    async def run(lo: date, hi: date) -> None:
        if out.searches:
            await sleep(wait)
        out.searches += 1
        try:
            found, _via = await search(topic.query, lo, hi, country)
        except HttpError as error:
            if error.status in (403, 429, 503):
                raise GoogleRefused(f"HTTP {error.status}") from error
            raise
        # Kept even when the range is split: the halves do not always return every story the whole range did.
        out.items.extend(found)
        days = (hi - lo).days
        if len(found) >= SPLIT_AT and days >= MIN_SPLIT_DAYS * 2:
            mid = lo + timedelta(days=days // 2)
            await run(lo, mid)
            await run(mid, hi)

    await run(start, end)
    out.items = dedupe(out.items)
    return out


def rule_verdict(topic: Topic, it: Story) -> bool:
    """Kept by the rules: names the topic, not about crops, not a market report, not a blocked source."""
    return (
        topic.matches(it.title) and not is_crop_news(it.title) and not is_market_report(it.title)
        and not is_blocked_source(it.publisher, it.url)
    )


def _system_prompt(topic: Topic) -> str:
    return "\n".join([
        f'You sort news headlines found by a Google News search for the topic "{topic.name}", for a company '
        "that makes household insecticides and mosquito repellents and follows entomology news.",
        "For each numbered headline give:",
        '- relevance: "related" when the headline is about this topic: household and public-health pests '
        "(mosquitoes, cockroaches, bed bugs, termites, flies, rodents, ticks, fleas), the diseases insects carry, "
        "insecticides and repellents, pest control, or insect science. Otherwise \"unrelated\": crop and farm "
        "pests, the word used for something else (a \"mosquito\" boat or aircraft, a \"bug\" in software, "
        "\"rats\" as an insult), market research press releases, and stories that only mention the topic in "
        "passing.",
        f"- category: one of {json.dumps(TOPIC_CATEGORIES)}.",
        "Judge from the headline only; do not assume facts that are not in it.",
        'Give exactly one entry per headline, using its number as "i".',
        'Reply as JSON: {"items": [{"i": 0, "relevance": "related", "category": "..."}]}',
    ])


_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "relevance": {"type": "string", "enum": ["related", "unrelated"]},
                    "category": {"type": "string", "enum": TOPIC_CATEGORIES},
                },
                "required": ["i", "relevance", "category"],
            },
        }
    },
    "required": ["items"],
}


async def _ai_sort(topic: Topic, items: list[Story], on_batch: Optional[Callable[[], Awaitable[None]]]) -> None:
    """Sets relevance and category from the model; a batch the model could not sort keeps the rules' verdict."""
    size = max(1, int(os.getenv("NEWS_AI_BATCH_SIZE", "20")))
    for start in range(0, len(items), size):
        batch = items[start : start + size]
        prompt = "\n".join(f"{i}. {it.title} ({it.publisher})" for i, it in enumerate(batch))
        try:
            reply = await groq_service.chat_json(
                prompt=prompt, system=_system_prompt(topic), model=groq.news_model(), schema=_SCHEMA,
                temperature=0, timeout_ms=int(os.getenv("NEWS_AI_TIMEOUT_MS", "180000")),
            )
            for v in reply.get("items") or []:
                i = v.get("i")
                if isinstance(i, int) and 0 <= i < len(batch):
                    batch[i].relevance = "unrelated" if v.get("relevance") == "unrelated" else "related"
                    category = v.get("category")
                    batch[i].category = category if category in TOPIC_CATEGORIES else None
        except Exception as error:  # noqa: BLE001
            logger.warning(f"Topic news AI sort failed for {topic.name} ({error}); the rules decide for these headlines")
        if on_batch:
            await on_batch()


async def judge(
    topic: Topic, items: list[Story], ai_model: Optional[str], on_batch: Optional[Callable[[], Awaitable[None]]] = None,
) -> list[Story]:
    """The headlines kept, each with kind 'related' and a category."""
    candidates = [it for it in items if rule_verdict(topic, it)]
    if not candidates:
        return []
    # Earlier verdicts (an admin's "not relevant" always; the model's from this prompt and model).
    known = await stored_verdicts(
        TOPIC_KEY, [it.title for it in candidates], TOPIC_PROMPT_VERSION if ai_model else None, ai_model,
    )
    todo = []
    for it in candidates:
        k = known.get(it.title)
        if k:
            it.relevance = "unrelated" if k["relevance"] == "unrelated" else "related"
            it.category = k["category"]
        else:
            todo.append(it)
    if ai_model and todo:
        await _ai_sort(topic, todo, on_batch)
        await save_verdicts(TOPIC_KEY, [it for it in todo if it.relevance], ai_model, TOPIC_PROMPT_VERSION)
    kept = []
    for it in candidates:
        if it.relevance == "unrelated":
            continue
        it.relevance = "related"
        if not it.category or it.category == "other":
            it.category = topic_category(topic, it.title)
        kept.append(it)
    return kept


@dataclass
class TopicResult:
    searches: int
    found: int
    kept: int
    saved: int


async def search_topic(
    topic: Topic, start: date, end: date, country: str, ai_model: Optional[str],
    on_batch: Optional[Callable[[], Awaitable[None]]] = None, search: Search = search_range,
) -> TopicResult:
    """Search, judge and save one topic for one range. Raises GoogleRefused when Google refuses."""
    got = await collect(topic, start, end, country, search)
    kept = await judge(topic, got.items, ai_model, on_batch)
    saved = await save_topic_stories(kept, topic.name, country)
    return TopicResult(searches=got.searches, found=len(got.items), kept=len(kept), saved=saved)
