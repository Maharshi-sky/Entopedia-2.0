"""
The official registers Registration Radar reads, one reader per country. Each returns a Snapshot: every insect-control
product currently registered (the pipeline compares snapshots between checks to find products that appear or
disappear), plus the dated events the register itself publishes within the last WINDOW_YEARS.

  United States  EPA PPIS weekly files: product (approval and cancellation dates), company, formula (% of each
                 active), chemical names, product types, forms, use sites, alternate brand names.
  Australia      APVMA PubCRIS open data (data.gov.au): products with registrant and registration date, and their
                 active constituents with amounts. regdate is 1 July for products renewed that year; a registration
                 date with a time of day is the product's actual registration.
  Brazil         ANVISA open data: every household-product (saneante) registration with company, registration
                 number, process number (which carries the filing year) and expiry. Registrations last 10 years,
                 so the grant date is estimated as expiry minus 10 years.

  India, EU and UK publish no product-level registration data that can be read automatically (see COUNTRIES).
"""
import asyncio
import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

import httpx

from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.sources.base import Document, fetch
from app.regulatory.ingredients.sources.usa import PRODUCT_PAGE, _HOUSEHOLD_SITES
from app.regulatory.radar.competitors import group_of
from app.news.http_client import USER_AGENT

WINDOW_YEARS = 3

COUNTRIES = [
    {"code": "IN", "name": "India", "regulator": "CIB&RC", "live": False,
     "reads": None,
     "note": "CIB&RC no longer publishes its Registration Committee minutes, and its CROP portal "
             "(cropuser.cgg.gov.in) needs a login, so who registered what is not public data. Ingredients Watch "
             "covers India's approved formulations.",
     "url": "https://ppqs.gov.in/divisions/cib-rc/registered-products"},
    {"code": "EU", "name": "European Union", "regulator": "ECHA (BPR)", "live": False,
     "reads": None,
     "note": "Biocidal product authorisations are in ECHA's R4BP register, which does not allow automated access.",
     "url": "https://echa.europa.eu/information-on-chemicals/biocidal-products"},
    {"code": "GB", "name": "United Kingdom", "regulator": "HSE", "live": False,
     "reads": None,
     "note": "HSE publishes GB biocidal product authorisations only through its search pages, not as data.",
     "url": "https://www.hse.gov.uk/biocides/"},
    {"code": "US", "name": "United States", "regulator": "EPA", "live": True,
     "reads": "PPIS weekly files: approval and cancellation dates, registrant, actives with %, form, use sites",
     "note": "Insecticides and repellents with household, residential or skin/clothing use, and every product of a "
             "watched competitor. A new registration is often filed under an internal code name; the brand name "
             "appears later as an alternate name.",
     "url": "https://www.epa.gov/ingredients-used-pesticide-products/ppis-download-product-information-data"},
    {"code": "BR", "name": "Brazil", "regulator": "ANVISA", "live": True,
     "reads": "Open data: household product (saneante) registrations with company, process and expiry",
     "note": "Insect-control products (insecticides, repellents, baits, coils and vaporizers). ANVISA gives no "
             "grant date: it is estimated as the registration's expiry minus 10 years, and the process number "
             "gives the filing year. The list does not name the actives.",
     "url": "https://dados.anvisa.gov.br/dados/"},
    {"code": "AU", "name": "Australia", "regulator": "APVMA", "live": True,
     "reads": "PubCRIS open data: registered products with registrant, registration date and actives",
     "note": "Household insecticides and repellents. Products renewed each 1 July carry that date; only a "
             "registration time stamp marks a genuinely new product.",
     "url": "https://portal.apvma.gov.au/pubcris"},
]
ORDER = [c["code"] for c in COUNTRIES]
LIVE = [c["code"] for c in COUNTRIES if c["live"]]


def window_start(today: Optional[date] = None) -> str:
    today = today or date.today()
    return date(today.year - WINDOW_YEARS, today.month, 1).isoformat()


@dataclass
class Snapshot:
    country: str
    documents: list[Document]
    current: dict[str, dict] = field(default_factory=dict)   # id -> record, every product registered now
    events: dict[str, dict] = field(default_factory=dict)    # id -> record with a dated event no longer in `current`


