"""
Patents that mention each ingredient in pest-control use: region by region (the Ingredients Watch countries), then
worldwide, with when the patents in force are expected to expire (the "patent cliff").

Source: Google Patents (patents.google.com), which covers the main patent offices and gives each patent family's
status per country (ACTIVE / NOT_ACTIVE) from legal-event data. Read through the app's HTTP client: direct, or
through Zyte when Google refuses automated requests (it does after a few quick ones).

Search: the ingredient's name in the title or abstract AND a pest-control word (insect, mosquito, repellent…) in the
title or abstract, priority date within the last 21 years (older families have run out their 20-year term),
grouped by patent family.

  EU  European Patent Office (EP) families           GB  GB national families, plus EP families (an EP patent is
  US  USPTO   BR  INPI   AU  IP Australia                validated in the UK; marked "via EP")
  IN  Google Patents has Indian filings as bibliographic records only (no title or abstract to search), so India
      counts the families found worldwide that include an Indian filing. Their Indian legal status is not
      published as data: those are "status unknown", to be checked on the Indian Patent Office's InPASS.

Expiry is estimated as filing date + 20 years, before any extension (US term adjustment, supplementary protection
certificates) or earlier lapse; Google's status already drops families that lapsed or were withdrawn.

This is a search for further review by the IP team, not a freedom-to-operate opinion.
"""
import asyncio
import html
import json
import re
from collections import Counter
from datetime import date, timedelta
from typing import Optional
from urllib.parse import quote

from app.db.connection import db
from app.news.http_client import download, is_temporary
from app.regulatory.ingredients import names
from app.utils.logger import logger

SEARCH = "https://patents.google.com/xhr/query?url={params}&exp="
PAGE = "https://patents.google.com/?{params}"
PATENT = "https://patents.google.com/patent/{number}/en"

REFRESH_DAYS = 7          # patents change slowly: a check reuses results younger than this
PER_PAGE = 100
GLOBAL_PAGES = 2          # worldwide: the 200 most relevant families
SHOW = 15                 # families listed per region
PAUSE_S = 1.5             # between searches, to stay under Google's rate limit

# Ingredients Watch country -> patent office searched
OFFICES = {"IN": ("IN", "Indian Patent Office"), "EU": ("EP", "European Patent Office"), "GB": ("GB", "UK IPO (and EP)"),
           "US": ("US", "USPTO"), "BR": ("BR", "INPI Brazil"), "AU": ("AU", "IP Australia")}

# Insect-specific words only: "repellent" alone also finds water-repellent coatings, "pest" alone finds farm
# fungicides. Names and words are quoted so Google matches them exactly (unquoted, "DEET" also finds "deer").
CONTEXT = ["mosquito", "mosquitoes", "insect", "insects", "insecticide", "insecticidal", "cockroach", "cockroaches",
           "termite", "termites", "bed bug", "bedbug", "acaricide", "acaricidal", "arthropod", "arthropods",
           "pest control", "insect repellent"]


def _any_of(terms: list[str]) -> str:
    return "(" + " OR ".join(f'{field}=("{t}")' for t in terms for field in ("TI", "AB")) + ")"


def _params(terms: list[str], country: Optional[str] = None, page: int = 0) -> str:
    since = (date.today() - timedelta(days=21 * 365 + 5)).strftime("%Y%m%d")
    p = f"q={quote(_any_of(terms) + ' ' + _any_of(CONTEXT))}&after=priority:{since}&num={PER_PAGE}&group=family"
    if country:
        p += f"&country={country}"
    if page:
        p += f"&page={page}"
    return p


async def _search(terms: list[str], country: Optional[str] = None, page: int = 0) -> tuple[int, list[dict], str]:
    """(families Google found, the families on this page, how it was fetched).
    Google (and Zyte, when Google is refusing it) turns requests away for a while after many in a row: temporary
    refusals are retried after 8, 16 and 30 seconds."""
    url = SEARCH.format(params=quote(_params(terms, country, page), safe=""))
    for wait in (8, 16, 30, None):
        try:
            data, _, via = await download(url, timeout_ms=120_000)
            break
        except Exception as error:  # noqa: BLE001
            if wait is None or not is_temporary(error):
                raise
            await asyncio.sleep(wait)
    await asyncio.sleep(PAUSE_S)
    results = json.loads(data)["results"]
    items = [it["patent"] for cl in results.get("cluster") or [] for it in cl.get("result") or [] if it.get("patent")]
    unique = list({p.get("publication_number"): p for p in items}.values())  # one family can be listed per language
    return int(results.get("total_num_results") or 0), unique, via


