"""
United States: the Environmental Protection Agency (EPA).

  - Pesticide Product Label System (PPLS) API: every product containing an ingredient, with its registration
    status (Registered / Cancelled). The search matches part of a name, so results are filtered to the exact
    ingredient (a search for "permethrin" also returns cypermethrin products).
  - 40 CFR 152.25(f), read from the eCFR: "minimum risk" ingredients that may be sold without EPA registration
    (e.g. citronella oil, lemongrass oil), under FIFRA section 25(b).
  - Pesticide Product Information System (PPIS) weekly files: each product's % of each active ingredient
    (formula.txt), its form and status (product.txt) and the sites it is registered for (prodsite.txt), for the
    formats and strengths. Fixed-width layouts per EPA's PPIS data dictionary.
"""
import asyncio
import html
import io
import re
import zipfile
from collections import Counter
from datetime import date, timedelta
from typing import Optional
from urllib.parse import quote

import httpx

from app.utils.logger import logger
from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.names import find, norm
from app.regulatory.ingredients.sources.base import Document, Evidence, Finding, fetch
from app.news.http_client import USER_AGENT

PPLS = "https://ordspub.epa.gov/ords/pesticides/cswu/ProductSearch/searchWithIngName/v1/{name}"
PPLS_PAGE = "https://www.epa.gov/pesticide-labels/pesticide-product-label-system-ppls-application-program-interface-api"
PRODUCT_PAGE = "https://ordspub.epa.gov/ords/pesticides/f?p=PPLS:102:::NO::P102_REG_NUM:{reg}"
PPIS = "https://www3.epa.gov/pesticides/PPISdata/{file}"
PPIS_PAGE = "https://www.epa.gov/ingredients-used-pesticide-products/ppis-download-product-information-data"

# Sites that make a product a household / personal-use product.
_HOUSEHOLD_SITES = re.compile(r"HOUSEHOLD|DOMESTIC DWELLING|HUMAN SKIN|HUMAN CLOTHING|RESIDENTIAL|\bHOMES?\b", re.I)
ECFR_TITLES = "https://www.ecfr.gov/api/versioner/v1/titles.json"
ECFR_SECTION = "https://www.ecfr.gov/api/versioner/v1/full/{day}/title-40.xml?part=152&section=152.25"
ECFR_PAGE = "https://www.ecfr.gov/current/title-40/chapter-I/subchapter-E/part-152/subpart-B/section-152.25"

COUNTRY = {"code": "US", "name": "United States", "authority": "US EPA",
           "register": "EPA product registrations (PPLS) and 40 CFR 152.25(f) minimum-risk list", "url": PPLS_PAGE}

PAUSE_S = 0.5


