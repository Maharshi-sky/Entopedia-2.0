"""
The competitor groups Registration Radar picks out, and the names they register under. A registration belongs to a
group when the registrant (company) or the product name matches one of its names: registrants differ by country
(SC Johnson is "S.C. JOHNSON & SON" at the EPA and APVMA, "CERAS JOHNSON" at ANVISA) and brands can be licensed
(Baygon gel in Brazil is registered by Dexter Latina), so both are checked.

To watch another competitor, add a line here.
"""
import re
from typing import Optional

GROUPS: dict[str, list[str]] = {
    "SC Johnson": [r"s\.?\s?c\.?\s+johnson", r"ceras johnson", r"johnson\s*&\s*son", r"johnson wax", r"\braid\b",
                   r"\bbaygon\b", r"\boff!", r"\ball out\b"],
    "Reckitt": [r"reckitt", r"\brb hygiene\b", r"\bmortein\b", r"\bsbp\b", r"\brepelex\b", r"\bdetefon\b"],
    "Godrej Consumer Products": [r"\bgodrej\b", r"good\s?knight", r"\bgcpl\b", r"\bprotekt\b"],
    "Henkel": [r"\bhenkel\b", r"dial corporation", r"\bcombat\b"],
    "Fumakilla": [r"fumakilla", r"\bvape\b"],
    "Spectrum Brands": [r"spectrum brands", r"united industries", r"\bhot shot\b", r"\bcutter\b", r"spectracide"],
    "Dabur": [r"\bdabur\b", r"\bodomos\b"],
    "Jyothy Labs": [r"\bjyothy\b", r"\bmaxo\b"],
}
_PATTERNS = {g: re.compile("|".join(names), re.I) for g, names in GROUPS.items()}


def group_of(company: str, product: str = "") -> Optional[str]:
    """The competitor group a registration belongs to: by registrant first, then by product (brand) name. A US
    product's alternate names are not used: distributors' brand names there would attribute it to the wrong group."""
    for text in (company or "", product or ""):
        for group, pattern in _PATTERNS.items():
            if pattern.search(text):
                return group
    return None
