"""
The ingredients being watched: every active ingredient named in the competitor product library (kept in step on
every check), plus any added by hand. Each has the names registers may use for it (aliases).

For an ingredient that isn't one of the known ones (names.KNOWN), the AI (Groq) suggests the other names registers
use (e.g. the Portuguese name ANVISA uses). Those are kept apart as `ai_aliases`, shown as AI suggestions, and can
be replaced by hand.
"""
from collections import Counter
from typing import Optional

from app.db.connection import db
from app.regulatory.ingredients import names
from app.services import llm
from app.services.groq_service import api_key
from app.utils.logger import logger


class DuplicateIngredient(ValueError):
    pass


async def library_counts() -> tuple[Counter, dict[str, list[str]]]:
    """How many library products name each ingredient, and a few of their brands."""
    counts: Counter = Counter()
    brands: dict[str, list[str]] = {}
    for p in await db.query_many("SELECT active_ingredient, brand FROM competitor_products"):
        for name in names.split_ingredients(p.get("active_ingredient")):
            counts[name] += 1
            if p.get("brand") and p["brand"] not in brands.setdefault(name, []) and len(brands[name]) < 6:
                brands[name].append(p["brand"])
    return counts, brands


async def sync_from_library() -> dict:
    """Adds ingredients new to the library and refreshes product counts. Ingredients no longer in any product stay
    (their counts go to 0), so their history isn't lost."""
    counts, brands = await library_counts()
    added = 0
    for name, count in counts.items():
        known = names.KNOWN.get(name, {})
        row = await db.query_one(
            """INSERT INTO reg_ingredients (key, name, cas, kind, origin, product_count, brands)
               VALUES ($1, $2, $3, $4, 'product_library', $5, $6)
               ON CONFLICT (key) DO UPDATE SET product_count = EXCLUDED.product_count, brands = EXCLUDED.brands,
                                               updated_at = NOW()
               RETURNING (xmax = 0) AS inserted""",
            [names.norm(name), name, list(known.get("cas", [])), known.get("kind"), count, brands.get(name, [])],
        )
        added += bool(row and row["inserted"])
    await db.execute(
        """UPDATE reg_ingredients SET product_count = 0, brands = '{}', updated_at = NOW()
            WHERE origin = 'product_library' AND NOT (key = ANY($1::text[])) AND product_count <> 0""",
        [[names.norm(n) for n in counts]],
    )
    return {"ingredients": len(counts), "added": added}


async def add(name: str, aliases: Optional[list[str]] = None, user_id: Optional[str] = None) -> dict:
    """An ingredient added by hand (e.g. one in R&D that no product uses yet)."""
    clean = names.canonical(name)
    known = names.KNOWN.get(clean, {})
    row = await db.query_one(
        """INSERT INTO reg_ingredients (key, name, aliases, cas, kind, origin, added_by)
           VALUES ($1, $2, $3, $4, $5, 'manual', $6)
           ON CONFLICT (key) DO NOTHING RETURNING *""",
        [names.norm(clean), clean, [a.strip() for a in aliases or [] if a.strip()], list(known.get("cas", [])),
         known.get("kind"), user_id],
    )
    if not row:
        raise DuplicateIngredient(f"{clean} is already on the list")
    return row


async def suggest_aliases(ingredient: dict) -> list[str]:
    """Other names registers use for an ingredient that isn't a known one, from the AI (asked once, stored)."""
    if ingredient["name"] in names.KNOWN or ingredient.get("ai_aliases") is not None or not api_key():
        return ingredient.get("ai_aliases") or []
    prompt = (
        f'Active ingredient used in household insecticide or insect-repellent products: "{ingredient["name"]}".\n'
        "List other names under which official pesticide / biocide registers record this same substance: the ISO "
        "common name, the US EPA ingredient name, the Portuguese name used by Brazil's ANVISA, and common synonyms. "
        "Do not list related but different substances (isomers such as alpha-/beta-/zeta- forms, salts, or other oils). "
        'Answer JSON: {"aliases": ["..."], "cas": "CAS number or null"}'
    )
    try:
        result = await llm.complete(prompt, json_mode=True, max_tokens=600, temperature=0)
        answer = llm.parse_json(result.text)
        suggested = [str(a).strip() for a in (answer.get("aliases") or [] if isinstance(answer, dict) else [])
                     if str(a).strip()][:10]
    except Exception as error:  # noqa: BLE001 -- the check still runs with the ingredient's own name
        logger.warning(f"Ingredients: alias suggestion failed for {ingredient['name']}: {error}")
        return []
    await db.execute("UPDATE reg_ingredients SET ai_aliases = $2, updated_at = NOW() WHERE id = $1",
                     [ingredient["id"], suggested])
    ingredient["ai_aliases"] = suggested
    return suggested


async def aliases_for(ingredient: dict) -> list[str]:
    """Every normalised name to look for in the registers."""
    extra = list(ingredient.get("aliases") or []) + await suggest_aliases(ingredient)
    return names.aliases_of(ingredient["name"], extra)
