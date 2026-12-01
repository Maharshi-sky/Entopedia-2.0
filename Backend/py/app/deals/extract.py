"""Read deal headlines with the AI (Groq): is it a deal in our scope, and its type, parties, amount and segment.

Only what the headline says is used. An amount in US$ or rupees is kept as stated; one in EUR, GBP, CHF, CNY,
CAD, AUD, BRL or JPY is turned into US$ at that year's average rate (app/deals/fx.py). Anything else is stored as
undisclosed, so no figure is ever guessed.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from app.deals import fx
from app.services.groq_service import default_model, groq_service

DEAL_TYPES = ("Funding", "Acquisition", "Investment", "IPO")
# Where a deal stands. Only completed and announced (agreed) deals count towards totals.
STATUSES = ("completed", "announced", "planned", "delayed", "cancelled")
COUNTED_STATUSES = ("completed", "announced")
SEGMENTS = (
    "Household insecticides",
    "Personal repellents",
    "Crop protection / agrochem",
    "Natural / bio actives",
)
BATCH = 8

SYSTEM = f"""You read business news headlines for the strategy team of an Indian household insecticide company.
For each headline decide whether it reports a deal, and extract it.

A deal is: an acquisition or merger, a stake purchase, a funding round, a strategic investment, or an IPO/listing.
It is in scope only when the business involved is one of these segments:
- Household insecticides: mosquito/cockroach/ant products for homes (liquid vaporizers, coils, aerosols, gels, baits)
- Personal repellents: creams, patches, roll-ons, sprays worn on the body
- Crop protection / agrochem: pesticides, insecticides and their active ingredients for farming
- Natural / bio actives: biopesticides, botanical actives (neem, citronella), bio-based pest control
Out of scope: pest control SERVICE companies (Rentokil, Ecolab, HiCare and similar), and deals in other businesses
of the same groups (hair care, food, health, real estate, pharma), and seeds, fertiliser, farm machinery or
farm software businesses (e.g. Advanta is a seeds company, so an Advanta IPO or stake sale is out of scope,
even when its owner UPL is named). A results or profit headline that mentions a planned IPO is not a deal.
Not a deal: results, product launches, plant openings, rumours, analyst views, share price moves; and share
dealings that are not a corporate deal: promoter, family or group-company stake purchases or sales, block or bulk
deals, open-market stake changes (including a mutual fund, FII, insurer or other institutional investor raising
or cutting its holding in a listed company), buybacks, rights issues, internal restructuring or amalgamation
within a group, a company buying the remaining stake in its own subsidiary, and a company putting capital into
its own subsidiary. A demerger or spin-off of a business into a separately listed company is not an IPO and
not a deal. A company spending on its own plants, R&D centres, research hubs or facilities is not a
deal. Unsolicited bids, offers and proposals that were not agreed are not deals either (an agreed
deal that is still to close is a deal). Talks, interest from bidders, "exploring a sale", "draws interest" and
"in talks" are rumours, not deals.

Return for each headline:
- id: as given
- verdict: "deal", "not_a_deal" or "out_of_scope"
- for a deal also: type ({" | ".join(DEAL_TYPES)}),
  company (the business acquired, funded or listing, named precisely with its owner when it is a unit,
  e.g. "FMC India crop protection business"),
  counterparties (the buyers or investors only, never the seller; [] for an IPO), segment (one of: {" | ".join(SEGMENTS)}),
  amount (the money paid or raised: deal value, round size or IPO issue size, exactly as stated; never a
  valuation or market cap; null if not stated), amount_currency ("USD", "INR", "EUR", "GBP", "CHF", "CNY",
  "CAD", "AUD", "BRL", "JPY" or "OTHER"),
  amount_unit ("million", "billion", "crore", "lakh" or null), stake_percent (number or null),
  stage (e.g. "Seed", "Series A", "Full acquisition", "Minority stake", "IPO filed", "Listed"; null if unknown),
  region (country of the company; null if unknown), headline (a short neutral one-line summary, at most 15 words),
  status: "completed" (closed, or the IPO has listed), "announced" (agreed or signed, still to close),
  "planned" (an IPO being planned or filed but not listed yet, a raise being sought), "delayed" (postponed or
  pushed back) or "cancelled" (called off or withdrawn).
