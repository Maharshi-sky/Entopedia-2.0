"""The official registers, one per country. Each source has `country` (code, name, authority, register, url),
`load()` (downloads its files, returns the Documents read) and `check(name, aliases, cas)` -> Finding."""
from app.regulatory.ingredients.sources.australia import AustraliaSource
from app.regulatory.ingredients.sources.brazil import BrazilSource
from app.regulatory.ingredients.sources.hse_bpr import BprSource, HseWorkbook
from app.regulatory.ingredients.sources.india import IndiaSource
from app.regulatory.ingredients.sources.usa import UsaSource

ORDER = ["IN", "EU", "GB", "US", "BR", "AU"]


def build(codes: list[str] | None = None) -> dict:
    """Fresh source objects (each run downloads current files) for the given country codes, in ORDER."""
    workbook = HseWorkbook()
    makers = {
        "IN": IndiaSource,
        "EU": lambda: BprSource("EU", workbook),
        "GB": lambda: BprSource("GB", workbook),
        "US": UsaSource,
        "BR": BrazilSource,
        "AU": AustraliaSource,
    }
    return {code: makers[code]() for code in ORDER if not codes or code in codes}


def countries() -> list[dict]:
    """Country, authority and register for every source (no downloads)."""
    return [source.country for source in build().values()]
