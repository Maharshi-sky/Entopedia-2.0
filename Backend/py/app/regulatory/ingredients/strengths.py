"""
Formats and strengths: what product forms an ingredient is allowed or registered in, and at what concentration.

Each country check returns rows of the same shape (`row()`), and `summary()` turns them into the figure the page
shows, saying which kind of number it is:

  legal_limit          the regulator sets the maximum (Brazil's monographs: "Concentração máxima permitida")
  highest_registered   the strongest product actually registered (India, US, Australia); not a legal ceiling
  not_published        the register used has no concentrations (EU / GB active-substance lists)

Format names are put into plain English from each register's wording ("LV", "Líquido vaporizável" and "LIQUID
VAPORISER" are all "Liquid vaporizer"); the original wording is kept with each row.
"""
import re
from typing import Optional

# (pattern on the lower-cased text, English format). The first match wins, so specific names come before general ones.
_FORMATS: list[tuple[str, str]] = [
    (r"cartelas e espirais|espirais e cartelas", "Mat / coil"),
    (r"liquid vapou?ri[sz]|\blv\b|l[ií]quido vaporiz|repelente l[ií]quido|vapou?ri[sz]ing liquid", "Liquid vaporizer"),
    (r"vapou?ri[sz]er gel|\bmv gel", "Vaporizer gel"),
    (r"l[ií]quidos e pastas|volatilizantes", "Vaporizer liquid / paste"),
    (r"longa dura[çc][ãa]o", "Long-lasting repellent (mat / disc)"),
    (r"liberador de vapor|emanator|passive (?:vapou?r|evaporat)", "Vapour-release device"),
    (r"pastilhas e tiras", "Mat / strip"),
    (r"\bmats?\b|pastilha|cartela|\bmat\b", "Mat"),
    (r"\bcoils?\b|espira", "Coil"),
    (r"agarbatti|incense|dhoop", "Incense stick"),
    (r"smoke|fumig", "Smoke generator"),
    (r"l[ií]quidos? premidos? ou n[ãa]o|l[ií]quidos e aeros", "Liquid / aerosol"),
    (r"aerosol|aeross|\bae\b|pressuri[sz]ed|premido", "Aerosol"),
    (r"repelentes? gel|repellent gel", "Repellent gel"),
    (r"porta-isca|bait station", "Bait station"),
    (r"seringa|syringe", "Bait (syringe)"),
    (r"isca|\bbait", "Bait"),
    (r"\bgel\b", "Gel"),
    (r"chalk", "Chalk"),
    (r"wettable powder|\bwp\b|p[óo] molh[áa]vel", "Wettable powder (WP)"),
    (r"dispers[ií]vel em [áa]gua|water[- ]dispersible gran|\bwg\b|\bwdg\b", "Water-dispersible granules (WG)"),
    (r"granul", "Granules"),
    (r"\bdust|\bp[óo]s?\b|p[óo] seco|powder", "Dust / powder"),
    (r"emulsifiable concentrate|\bec\b|concentrado emulsion", "Emulsifiable concentrate (EC)"),
    (r"suspension concentrate|\bsc\b|suspens[ãa]o concentrada", "Suspension concentrate (SC)"),
    (r"capsule suspension|\bcs\b|encapsulad|micro ?encaps", "Capsule suspension (CS)"),
    (r"concentrado sol[úu]vel|soluble concentrate|\bsl\b", "Soluble concentrate (SL)"),
    (r"emuls[ãa]o (?:de [óo]leo )?em [áa]gua|\bew\b|oil in water", "Emulsion in water (EW)"),
    (r"micro ?emuls", "Microemulsion"),
    (r"\bulv\b|\bubv\b|ultra ?baixo|ultra low", "ULV"),
    (r"\bnets?\b|rede|tela|netting", "Treated net"),
    (r"papel|paper", "Treated paper"),
    (r"candle|vela", "Candle"),
    (r"cream|creme|lotion|lo[çc][ãa]o", "Cream / lotion"),
    (r"roll-?on", "Roll-on"),
    (r"patch|sticker", "Patch"),
    (r"bastonete|\bstick", "Stick"),
    (r"impregnated|strip|\btira", "Impregnated material"),
    (r"pasta|paste|massa", "Paste"),
    (r"spray", "Spray"),
    (r"technical|t[ée]cnico|\btc\b|\btg\b|active constituent", "Technical grade"),
    (r"intermediate", "Formulation intermediate"),
    (r"concentrat|concentrad", "Concentrate"),
    (r"l[ií]quid|solution|solu[çc][ãa]o|ready[- ]to[- ]use|\brtu\b", "Liquid"),
]

