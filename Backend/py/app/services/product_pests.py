"""Which pests a product is for, read from its name, for products listed without target pests.

Used when a product is scraped or added, so Pest Vision can suggest products for the pest it found.
A name that names no pest (e.g. an itch-relief spray for insect bites) gets no target pests.
"""
import re

# Pest names as stored in competitor_products.target_pests, with the words that name them in a product title.
PEST_WORDS: dict[str, str] = {
    # Good Knight, All Out and Odomos are mosquito brands (e.g. "Good Knight Advanced Fast Card")
    "Mosquito": r"mosquito(es)?|machhar|dengue|malaria|good\s*knight|all\s*out|odomos",
    "Cockroach": r"cockroach(es)?|roach(es)?|kala\s*hit",
    "Fruit fly": r"fruit\s*fl(y|ies)",
    "Fly": r"(house\s*)?fl(y|ies)|makhi",
    "Ant": r"ants?",
    "Bed bug": r"bed\s*-?\s*bugs?",
    "Termite": r"termites?|deemak|dimak",
    "Rodent": r"rats?|mice|mouse|rodents?",
    "Lizard": r"lizards?",
    "Flea": r"fleas?",
    "Tick": r"ticks",
    "Moth": r"moths?",
    "Silverfish": r"silverfish",
    "Spider": r"spiders?",
    "Gnat": r"gnats?",
}
_PATTERNS = {pest: re.compile(rf"\b({words})\b", re.IGNORECASE) for pest, words in PEST_WORDS.items()}


def infer_target_pests(name: str) -> list[str]:
    """Pests named in a product title, in PEST_WORDS order. "Fruit fly" alone does not also count as "Fly"."""
    text = name or ""
    found = [pest for pest, pattern in _PATTERNS.items() if pattern.search(text)]
    if "Fruit fly" in found and "Fly" in found and not _PATTERNS["Fly"].search(_PATTERNS["Fruit fly"].sub(" ", text)):
        found.remove("Fly")
    return found


def with_inferred(target_pests, name: str) -> list[str]:
    """The given target pests, or the ones the name implies when none were given."""
    given = [str(p) for p in (target_pests or []) if str(p).strip()]
    return given or infer_target_pests(name)