def record(country: str, reg_no: str, product: str, company: str, *, category: Optional[str] = None,
           format_: Optional[str] = None, household: Optional[bool] = None, actives: Optional[list[dict]] = None,
           other_names: Optional[list[str]] = None, url: Optional[str] = None, expires: Optional[str] = None,
           filed_year: Optional[int] = None, event: Optional[str] = None, event_date: Optional[str] = None,
           date_basis: Optional[str] = None, reason: Optional[str] = None, status: str = "active") -> dict:
    product = re.sub(r"\s+", " ", product or "").strip()
    company = re.sub(r"\s+", " ", company or "").strip()
    other_names = [n for n in dict.fromkeys(other_names or []) if n and n.upper() != product.upper()][:8]
    return {"_id": f"{country}:{reg_no}", "country": country, "reg_no": reg_no, "product": product, "company": company,
            "group": group_of(company, product), "category": category, "format": format_,
            "household": household, "actives": actives or [], "other_names": other_names, "url": url,
            "expires": expires, "filed_year": filed_year, "event": event, "event_date": event_date,
            "date_basis": date_basis, "reason": reason, "status": status}


def _active(name: str, value: Optional[float], unit: str = "%", basis: Optional[str] = None) -> dict:
    return {"name": name, "value": value, "unit": unit, "strength": strengths.label(value, unit, basis) if value is not None else None}


async def _fetch_all(urls: dict[str, str], parallel: int = 3) -> dict[str, tuple[bytes, Optional[str], str]]:
    gate = asyncio.Semaphore(parallel)

    async def one(key: str, url: str):
        async with gate:
            return key, await fetch(url)

    return dict(await asyncio.gather(*(one(k, u) for k, u in urls.items())))


# ── United States: EPA PPIS ───────────────────────────────────────────────────

PPIS = "https://www3.epa.gov/pesticides/PPISdata/{}.zip"
PPIS_PAGE = COUNTRIES[3]["url"]
# PPIS product types that are insect control, and the category shown (first match wins).
_US_TYPES = [({"04", "57"}, "Repellent"), ({"43"}, "Insecticide"), ({"56"}, "Termiticide"),
             ({"05", "44"}, "Acaricide"), ({"32"}, "Insect growth regulator"), ({"33"}, "Insecticide synergist")]
_US_INSECT = set().union(*(codes for codes, _ in _US_TYPES))


def _unzip(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read(z.namelist()[0]).decode("latin-1")


def _reg(raw: str) -> str:
    return f"{int(raw[:6])}-{int(raw[6:11])}"


def _iso(yyyymmdd: str) -> Optional[str]:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}" if yyyymmdd.isdigit() and yyyymmdd != "00000000" else None


def _title(text: str) -> str:
    return text.strip().capitalize() if text else text


def _chem_name(name: Optional[str]) -> Optional[str]:
    return name.title() if name and name.isupper() else name


async def usa(today: Optional[date] = None) -> Snapshot:
    needed = ("product", "company", "formula", "chemname", "prodtype", "formname", "prodsite", "sitename")
    optional = ("alt_prod_nm", "ctreason")
    files = await _fetch_all({f: PPIS.format(f) for f in needed})
    extra = {}
    for f in optional:   # brand names and cancellation reasons are a bonus: the check works without them
        try:
            extra[f] = (await fetch(PPIS.format(f)))[0]
        except Exception:  # noqa: BLE001
            extra[f] = None
    as_of = files["product"][1]
    return await asyncio.to_thread(_read_usa, {k: v[0] for k, v in files.items()}, extra, as_of, window_start(today))