class UsaSource:
    country = COUNTRY

    def __init__(self) -> None:
        self.minimum_risk_text = ""
        self.ecfr_day = None
        self.ppis: Optional[dict] = None       # None when the PPIS files could not be read
        self.ppis_error: Optional[str] = None

    async def _load_ppis(self) -> Optional[Document]:
        try:
            files = await asyncio.gather(*(fetch(PPIS.format(file=f)) for f in
                                           ("product.zip", "formula.zip", "formname.zip", "sitename.zip", "prodsite.zip")))
            self.ppis = await asyncio.to_thread(_read_ppis, *(f[0] for f in files))
            return Document("EPA PPIS: product formulations, forms and sites (weekly)", PPIS_PAGE, files[1][1], files[1][2])
        except Exception as error:  # noqa: BLE001 -- statuses still work without strengths
            self.ppis_error = (str(error) or error.__class__.__name__)[:200]
            logger.warning(f"Ingredients: EPA PPIS files could not be read: {self.ppis_error}")
            return None

    async def load(self) -> list[Document]:
        ppis_task = asyncio.create_task(self._load_ppis())
        async with httpx.AsyncClient(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            titles = (await client.get(ECFR_TITLES)).json()
            title40 = next((t for t in titles.get("titles", []) if t.get("number") == 40), {})
            day = title40.get("up_to_date_as_of") or (date.today() - timedelta(days=3)).isoformat()
            response = await client.get(ECFR_SECTION.format(day=day))
            response.raise_for_status()
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())
        start = text.find("(f)")
        self.minimum_risk_text = text[start:] if start >= 0 else text
        self.ecfr_day = day
        ppis = await ppis_task
        return [Document("EPA Pesticide Product Label System (PPLS) API", PPLS_PAGE, date.today().isoformat()),
                Document("40 CFR 152.25(f): minimum risk pesticides (eCFR)", ECFR_PAGE, day)] + ([ppis] if ppis else [])

    def _strengths(self, pc_codes: set[str]) -> tuple[list[dict], dict]:
        if self.ppis is None:
            return [], strengths.not_published(f"EPA's product formulation files could not be read this time ({self.ppis_error}).")
        items = []
        for pc in pc_codes:
            for reg, pct in self.ppis["formula"].get(pc.zfill(6), []):
                product = self.ppis["products"].get(reg)
                if not product or not product["active"]:
                    continue
                form = self.ppis["forms"].get(product["form"], "")
                household = reg in self.ppis["household"]
                items.append(strengths.row(strengths.format_name(form) or form.capitalize() or None, pct, "%", None,
                                           household=household, audience="Household / personal use" if household else "Other sites",
                                           original=f"{product['name']} (EPA Reg. No. {reg}): {pct:g}% ({form})",
                                           url=PRODUCT_PAGE.format(reg=reg)))
        rows = strengths.aggregate(items)
        return rows, strengths.summary(
            rows, "highest_registered",
            "Strongest active (registered) EPA product per form, from EPA's PPIS files; not a legal ceiling. Household = "
            "registered for household, domestic-dwelling, residential or skin/clothing use. Technical-grade products are "
            "left out of the maximum.")

    async def _products(self, alias: str) -> list[dict]:
        """EPA's API drops connections and answers 502 now and then: up to 5 tries, a fresh connection each time."""
        for attempt in range(5):
            try:
                async with httpx.AsyncClient(timeout=120, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
                    response = await client.get(PPLS.format(name=quote(alias)))
                if response.status_code == 404:
                    return []
                response.raise_for_status()
                return response.json().get("items") or []
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                if isinstance(error, httpx.HTTPStatusError) and error.response.status_code < 500 or attempt == 4:
                    raise
                await asyncio.sleep(5 * (attempt + 1))
        return []

    async def check(self, name: str, aliases: list[str], cas=None) -> Finding:
        items: dict[tuple, dict] = {}
        matched: set[str] = set()
        # EPA matches part of a name but not across spelling differences ("lambda-Cyhalothrin" vs "lambda
        # cyhalothrin"), so search by each name's longest word and keep only exact matches of a full alias.
        terms = list(dict.fromkeys(max(a.split(), key=len) for a in aliases))
        for term in [t for t in terms if len(t) >= 4]:
            for item in await self._products(term):
                ingredient = norm(item.get("ingredientname") or "")
                hit = next((a for a in aliases if find(ingredient, a) is not None), None)
                if hit:
                    matched.add(hit)
                    items[(item.get("eparegnumber"), item.get("productname"), item.get("ingredientname"))] = item
            await asyncio.sleep(PAUSE_S)

        exempt_alias = next((a for a in aliases if find(norm(self.minimum_risk_text), a) is not None), None)
        products = list(items.values())
        registered = {p["eparegnumber"]: p for p in products if (p.get("registrationstatus") or "").lower() == "registered"}
        cancelled = {p["eparegnumber"] for p in products if (p.get("registrationstatus") or "").lower() == "cancelled"} - set(registered)
        names = Counter(p.get("ingredientname") for p in products)
        details = {"registered_products": len(registered), "cancelled_products": len(cancelled),
                   "epa_names": [n for n, _ in names.most_common(4)], "minimum_risk": bool(exempt_alias),
                   "pc_code": next((p.get("pccode") for p in products if p.get("pccode")), None)}

        evidence = [Evidence(f"{p.get('productname')} (EPA Reg. No. {p.get('eparegnumber')}), {p.get('registrationstatus')}"
                             + (f" since {p.get('productstatusdate')}" if p.get("productstatusdate") else ""),
                             f"PPLS, ingredient \"{p.get('ingredientname')}\"", PRODUCT_PAGE.format(reg=p.get("eparegnumber")))
                    for p in sorted(registered.values(), key=lambda p: p.get("productstatusdate") or "", reverse=True)[:5]]
        if exempt_alias:
            i = norm(self.minimum_risk_text).find(exempt_alias)
            snippet = norm(self.minimum_risk_text)[max(0, i - 40): i + 80]
            evidence.insert(0, Evidence(f"Listed as a minimum-risk active ingredient: ...{snippet}...", "40 CFR 152.25(f)", ECFR_PAGE))

        rows, strength = self._strengths({p["pccode"] for p in registered.values() if p.get("pccode")})
        if exempt_alias and not registered:
            strength = strengths.not_published("Minimum-risk (25(b)) products are not registered with EPA, so EPA has no "
                                               "product strengths for them; 40 CFR 152.25(f) sets no concentration limit.")

        if registered:
            summary = f"{len(registered)} registered product(s) with EPA"
            if exempt_alias:
                summary += "; also on the minimum-risk (25(b)) exempt list"
            household = any(r.get("household") for r in rows) if rows else None
            return Finding("approved", summary, household, evidence, details, sorted(matched | ({exempt_alias} if exempt_alias else set())),
                           rows, strength)
        if exempt_alias:
            return Finding("exempt", "Minimum-risk ingredient: products may be sold without EPA registration (FIFRA 25(b))",
                           None, evidence, details, [exempt_alias], [], strength)
        if cancelled:
            sample = next(iter(items.values()))
            evidence.append(Evidence(f"{sample.get('productname')} (EPA Reg. No. {sample.get('eparegnumber')}), Cancelled", "PPLS",
                                     PRODUCT_PAGE.format(reg=sample.get("eparegnumber"))))
            return Finding("not_approved", f"All {len(cancelled)} EPA registration(s) are cancelled", False, evidence, details, sorted(matched))
        return Finding("not_listed", "No EPA-registered product contains it, and it is not on the minimum-risk list", None, evidence, details)


def _unzip(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read(z.namelist()[0]).decode("latin-1")


def _reg(raw: str) -> str:
    """'00000107173' -> '1-7173' (registrant number - product number)."""
    return f"{int(raw[:6])}-{int(raw[6:11])}"


def _read_ppis(product: bytes, formula_zip: bytes, formname: bytes, sitename: bytes, prodsite: bytes) -> dict:
    """The PPIS fixed-width files: product.txt (REG_NR 1-11, FORM_CODE 12-13, CAN_DATE 23-30, PROD_NAME 33-102),
    formula.txt (REG_NR 1-11, PC_CODE 12-17, PC_PCT 18-24 with 4 decimals), formname.txt (code 1-2, name 3-80),
    sitename.txt (code 1-9, name), prodsite.txt (REG_NR 1-11, SITE_CODE 12-20)."""
    products = {}
    for line in _unzip(product).splitlines():
        if len(line) >= 33 and line[:11].isdigit():
            products[_reg(line[:11])] = {"form": line[11:13], "active": line[22:30] == "00000000", "name": line[32:102].strip()}
    formula: dict[str, list[tuple[str, float]]] = {}
    for line in _unzip(formula_zip).splitlines():
        if len(line) >= 24 and line[:24].isdigit():
            formula.setdefault(line[11:17], []).append((_reg(line[:11]), int(line[17:24]) / 10000))
    forms = {line[:2]: line[2:].strip() for line in _unzip(formname).splitlines() if len(line) > 2}
    household_sites = {line[:9] for line in _unzip(sitename).splitlines() if len(line) > 9 and _HOUSEHOLD_SITES.search(line[9:])}
    household = {_reg(line[:11]) for line in _unzip(prodsite).splitlines() if len(line) >= 20 and line[11:20] in household_sites}
    if len(products) < 1000 or len(formula) < 100:
        raise RuntimeError("The PPIS files look incomplete (the layout may have changed)")
    return {"products": products, "formula": formula, "forms": forms, "household": household}
