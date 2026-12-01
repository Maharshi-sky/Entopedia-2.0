"""AI review of research papers (Groq): is it relevant, what theme, a short summary and what it means for us.

Papers go in batches to keep within the Groq free tier; each review is stored, so a paper is reviewed once.
"""
from dataclasses import dataclass

from app.services.groq_service import default_model, groq_service

THEMES = (
    "Resistance",
    "New actives",
    "Natural repellents",
    "Formulation & devices",
    "Safety & toxicology",
    "Disease & vectors",
    "Other",
)
# Papers below this relevance are kept in the table (so they are not reviewed again) but not listed.
MIN_RELEVANCE = 50
BATCH = 5
ABSTRACT_CHARS = 1100

SYSTEM = f"""You review scientific papers for the R&D and marketing team of an Indian household insecticide
company (mosquito liquid vaporizers, coils, aerosols, cockroach gels and baits, ant baits, personal repellents;
brands like Good Knight, HIT, Mortein, All Out, Odomos).

For each paper return:
- relevance: 0-100, how useful it is to that team (actives, formulations, resistance, efficacy, safety,
  household pests, vector-borne disease in India). Field crops, livestock, pure ecology or medicine with no
  link to household pest control score below 40.
- theme: one of {", ".join(THEMES)}.
- summary: the finding in one or two plain sentences, at most 40 words, with numbers when the paper has them.
- insight: what it means for the team, one sentence, at most 30 words. Concrete (which active, product type or
  market); no generic advice.
- pests and actives: names mentioned in the paper (common names; empty lists if none).
Use only what the title and abstract say."""

SCHEMA = {
    "type": "object",
    "properties": {
        "papers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "relevance": {"type": "integer"},
                    "theme": {"type": "string", "enum": list(THEMES)},
                    "summary": {"type": "string"},
                    "insight": {"type": "string"},
                    "pests": {"type": "array", "items": {"type": "string"}},
                    "actives": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "relevance", "theme", "summary", "insight", "pests", "actives"],
            },
        }
    },
    "required": ["papers"],
}


@dataclass
class Review:
    relevance: int
    theme: str
    summary: str
    insight: str
    pests: list[str]
    actives: list[str]


def _names(value, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value:
        s = str(v).strip()[:80]
        if s and s.lower() not in {x.lower() for x in out}:
            out.append(s)
    return out[:limit]


def parse_reviews(raw, ids: list[str]) -> dict[str, Review]:
    """Keep only well-formed reviews for papers we asked about."""
    items = raw.get("papers") if isinstance(raw, dict) else None
    out: dict[str, Review] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or str(item.get("id")) not in ids:
            continue
        try:
            relevance = max(0, min(100, int(item.get("relevance"))))
        except (TypeError, ValueError):
            continue
        theme = item.get("theme") if item.get("theme") in THEMES else "Other"
        out[str(item["id"])] = Review(
            relevance=relevance,
            theme=theme,
            summary=str(item.get("summary") or "").strip()[:600],
            insight=str(item.get("insight") or "").strip()[:400],
            pests=_names(item.get("pests")),
            actives=_names(item.get("actives")),
        )
    return out


def build_prompt(papers: list[dict]) -> str:
    parts = []
    for p in papers:
        abstract = (p.get("abstract") or "(no abstract)")[:ABSTRACT_CHARS]
        parts.append(f"id: {p['id']}\ntitle: {p['title']}\njournal: {p.get('journal') or '-'} ({p.get('year') or '-'})\nabstract: {abstract}")
    return "Review these papers:\n\n" + "\n\n---\n\n".join(parts)


def model() -> str:
    return default_model()


async def review_batch(papers: list[dict]) -> dict[str, Review]:
    """papers: dicts with id, title, abstract, journal, year. Raises GroqRateLimited / RuntimeError."""
    raw = await groq_service.chat_json(build_prompt(papers), system=SYSTEM, schema=SCHEMA, model=model())
    return parse_reviews(raw, [str(p["id"]) for p in papers])


def chunks(items: list, size: int = BATCH) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]

