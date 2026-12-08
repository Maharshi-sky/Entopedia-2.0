"""
The company behind a brand (Product Library "Parent company").

  1. a brand owner set in brand_owners (the brand -> its competitor);
  2. a brand known here (household brands in India and the big global ones), or a competitor group Registration Radar
     knows by its brand names;
  3. the "Marketed by" company printed on the pack (a known group by name, else the company as printed, tidied);
  4. otherwise the brand is its own company: parent company = brand.

The manufacturer is not used: packs are often made under contract (Mortein by Hindustan Foods).
"""
import re
from typing import Optional

from app.db.connection import db
from app.regulatory.radar.competitors import group_of

# Brands whose company the radar groups don't name, or name only by company.
BRANDS: dict[str, list[str]] = {
    "Godrej Consumer Products": [r"\bhit\b", r"\bjet\b", r"\bgood\s?knight\b", r"\bfast card\b"],
    "Reckitt": [r"\bmortein\b", r"\bdettol\b", r"\blizol\b"],
    "SC Johnson": [r"\ball\s?out\b", r"\bbaygon\b", r"\braid\b", r"\bglade\b", r"\boff!?$"],
    "Dabur": [r"\bodomos\b"],
    "Jyothy Labs": [r"\bmaxo\b"],
    "Spectrum Brands": [r"\bhot shot\b", r"\bcutter\b", r"\bspectracide\b"],
    "Henkel": [r"\bcombat\b"],
    "Fumakilla": [r"\bvape\b", r"\bfumakilla\b"],
    "Bayer": [r"\bbayer\b"],
    "Syngenta": [r"\bsyngenta\b"],
    "Patanjali Ayurved": [r"\bpatanjali\b"],
}
_BRANDS = {company: re.compile("|".join(names), re.I) for company, names in BRANDS.items()}
_LEGAL = re.compile(r"\(india\)|\b(?:pvt|private|ltd|limited|llp|inc|incorporated|co|company|corp|corporation)\b\.?|[.,]+$",
                    re.I)


def tidy_company(name: Optional[str]) -> Optional[str]:
    """"PHOOL LUXURY INCENSE PVT. LTD." -> "Phool Luxury Incense"."""
    text = " ".join(str(name or "").split())
    if not text:
        return None
    text = " ".join(_LEGAL.sub(" ", text).split()).strip(" ,.-&")
    if text.isupper() and len(text) > 4:
        text = text.title()
    return text or None


def known_parent(brand: Optional[str], marketed_by: Optional[str] = None) -> Optional[str]:
    """The company behind the brand when it is known here or printed on the pack (no database)."""
    for company, pattern in _BRANDS.items():
        if brand and pattern.search(brand):
            return company
    return group_of(marketed_by or "", brand or "") or tidy_company(marketed_by)


async def parent_company(brand: Optional[str], marketed_by: Optional[str] = None) -> Optional[str]:
    if brand:
        owner = await db.query_one(
            """SELECT c.name FROM brand_owners bo JOIN competitors c ON c.id = bo.competitor_id
                WHERE lower(bo.brand) = lower($1) LIMIT 1""",
            [brand.strip()],
        )
        if owner and owner.get("name"):
            return owner["name"]
    return known_parent(brand, marketed_by) or (" ".join(brand.split()) if brand else None)