def _read_usa(files: dict[str, bytes], extra: dict[str, Optional[bytes]], as_of: Optional[str], since: str) -> Snapshot:
    """Fixed-width layouts from EPA's PPIS data dictionary."""
    companies = {l[:6]: l[6:66].strip() for l in _unzip(files["company"]).splitlines() if l[:6].isdigit()}
    types: dict[str, set] = {}
    for l in _unzip(files["prodtype"]).splitlines():
        if len(l) >= 13 and l[:11].isdigit():
            types.setdefault(_reg(l[:11]), set()).add(l[11:13])
    chem: dict[str, str] = {}
    for l in _unzip(files["chemname"]).splitlines():
        code, name = l[:6], l[26:296].strip()
        if code.isdigit() and name and (code not in chem or l[296:297] == "Y"):
            chem[code] = name
    formula: dict[str, list[tuple[str, float]]] = {}
    for l in _unzip(files["formula"]).splitlines():
        if len(l) >= 24 and l[:24].isdigit():
            formula.setdefault(_reg(l[:11]), []).append((l[11:17], int(l[17:24]) / 10000))
    forms = {l[:2]: l[2:].strip() for l in _unzip(files["formname"]).splitlines() if len(l) > 2}
    household_sites = {l[:9] for l in _unzip(files["sitename"]).splitlines() if len(l) > 9 and _HOUSEHOLD_SITES.search(l[9:])}
    household = {_reg(l[:11]) for l in _unzip(files["prodsite"]).splitlines() if len(l) >= 20 and l[11:20] in household_sites}
    alt: dict[str, list[str]] = {}
    if extra.get("alt_prod_nm"):
        for l in _unzip(extra["alt_prod_nm"]).splitlines():
            if len(l) >= 12 and l[:11].isdigit():
                alt.setdefault(_reg(l[:11]), []).append(l[11:81].strip())
    reasons = {l[:2]: l[2:].strip() for l in _unzip(extra["ctreason"]).splitlines() if len(l) > 2} if extra.get("ctreason") else {}

    snapshot = Snapshot("US", [Document("EPA PPIS: pesticide products, registrants and formulas (weekly)", PPIS_PAGE, as_of)])
    lines = [l for l in _unzip(files["product"]).splitlines() if len(l) >= 33 and l[:11].isdigit()]
    if len(lines) < 1000 or len(companies) < 100:
        raise RuntimeError("The EPA PPIS files look incomplete (the layout may have changed)")
    for l in lines:
        reg = _reg(l[:11])
        codes = types.get(reg, set())
        if not codes & _US_INSECT:
            continue
        name, company = l[32:102].strip(), companies.get(l[:6], "")
        is_household = reg in household
        others = alt.get(reg, [])
        if not is_household and not group_of(company, name):
            continue
        approved, cancelled = _iso(l[14:22]), _iso(l[22:30])
        category = next(label for c, label in _US_TYPES if codes & c)
        actives = [_active(_chem_name(chem.get(pc)) or f"PC code {pc}", pct) for pc, pct in formula.get(reg, [])]
        common = dict(category=category, format_=_title(forms.get(l[11:13], "")) or None, household=is_household,
                      actives=actives, other_names=others, url=PRODUCT_PAGE.format(reg=reg))
        if cancelled:
            if cancelled >= since:
                reason = reasons.get(l[30:32].strip())
                event = "transferred" if reason and "TRANSFER" in reason.upper() else "cancelled"
                snapshot.events[f"US:{reg}"] = record("US", reg, name, company, **common, event=event, event_date=cancelled,
                                                      date_basis="EPA cancellation date", reason=_title(reason) if reason else None,
                                                      status="cancelled")
            continue
        dated = approved and approved >= since
        snapshot.current[f"US:{reg}"] = record("US", reg, name, company, **common,
                                               event="new" if dated else None, event_date=approved if dated else None,
                                               date_basis="EPA approval date" if dated else None)
    return snapshot


# ── Australia: APVMA PubCRIS ──────────────────────────────────────────────────

CKAN = "https://data.gov.au/data/api/3/action/package_search?q=pubcris"
PUBCRIS = COUNTRIES[5]["url"]


def _au_date(text: str) -> tuple[Optional[str], bool]:
    """'8/10/2026 11:26:49 AM' -> ('2026-10-08', True); the bool says whether a time of day is given (a real
    registration) rather than midnight (the 1 July renewal date)."""
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})\s*(.*)", text or "")
    if not m:
        return None, False
    d, mo, y, rest = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4).strip().upper()
    return f"{y:04d}-{mo:02d}-{d:02d}", bool(rest) and not rest.startswith("12:00:00 AM")