Use only what the headline says. Never estimate an amount."""

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["deal", "not_a_deal", "out_of_scope"]},
                    "type": {"type": ["string", "null"]},
                    "company": {"type": ["string", "null"]},
                    "counterparties": {"type": "array", "items": {"type": "string"}},
                    "segment": {"type": ["string", "null"]},
                    "amount": {"type": ["number", "null"]},
                    "amount_currency": {"type": ["string", "null"]},
                    "amount_unit": {"type": ["string", "null"]},
                    "stake_percent": {"type": ["number", "null"]},
                    "stage": {"type": ["string", "null"]},
                    "region": {"type": ["string", "null"]},
                    "headline": {"type": ["string", "null"]},
                    "status": {"type": ["string", "null"], "enum": [*STATUSES, None]},
                },
                "required": ["id", "verdict"],
            },
        }
    },
    "required": ["items"],
}


@dataclass
class Extracted:
    verdict: str
    type: Optional[str] = None
    company: Optional[str] = None
    counterparties: list[str] = field(default_factory=list)
    segment: Optional[str] = None
    amount: Optional[float] = None  # USD millions or INR crore
    currency: Optional[str] = None  # USD | INR
    stake_percent: Optional[float] = None
    stage: Optional[str] = None
    region: Optional[str] = None
    headline: Optional[str] = None
    status: str = "announced"


# How a stated amount converts to our units: US$ millions, or rupees in crore.
_UNITS = {
    ("USD", "million"): 1, ("USD", "billion"): 1000,
    ("INR", "crore"): 1, ("INR", "lakh"): 0.01, ("INR", "million"): 0.1, ("INR", "billion"): 100,
}


_FOREIGN_UNITS = {"million": 1, "billion": 1000}


def normalise_amount(amount, currency, unit, year: Optional[int] = None) -> tuple[Optional[float], Optional[str]]:
    """To US$ millions or rupees crore. Other listed currencies become US$ at `year`'s average rate."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return None, None
    cur = str(currency or "").upper()
    unit = str(unit or "").lower()
    if value <= 0:
        return None, None
    factor = _UNITS.get((cur, unit))
    if factor is not None:
        return round(value * factor, 3), cur
    if cur in fx.CURRENCIES and unit in _FOREIGN_UNITS and year:
        usd = fx.to_usd_millions(value * _FOREIGN_UNITS[unit], cur, year)
        return (usd, "USD") if usd else (None, None)
    return None, None


def _year(published) -> Optional[int]:
    m = re.match(r"(\d{4})-", str(published or ""))
    return int(m.group(1)) if m else None


def _text(v, limit: int) -> Optional[str]:
    s = " ".join(str(v).split()) if v is not None else ""
    return s[:limit] or None


