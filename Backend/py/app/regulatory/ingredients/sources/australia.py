"""
Australia: the Australian Pesticides and Veterinary Medicines Authority (APVMA), from its PubCRIS register,
published as open data on data.gov.au (updated by the APVMA):

  constit.csv   every chemical constituent (code, name)
  prodcon.csv   which constituents each product contains (A = active)
  product.csv   every product: registered products (R) and approved active constituents (TG), with use group
"""
import asyncio
import csv
import io
import re
from typing import Optional

import httpx

from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.names import find, norm
from app.regulatory.ingredients.sources.base import Document, Evidence, Finding, fetch
from app.news.http_client import USER_AGENT

CKAN = "https://data.gov.au/data/api/3/action/package_search?q=pubcris"
PUBCRIS = "https://portal.apvma.gov.au/pubcris"

COUNTRY = {"code": "AU", "name": "Australia", "authority": "APVMA",
           "register": "PubCRIS register of products and approved active constituents", "url": PUBCRIS}


def _rows(data: bytes) -> list[dict]:
    return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(data.decode("utf-8-sig", "replace")))]


class AustraliaSource:
    country = COUNTRY

    def __init__(self) -> None:
        self.constituents: list[dict] = []
        self.links: dict[str, list[str]] = {}   # constituent code -> product codes (as active)
        self.products: dict[str, dict] = {}
        self.amounts: dict[tuple[str, str], tuple[str, str]] = {}  # (product, constituent) -> (amount, unit)

    async def load(self) -> list[Document]:
        async with httpx.AsyncClient(timeout=60, headers={"User-Agent": USER_AGENT}) as client:
            result = (await client.get(CKAN)).json()["result"]["results"]
        dataset = next((d for d in result if "PUBCRIS" in (d.get("title") or "").upper()), None)
        if not dataset:
            raise RuntimeError("The APVMA PubCRIS dataset was not found on data.gov.au")
        urls = {r.get("name"): r.get("url") for r in dataset.get("resources") or []}
        missing = [f for f in ("constit.csv", "prodcon.csv", "product.csv") if not urls.get(f)]
        if missing:
            raise RuntimeError(f"The PubCRIS dataset has no {', '.join(missing)}")

        files = await asyncio.gather(*(fetch(urls[f]) for f in ("constit.csv", "prodcon.csv", "product.csv")))
        constit, prodcon, product = await asyncio.gather(*(asyncio.to_thread(_rows, f[0]) for f in files))
        self.constituents = constit
        for r in prodcon:
            if r.get("ctype") == "A":
                self.links.setdefault(r["ccode"], []).append(r["pcode"])
                self.amounts[(r["pcode"], r["ccode"])] = (r.get("camount", ""), r.get("cucode", ""))
        self.products = {r["pcode"]: r for r in product}
        as_of = (dataset.get("metadata_modified") or "")[:10] or files[2][1]
        page = f"https://data.gov.au/data/dataset/{dataset.get('name') or dataset.get('id')}"
        return [Document("APVMA PubCRIS dataset (data.gov.au)", page, as_of, files[2][2])]

    async def check(self, name: str, aliases: list[str], cas: Optional[list[str]] = None) -> Finding:
        codes, matched = [], set()
        for c in self.constituents:
            hit = next((a for a in aliases if find(norm(c.get("cname", "")), a) is not None), None)
            if hit:
                codes.append(c)
                matched.add(hit)
        if not codes:
            return Finding("not_listed", "Not a constituent in the APVMA register")

        products = [self.products[p] for c in codes for p in self.links.get(c["ccode"], []) if p in self.products]
        registered = {p["pcode"]: p for p in products if p.get("regcode") == "R" and not p.get("typedesc", "").startswith("TG")}
        approvals = {p["pcode"]: p for p in products if p.get("typedesc", "").startswith("TG")}
        approvals |= {p["pcode"]: p for p in self.products.values()
                      if p.get("typedesc", "").startswith("TG") and any(find(norm(p.get("fpname", "")), a) is not None for a in aliases)}
        household = [p for p in registered.values() if "HOUSEHOLD" in p.get("hlevel1", "").upper()]

        def line(p: dict) -> str:
            expires = (p.get("expdate") or "").split(" ")[0]
            return f"{p.get('fpname')} ({p.get('sname')}), {p.get('hlevel1') or p.get('typedesc')}" + (f", registered until {expires}" if expires else "")

        evidence = [Evidence(line(p), "Registered product (household)", PUBCRIS) for p in household[:4]]
        evidence += [Evidence(line(p), "Registered product", PUBCRIS) for p in list(registered.values())[:6] if p not in household][: max(0, 6 - len(evidence))]
        evidence += [Evidence(f"Approved active constituent: {p.get('fpname')} ({p.get('sname')})", "Active constituent approval", PUBCRIS)
                     for p in list(approvals.values())[:2]]
        details = {"registered_products": len(registered), "household_products": len(household),
                   "active_approvals": len(approvals), "apvma_names": sorted({c["cname"] for c in codes})[:5]}

        # Strength of this ingredient in each registered product, grouped by product form.
        ccodes = {c["ccode"] for c in codes}
        household_codes = {p["pcode"] for p in household}
        per_product = []
        for p in registered.values():
            amount, unit = next((self.amounts[(p["pcode"], c)] for c in ccodes if (p["pcode"], c) in self.amounts), ("", ""))
            raw = strengths.to_number(amount) if amount else None
            value, basis = strengths.to_percent(raw, unit)
            shown_unit = "%" if value is not None else (unit.strip() or "%")
            form = p.get("fdesc") or ""
            per_product.append(strengths.row(
                strengths.format_name(form) or (form.capitalize() if re.search(r"[A-Za-z]{3}", form) else None),
                value if value is not None else raw, shown_unit, basis, household=p["pcode"] in household_codes,
                audience="Household" if p["pcode"] in household_codes else (p.get("hlevel1") or "").capitalize() or None,
                original=f"{p.get('fpname')}: {raw:g} {unit.strip()} ({p.get('fdesc')})" if raw is not None else p.get("fpname"),
                url=PUBCRIS))
        rows = strengths.aggregate(per_product)
        strength = strengths.summary(
            rows, "highest_registered",
            "Strongest registered product per form (APVMA PubCRIS); not a legal ceiling. Household = products in the "
            "household insecticide group.")

        if household:
            return Finding("approved", f"{len(registered)} registered product(s), {len(household)} for household use", True,
                           evidence, details, sorted(matched), rows, strength)
        if registered:
            return Finding("approved", f"{len(registered)} registered product(s); none in the household insecticide group", False,
                           evidence, details, sorted(matched), rows, strength)
        if approvals:
            return Finding("approved_other", "Approved as an active constituent, but no registered product contains it",
                           None, evidence, details, sorted(matched))
        return Finding("not_listed", "Known constituent, but no current approval or registered product", None, evidence, details, sorted(matched))