def _au_format(fdesc: str, product: str) -> Optional[str]:
    """APVMA's form, made specific where it lumps forms together ("SOLID (INC. MOSQUITO COILS AND CANDLES, ...)")."""
    if fdesc.upper().startswith("SOLID (INC. MOSQUITO"):
        for pattern, label in ((r"\bcoils?\b", "Coil"), (r"candle", "Candle"), (r"band|bracelet|clip", "Band / clip")):
            if re.search(pattern, product, re.I):
                return label
        return "Solid"
    return strengths.format_name(fdesc) or (_title(fdesc) if len(re.sub(r"[^a-z]", "", fdesc.lower())) >= 3 else None)


def _csv(data: bytes) -> list[dict]:
    return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(data.decode("utf-8-sig", "replace")))]


async def australia(today: Optional[date] = None) -> Snapshot:
    async with httpx.AsyncClient(timeout=60, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        result = (await client.get(CKAN)).json()["result"]["results"]
    dataset = next((d for d in result if "PUBCRIS" in (d.get("title") or "").upper()), None)
    if not dataset:
        raise RuntimeError("The APVMA PubCRIS dataset was not found on data.gov.au")
    urls = {r.get("name"): r.get("url") for r in dataset.get("resources") or []}
    names = ("product.csv", "prodcon.csv", "constit.csv")
    if any(not urls.get(n) for n in names):
        raise RuntimeError("The PubCRIS dataset is missing product, prodcon or constit files")
    files = await _fetch_all({n: urls[n] for n in names})
    as_of = (dataset.get("metadata_modified") or "")[:10] or files["product.csv"][1]
    page = f"https://data.gov.au/data/dataset/{dataset.get('name') or dataset.get('id')}"
    return await asyncio.to_thread(_read_australia, {k: v[0] for k, v in files.items()}, as_of, page, window_start(today))


def _read_australia(files: dict[str, bytes], as_of: Optional[str], page: str, since: str) -> Snapshot:
    constituents = {r["ccode"]: r.get("cname", "") for r in _csv(files["constit.csv"])}
    actives: dict[str, list[dict]] = {}
    for r in _csv(files["prodcon.csv"]):
        if r.get("ctype") != "A":
            continue
        raw = strengths.to_number(r.get("camount", ""))
        unit = (r.get("cucode") or "").strip()
        pct, basis = strengths.to_percent(raw, unit)
        name = constituents.get(r["ccode"], r["ccode"]).title()
        actives.setdefault(r["pcode"], []).append(_active(name, pct, "%", basis) if pct is not None else _active(name, raw, unit.lower() or "%"))
    snapshot = Snapshot("AU", [Document("APVMA PubCRIS dataset (data.gov.au)", page, as_of)])
    for p in _csv(files["product.csv"]):
        if p.get("regcode") != "R":
            continue
        level = p.get("hlevel1", "").upper()
        household = "HOUSEHOLD" in level
        if not household and not ("INSECT" in level and group_of(p.get("sname", ""), p.get("fpname", ""))):
            continue
        registered, exact = _au_date(p.get("regdate", ""))
        dated = exact and registered and registered >= since
        expires, _ = _au_date(p.get("expdate", ""))
        fdesc = p.get("fdesc") or ""
        snapshot.current[f"AU:{p['pcode']}"] = record(
            "AU", p["pcode"], p.get("fpname", ""), p.get("sname", ""), category=_title(p.get("hlevel1", "")) or None,
            format_=_au_format(fdesc, p.get("fpname", "")),
            household=household, actives=actives.get(p["pcode"], []), url=PUBCRIS, expires=expires,
            event="new" if dated else None, event_date=registered if dated else None,
            date_basis="APVMA registration date" if dated else None)
    if len(snapshot.current) < 50:
        raise RuntimeError("The PubCRIS product file looks incomplete")
    return snapshot


# ── Brazil: ANVISA open data ──────────────────────────────────────────────────

ANVISA_PRODUCTS = "https://dados.anvisa.gov.br/dados/TA_DA_PRODUTO_SANEANTE.CSV"
ANVISA_PAGE = COUNTRIES[4]["url"]
ANVISA_LOOKUP = "https://consultas.anvisa.gov.br/#/saneantes/"
VALID_YEARS = 10
_BR_INSECT = re.compile(
    r"inset|repel|mosquit|muri[çc]oca|pernilongo|barat|formig|mosca|cupim|pulga|carrapat|escorpi|aranha|tra[çc]a|"
    r"larvic|aedes|dengue|espiral|\bisca\b|mata[- ]?(insetos|baratas|moscas)|multi[- ]?insetos", re.I)
_BR_FORMATS = [(r"aeross?ol|spray", "Aerosol / spray"), (r"el[ée]tric|refil|l[íi]quido el", "Liquid vaporizer"),
               (r"pastilha", "Mat"), (r"espiral", "Coil"), (r"\bgel\b", "Gel"), (r"\bisca|porta[- ]?isca", "Bait"),
               (r"lo[çc][ãa]o|creme|\bloção", "Lotion / cream"), (r"\bp[óo]\b", "Powder"), (r"armadilha", "Trap"),
               (r"fumigante|fumac|nebuliz", "Fumigant / fogger")]


def _br_format(name: str) -> Optional[str]:
    for pattern, label in _BR_FORMATS:
        if re.search(pattern, name, re.I):
            return label
    return strengths.format_name(name)


def _br_filed_year(process: str) -> Optional[int]:
    """25351.090224/2022-60 (17 digits) -> 2022; 25000.006499/98-31 (15 digits) -> 1998."""
    digits = re.sub(r"\D", "", process or "")
    if len(digits) == 17:
        return int(digits[11:15])
    if len(digits) == 15:
        y = int(digits[11:13])
        return 1900 + y if y > 50 else 2000 + y
    return None


def _br_expiry(text: str) -> Optional[date]:
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", text or "")   # MM/DD/YYYY
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


async def brazil(today: Optional[date] = None) -> Snapshot:
    data, modified, via = await fetch(ANVISA_PRODUCTS)
    return await asyncio.to_thread(_read_brazil, data, modified, via, window_start(today))


def _read_brazil(data: bytes, modified: Optional[str], via: str, since: str) -> Snapshot:
    rows = list(csv.DictReader(io.StringIO(data.decode("latin-1")), delimiter=";"))
    if len(rows) < 1000 or "NO_PRODUTO" not in rows[0]:
        raise RuntimeError("The ANVISA household products file looks incomplete (the layout may have changed)")
    snapshot = Snapshot("BR", [Document("ANVISA open data: registered household products (saneantes)", ANVISA_PAGE, modified, via)])
    for r in rows:
        name, company = r.get("NO_PRODUTO", ""), r.get("NO_RAZAO_SOCIAL_EMPRESA", "")
        if r.get("ST_REGISTRO_PRODUTO") != "S" or not _BR_INSECT.search(name):
            continue
        reg = (r.get("NU_REGISTRO_PRODUTO") or "").strip() or (r.get("NU_PROCESSO") or "").strip()
        expiry = _br_expiry(r.get("DT_VENCIMENTO_REGISTRO", ""))
        filed = _br_filed_year(r.get("NU_PROCESSO", ""))
        granted = date(expiry.year - VALID_YEARS, expiry.month, 1).isoformat() if expiry else None
        dated = bool(granted and granted >= since)
        event = None
        if dated:
            event = "new" if filed and filed >= int(granted[:4]) - 2 else "renewal"
        snapshot.current[f"BR:{reg}"] = record(
            "BR", reg, name.title() if name.isupper() else name, company, category="Insect control",
            format_=_br_format(name), household=True, url=ANVISA_LOOKUP, expires=expiry.isoformat() if expiry else None,
            filed_year=filed, event=event, event_date=granted if dated else None,
            date_basis=f"estimated: expiry minus {VALID_YEARS} years" if dated else None)
    return snapshot


READERS = {"US": usa, "BR": brazil, "AU": australia}