def _clean(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>|&hellip;", " ", text or "")).split())


def _expiry(filing: Optional[str]) -> Optional[str]:
    if not filing or not re.match(r"\d{4}-\d{2}-\d{2}", filing):
        return None
    y, m, d = (int(x) for x in filing[:10].split("-"))
    return f"{y + 20:04d}-{m:02d}-{min(d, 28) if m == 2 else d:02d}"


def _family(p: dict, office: Optional[str], via: Optional[str] = None) -> dict:
    status = {s.get("country_code"): (s.get("best_patent_stage") or {}).get("state")
              for s in (p.get("family_metadata") or {}).get("aggregated", {}).get("country_status") or []}
    state = status.get(office) if office else None
    expiry = _expiry(p.get("filing_date"))
    if state == "ACTIVE" and expiry and expiry < date.today().isoformat():
        state = "NOT_ACTIVE"   # past its 20-year term
    number = p.get("publication_number") or ""
    return {"number": number, "title": _clean(p.get("title"))[:200], "assignee": _clean(p.get("assignee"))[:120] or None,
            "priority_date": p.get("priority_date"), "filing_date": p.get("filing_date"), "grant_date": p.get("grant_date"),
            "granted": bool(p.get("grant_date")), "expiry_estimate": expiry, "state": state or "UNKNOWN", "via": via,
            "countries": sorted(c for c, s in status.items() if s == "ACTIVE"), "url": PATENT.format(number=number)}


def _region(code: str, found: int, families: list[dict], url: Optional[str], note: Optional[str] = None) -> dict:
    office, office_name = OFFICES[code]
    active = [f for f in families if f["state"] == "ACTIVE"]
    unknown = [f for f in families if f["state"] == "UNKNOWN"]
    cliff = Counter(f["expiry_estimate"][:4] for f in active if f["expiry_estimate"])
    shown = sorted(active, key=lambda f: f["expiry_estimate"] or "9999") + sorted(unknown, key=lambda f: f["filing_date"] or "", reverse=True)
    if active:
        verdict = f"{len(active)} patent famil{'y' if len(active) == 1 else 'ies'} in force"
    elif unknown:
        verdict = f"{len(unknown)} famil{'y' if len(unknown) == 1 else 'ies'} filed here; status unknown"
    elif families:
        verdict = f"{len(families)} famil{'y' if len(families) == 1 else 'ies'} found, none in force"
    else:
        verdict = "No patent found"
    return {"code": code, "office": office, "office_name": office_name, "families_found": found, "families_read": len(families),
            "active": len(active), "active_granted": sum(f["granted"] for f in active),
            "active_pending": sum(not f["granted"] for f in active), "status_unknown": len(unknown),
            "not_in_force": len(families) - len(active) - len(unknown),
            "next_expiry": min((f["expiry_estimate"] for f in active if f["expiry_estimate"]), default=None),
            "last_expiry": max((f["expiry_estimate"] for f in active if f["expiry_estimate"]), default=None),
            "cliff": [{"year": int(y), "families": n} for y, n in sorted(cliff.items())],
            "families": shown[:SHOW], "verdict": verdict, "search_url": url, "note": note}


async def search(name: str) -> dict:
    """Region by region, then worldwide, for one ingredient."""
    terms = names.patent_terms(name)
    regions: dict[str, dict] = {}

    # Worldwide first: also the source for India.
    worldwide: list[dict] = []
    total, via = 0, "direct"
    for page in range(GLOBAL_PAGES):
        found, items, via = await _search(terms, page=page)
        total = total or found
        worldwide += items
        if len(items) < PER_PAGE:
            break

    for code in ("EU", "GB", "US", "BR", "AU"):
        office = OFFICES[code][0]
        found, items, _ = await _search(terms, office)
        families = [_family(p, office) for p in items]
        if code == "GB":
            # An EP patent is validated in the UK: EP families count for GB too.
            eu = regions["EU"]
            gb_numbers = {f["number"] for f in families}
            families += [{**f, "via": "EP"} for f in eu["_all"] if f["number"] not in gb_numbers]
            found += eu["families_found"]
        regions[code] = {**_region(code, found, families, PAGE.format(params=_params(terms, office))), "_all": families}

    india = [_family(p, "IN") for p in worldwide if "IN" in _countries_any(p)]
    regions["IN"] = {**_region("IN", len(india), india, PAGE.format(params=_params(terms)),
                               "Indian filings are found through their patent families (Google Patents has no searchable "
                               "text for Indian patents); their Indian legal status is not published as data. Check on "
                               "InPASS (iprsearch.ipindia.gov.in)."), "_all": india}

    families = [_family(p, None) for p in worldwide]
    today = date.today().isoformat()
    for f in families:
        in_term = not f["expiry_estimate"] or f["expiry_estimate"] >= today
        f["state"] = "ACTIVE" if f["countries"] and in_term else "NOT_ACTIVE"
        if not in_term:
            f["countries"] = []
    active = [f for f in families if f["state"] == "ACTIVE"]
    countries = Counter(c for f in active for c in f["countries"])
    cliff = Counter(f["expiry_estimate"][:4] for f in active if f["expiry_estimate"])
    in_regions = {r["office"] for r in regions.values()}
    elsewhere = [f for f in active if not set(f["countries"]) & in_regions]
    worldwide_doc = {"families_found": total, "families_read": len(families), "active": len(active),
                     "active_outside_regions": len(elsewhere), "top_countries": countries.most_common(12),
                     "next_expiry": min((f["expiry_estimate"] for f in active if f["expiry_estimate"]), default=None),
                     "last_expiry": max((f["expiry_estimate"] for f in active if f["expiry_estimate"]), default=None),
                     "cliff": [{"year": int(y), "families": n} for y, n in sorted(cliff.items())],
                     "families": sorted(active, key=lambda f: f["expiry_estimate"] or "9999")[:SHOW],
                     "search_url": PAGE.format(params=_params(terms)), "via": via}

    for r in regions.values():
        r.pop("_all", None)
    in_force = [c for c, r in regions.items() if r["active"]]
    if in_force:
        verdict = f"Patents in force in {', '.join(in_force)}"
    elif any(r["status_unknown"] for r in regions.values()):
        verdict = "No patent found in force in the regions; Indian filings with unknown status"
    elif active:
        verdict = f"No patent in force in the regions; {len(active)} famil{'y' if len(active) == 1 else 'ies'} in force elsewhere ({', '.join(c for c, _ in countries.most_common(4))})"
    else:
        verdict = "No patent available"
    return {"terms": terms, "regions": regions, "worldwide": worldwide_doc, "verdict": verdict}


def _countries_any(p: dict) -> set[str]:
    """Every country in the family, whatever its status."""
    return {s.get("country_code") for s in (p.get("family_metadata") or {}).get("aggregated", {}).get("country_status") or []}


async def refresh(ingredient: dict, force: bool = False) -> str:
    """Searches and stores one ingredient's patents; 'skipped' when the stored result is recent enough."""
    fresh = await db.query_one(
        """SELECT 1 FROM reg_ingredient_patents
            WHERE ingredient_id = $1 AND error IS NULL AND checked_at > NOW() - make_interval(days => $2)""",
        [ingredient["id"], REFRESH_DAYS],
    )
    if fresh and not force:
        return "skipped"
    try:
        result = await search(ingredient["name"])
        await db.execute(
            """INSERT INTO reg_ingredient_patents (ingredient_id, ingredient, terms, regions, worldwide, verdict,
                                                   checked_at, error, error_at)
               VALUES ($1, $2, $3, $4, $5, $6, NOW(), NULL, NULL)
               ON CONFLICT (ingredient_id) DO UPDATE SET ingredient = EXCLUDED.ingredient, terms = EXCLUDED.terms,
                 regions = EXCLUDED.regions, worldwide = EXCLUDED.worldwide, verdict = EXCLUDED.verdict,
                 checked_at = NOW(), error = NULL, error_at = NULL""",
            [ingredient["id"], ingredient["name"], result["terms"], result["regions"], result["worldwide"],
             result["verdict"]],
        )
        return "done"
    except Exception as error:  # noqa: BLE001 -- keeps the previous result, notes the failure
        message = (str(error) or error.__class__.__name__)[:300]
        logger.warning(f"Ingredients: patent search for {ingredient['name']} failed: {message}")
        await db.execute(
            """INSERT INTO reg_ingredient_patents (ingredient_id, ingredient, error, error_at) VALUES ($1, $2, $3, NOW())
               ON CONFLICT (ingredient_id) DO UPDATE SET ingredient = EXCLUDED.ingredient, error = EXCLUDED.error,
                 error_at = NOW()""",
            [ingredient["id"], ingredient["name"], message],
        )
        return "failed"


def summary(doc: Optional[dict]) -> Optional[dict]:
    """What the grid shows per ingredient."""
    if not doc or not doc.get("regions"):
        return {"error": doc.get("error")} if doc else None
    return {"verdict": doc.get("verdict"), "checked_at": doc.get("checked_at"), "error": doc.get("error"),
            "regions": {c: {k: r.get(k) for k in ("active", "status_unknown", "families_found", "next_expiry", "last_expiry", "verdict")}
                        for c, r in doc["regions"].items()},
            "worldwide": {k: (doc.get("worldwide") or {}).get(k) for k in ("active", "families_found", "next_expiry", "last_expiry",
                                                                           "active_outside_regions", "top_countries")}}


async def refresh_all(ingredients: list[dict], force: bool, progress) -> dict:
    """Every ingredient, two at a time; `progress(done)` after each."""
    counts: Counter = Counter()
    lock = asyncio.Semaphore(2)
    done = 0

    async def one(ingredient: dict) -> None:
        nonlocal done
        async with lock:
            counts[await refresh(ingredient, force)] += 1
            done += 1
            await progress(done)

    await asyncio.gather(*(one(i) for i in ingredients))
    return dict(counts)
