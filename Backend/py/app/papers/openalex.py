"""Search OpenAlex (https://openalex.org), a free index of 250M+ scholarly works.

It covers Elsevier/ScienceDirect, MDPI, Springer, Wiley and the rest, so one search reaches all of them.
No key is needed (about 100 searches a day); set OPENALEX_API_KEY for a higher daily limit.
"""
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

import httpx

API = "https://api.openalex.org/works"
USER_AGENT = "Entopedia research-papers/1.0"
SELECT = ",".join([
    "id", "doi", "title", "publication_year", "publication_date", "primary_location", "open_access",
    "cited_by_count", "authorships", "abstract_inverted_index",
])

# What the household pest-control team follows: its actives, pests and formats.
QUERIES = [
    "transfluthrin mosquito",
    "metofluthrin spatial repellent",
    "prallethrin OR allethrin mosquito coil",
    "liquid vaporizer mosquito repellent",
    "pyrethroid resistance Aedes aegypti",
    "insecticide resistance Anopheles India",
    "Culex quinquefasciatus insecticide resistance",
    "German cockroach Blattella germanica bait resistance",
    "fipronil OR imidacloprid cockroach gel bait",
    "botanical mosquito repellent citronella OR eucalyptus OR neem",
    "DEET OR picaridin topical repellent efficacy",
    "nootkatone repellent",
    "household insecticide aerosol exposure health",
    "ant bait boric acid",
]

# A paper must mention one of these to be worth an AI review (cheap first filter).
PEST_WORDS = re.compile(
    r"mosquit|aedes|anopheles|culex|cockroach|blattell|insecticid|repellen|pyrethr|larvicid|"
    r"termite|bed ?bug|cimex|\bants?\b|housefl|vector control|dengue|malaria|chikungunya",
    re.I,
)


@dataclass
class Work:
    openalex_id: str
    title: str
    abstract: str
    year: Optional[int]
    published_date: Optional[date]
    journal: Optional[str]
    publisher: Optional[str]
    doi: Optional[str]
    url: Optional[str]
    open_access: bool
    cited_by: int
    authors: list[str] = field(default_factory=list)
    query: str = ""


def abstract_text(inverted: Optional[dict]) -> str:
    """OpenAlex stores abstracts as {word: [positions]}; put the words back in order."""
    if not inverted:
        return ""
    slots: dict[int, str] = {}
    for word, positions in inverted.items():
        for p in positions:
            slots[p] = word
    return " ".join(slots[i] for i in sorted(slots))


def _date(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse_work(raw: dict, query: str = "") -> Optional[Work]:
    title = re.sub(r"<[^>]+>", "", (raw.get("title") or "")).strip()
    oid = str(raw.get("id") or "").rsplit("/", 1)[-1]
    if not title or not oid:
        return None
    loc = raw.get("primary_location") or {}
    src = loc.get("source") or {}
    doi = raw.get("doi") or None
    authors = [
        (a.get("author") or {}).get("display_name")
        for a in (raw.get("authorships") or [])[:6]
    ]
    return Work(
        openalex_id=oid,
        title=title[:1000],
        abstract=abstract_text(raw.get("abstract_inverted_index"))[:6000],
        year=raw.get("publication_year"),
        published_date=_date(raw.get("publication_date")),
        journal=(src.get("display_name") or None),
        publisher=(src.get("host_organization_name") or None),
        doi=doi.replace("https://doi.org/", "") if doi else None,
        url=loc.get("landing_page_url") or doi,
        open_access=bool((raw.get("open_access") or {}).get("is_oa")),
        cited_by=int(raw.get("cited_by_count") or 0),
        authors=[a for a in authors if a],
        query=query,
    )


def is_on_topic(work: Work) -> bool:
    return bool(PEST_WORDS.search(f"{work.title} {work.abstract}"))


async def search(query: str, since: date, per_page: int = 15, client: Optional[httpx.AsyncClient] = None) -> list[Work]:
    params = {
        "search": query,
        "filter": f"from_publication_date:{since.isoformat()},type:article",
        "per-page": str(per_page),
        "select": SELECT,
    }
    # The key goes in a header, not the URL, so it never shows up in request logs.
    key = os.getenv("OPENALEX_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key and not key.startswith("your_") else {}
    owns = client is None
    client = client or httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT})
    try:
        res = await client.get(API, params=params, headers=headers)
        res.raise_for_status()
        works = [parse_work(r, query) for r in res.json().get("results", [])]
        return [w for w in works if w]
    finally:
        if owns:
            await client.aclose()