TECHNICAL = ("Technical grade", "Formulation intermediate")


def format_name(text: str) -> Optional[str]:
    """The plain-English product form in `text`, or None when no known form is named."""
    t = (text or "").lower()
    for pattern, label in _FORMATS:
        if re.search(pattern, t):
            return label
    return None


def to_number(text: str) -> Optional[float]:
    """'01.60' -> 1.6, '0,88' -> 0.88."""
    try:
        return float(str(text).replace(",", "."))
    except ValueError:
        return None


def to_percent(value: Optional[float], unit: str) -> tuple[Optional[float], Optional[str]]:
    """A concentration as (percent, basis), when the unit allows it: g/L -> % w/v, g/kg and mg/g -> % w/w."""
    if value is None:
        return None, None
    u = re.sub(r"\s+", "", (unit or "").lower())
    if u in ("%", "%w/w", "%p/p"):
        return value, "w/w" if u != "%" else None
    if u in ("%w/v", "%p/v"):
        return value, "w/v"
    if u in ("g/l", "mg/ml"):
        return round(value / 10, 6), "w/v"
    if u in ("g/kg", "mg/g"):
        return round(value / 10, 6), "w/w"
    if u in ("mg/l",):
        return round(value / 10000, 8), "w/v"
    if u in ("mg/kg", "ppm"):
        return round(value / 10000, 8), "w/w"
    return None, None


def label(value: Optional[float], unit: str = "%", basis: Optional[str] = None) -> str:
    if value is None:
        return "—"
    number = f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{number}{unit if unit == '%' else ' ' + unit}" + (f" {basis}" if basis else "")


def row(fmt: Optional[str], value: Optional[float], unit: str = "%", basis: Optional[str] = None, *,
        audience: Optional[str] = None, household: Optional[bool] = None, original: Optional[str] = None,
        products: Optional[int] = None, combination: bool = False, url: Optional[str] = None) -> dict:
    """One format at one strength. `value` is in `unit` ("%" when it could be expressed as a percentage)."""
    return {"format": fmt or "Not stated", "value": value, "unit": unit, "basis": basis, "strength": label(value, unit, basis),
            "audience": audience, "household": household, "original": (original or "")[:300] or None,
            "products": products, "combination": combination, "url": url}


def summary(rows: list[dict], kind: str, note: Optional[str] = None) -> dict:
    """The highest percentage (household rows first) and the list of formats."""
    usable = [r for r in rows if r["format"] not in TECHNICAL]
    scope = [r for r in usable if r.get("household")] or usable
    percents = [r for r in scope if r["unit"] == "%" and r["value"] is not None]
    top = max(percents, key=lambda r: r["value"], default=None)
    formats = list(dict.fromkeys(r["format"] for r in sorted(usable, key=lambda r: (not r.get("household"), r["format"]))))
    return {"kind": kind if rows else "none_found",
            "max": {k: top[k] for k in ("value", "unit", "basis", "strength", "format", "audience", "combination")} if top else None,
            "household_scope": bool(top and top.get("household")),
            "formats": formats, "rows": len(rows), "note": note}


def not_published(note: str) -> dict:
    return {"kind": "not_published", "max": None, "household_scope": False, "formats": [], "rows": 0, "note": note}


def aggregate(items: list[dict]) -> list[dict]:
    """Products grouped by (format, household): how many, and the strongest. Each item is a row() for one product."""
    groups: dict[tuple, dict] = {}
    for it in items:
        key = (it["format"], bool(it.get("household")))
        g = groups.get(key)
        if g is None:
            groups[key] = {**it, "products": 1}
            continue
        g["products"] += 1
        if it["value"] is not None and it["unit"] == "%" and (g["value"] is None or g["unit"] != "%" or it["value"] > g["value"]):
            g.update({k: it[k] for k in ("value", "unit", "basis", "strength", "original", "url", "combination")})
    return sorted(groups.values(), key=lambda g: (not g.get("household"), -(g["products"] or 0)))