def parse_items(raw, ids: list[str], years: Optional[dict[str, int]] = None) -> dict[str, Extracted]:
    """years: each headline's publication year, for turning a foreign-currency amount into US$."""
    items = raw.get("items") if isinstance(raw, dict) else None
    out: dict[str, Extracted] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or str(item.get("id")) not in ids:
            continue
        verdict = item.get("verdict")
        if verdict not in ("deal", "not_a_deal", "out_of_scope"):
            continue
        if verdict != "deal":
            out[str(item["id"])] = Extracted(verdict=verdict)
            continue
        company = _text(item.get("company"), 255)
        if item.get("type") not in DEAL_TYPES or item.get("segment") not in SEGMENTS or not company:
            out[str(item["id"])] = Extracted(verdict="not_a_deal")
            continue
        amount, currency = normalise_amount(item.get("amount"), item.get("amount_currency"), item.get("amount_unit"),
                                            (years or {}).get(str(item["id"])))
        stake = item.get("stake_percent")
        cps = item.get("counterparties") if isinstance(item.get("counterparties"), list) else []
        out[str(item["id"])] = Extracted(
            verdict="deal",
            type=item["type"],
            company=company,
            counterparties=[c for c in (_text(x, 150) for x in cps) if c][:6],
            segment=item["segment"],
            amount=amount,
            currency=currency,
            stake_percent=float(stake) if isinstance(stake, (int, float)) and 0 < stake <= 100 else None,
            stage=_text(item.get("stage"), 100),
            region=_text(item.get("region"), 100),
            headline=_text(item.get("headline"), 300),
            status=item.get("status") if item.get("status") in STATUSES else "announced",
        )
    return out


def build_prompt(articles: list[dict]) -> str:
    lines = [f"id: {a['id']} | {a.get('published', '')[:10]} | {a.get('source') or '-'} | {a['title']}" for a in articles]
    return "Headlines:\n" + "\n".join(lines)


def model() -> str:
    return default_model()


async def extract_batch(articles: list[dict]) -> dict[str, Extracted]:
    """articles: dicts with id, title, source, published. Raises GroqRateLimited / RuntimeError."""
    raw = await groq_service.chat_json(build_prompt(articles), system=SYSTEM, schema=SCHEMA, model=model())
    years = {str(a["id"]): y for a in articles if (y := _year(a.get("published")))}
    return parse_items(raw, [str(a["id"]) for a in articles], years)


def _norm(name: str) -> str:
    name = name.lower()
    name = re.sub(r"\b(ltd|limited|inc|corp|corporation|plc|pvt|private|co|company|the)\b", " ", name)
    return re.sub(r"[^a-z0-9]+", "", name)


# Words that say nothing about which company it is, left out when comparing names.
_GENERIC = {
    "ltd", "limited", "inc", "corp", "corporation", "plc", "pvt", "private", "co", "company", "the", "of", "for",
    "from", "and", "its", "india", "indian", "business", "unit", "division", "global", "rights", "key", "group",
    "holdings", "industries", "products", "crop", "protection", "agro", "agri", "chemicals", "chemical",
    "sciences", "science", "international", "stake", "brand", "brands", "s",
    # descriptions rather than names ("biocontrol startup", "insect control specialist")
    "startup", "firm", "specialist", "maker", "provider", "biocontrol", "biological", "biologicals", "insect",
    "control", "pest", "household", "unit", "assets", "portfolio", "subsidiary", "arm",
}


def name_tokens(*names: str) -> set[str]:
    words: set[str] = set()
    for n in names:
        for w in re.findall(r"[a-z0-9]+", (n or "").lower()):
            if len(w) >= 3 and w not in _GENERIC:
                words.add(w)
    return words


# Outlets call the same stake purchase an acquisition or an investment.
_SAME_KIND = {"Acquisition": "stake", "Investment": "stake"}
# Same type and reported this close together: a shared company word is enough.
CLOSE_DAYS = 90


def same_deal(e: Extracted, other: dict, days_apart: int = 0) -> bool:
    """Is a saved deal (dict with deal_type, company, counterparties) the one `e` reports?

    Same type within CLOSE_DAYS (or an IPO, which is in the news for over a year): the companies share a
    distinctive word, or the buyers/investors do while one company name is only generic.
    An acquisition reported as an investment, or the same type reported months later (announced, then
    closed): the company AND the buyers/investors must both match, so two buyers of one business stay apart."""
    mine, theirs = name_tokens(e.company or ""), name_tokens(other.get("company") or "")
    parties_overlap = name_tokens(*e.counterparties) & name_tokens(*(other.get("counterparties") or []))
    same_type = other.get("deal_type") == e.type
    if same_type and (e.type == "IPO" or abs(days_apart) <= CLOSE_DAYS):
        if mine & theirs:
            return True
        return bool(parties_overlap) and (not mine or not theirs)
    related = same_type or (_SAME_KIND.get(e.type or "") is not None
                            and _SAME_KIND.get(e.type or "") == _SAME_KIND.get(other.get("deal_type") or ""))
    return related and bool(mine & theirs) and bool(parties_overlap)


# Words that describe a company's form or which part of it, not who it is ("UPL Brazil arm" is UPL).
_PARTY_NOISE = {
    "ltd", "limited", "inc", "corp", "corporation", "plc", "pvt", "private", "co", "company", "the", "llc", "ag",
    "sa", "gmbh", "step", "down", "stepdown", "subsidiary", "arm", "unit", "its", "group", "holdings",
}
# Known names for the same company that share no word.
PARTY_ALIASES = {
    "amvac": "American Vanguard",
    "amvac chemical": "American Vanguard",
    "american vanguard corporation": "American Vanguard",
    "gcpl": "Godrej Consumer Products",
    "godrej consumer": "Godrej Consumer Products",
    "sc johnson": "SC Johnson",
    "s c johnson": "SC Johnson",
    "reckitt benckiser": "Reckitt",
    "advanta": "UPL",
    "advanta upl": "UPL",
}


def _party_words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in _PARTY_NOISE]


def canonical_party(name: str, known: list[str]) -> str:
    """One name per company: aliases first, then a known party whose distinctive words contain this name's (or
    the other way round, keeping the shorter one): "Crystal Crop Protection Limited" and "Crystal Crop" become
    "Crystal Crop"; "BASF Agricultural Solutions" becomes "BASF" once BASF is known."""
    cleaned = " ".join(name.split()).strip(" .,")
    words = _party_words(cleaned)
    if not words:
        return cleaned
    alias = PARTY_ALIASES.get(" ".join(words))
    if alias:
        return alias
    mine = set(words)
    best: Optional[str] = None
    for k in known:
        theirs = set(_party_words(k))
        if not theirs:
            continue
        # The first word must agree, so "Godrej Industries" never becomes "Godrej Consumer Products".
        if _party_words(k)[0] != words[0]:
            continue
        if theirs <= mine or mine <= theirs:
            if best is None or len(k) < len(best):
                best = k
    return best or cleaned


def canonical_parties(names: list[str], known: list[str]) -> list[str]:
    out: list[str] = []
    for n in names:
        c = canonical_party(n, known + out)
        if c and c.lower() not in {x.lower() for x in out}:
            out.append(c)
    return out


def deal_key(e: Extracted, date_iso: str) -> str:
    """Outlets reporting one deal give the same key: type, company and month. (Counterparties are left out:
    outlets name them differently, e.g. "Godrej Consumer" vs "Godrej Consumer Products".)"""
    return f"{e.type}|{_norm(e.company or '')}|{date_iso[:7]}"[:300]


STATUS_SYSTEM = """For each business deal headline say where the deal stands: "completed" (closed, or the IPO has
listed), "announced" (agreed or signed, still to close), "planned" (an IPO being planned or filed but not listed
yet, a raise being sought), "delayed" (postponed or pushed back) or "cancelled" (called off or withdrawn).
Use only the headline. Return {"items": [{"id": "...", "status": "..."}]}."""


async def status_batch(items: list[dict]) -> dict[str, str]:
    """items: dicts with id, type, title. Returns {id: status} for the answers that make sense."""
    lines = [f"id: {i['id']} | {i['type']} | {i['title']}" for i in items]
    raw = await groq_service.chat_json("Headlines:\n" + "\n".join(lines), system=STATUS_SYSTEM, model=model())
    out: dict[str, str] = {}
    for item in (raw.get("items") if isinstance(raw, dict) else None) or []:
        if isinstance(item, dict) and item.get("status") in STATUSES:
            out[str(item.get("id"))] = item["status"]
    return out
