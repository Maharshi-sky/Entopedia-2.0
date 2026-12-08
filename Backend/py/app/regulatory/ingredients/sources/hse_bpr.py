"""
EU and Great Britain: biocidal active substances under the Biocidal Products Regulation (BPR), which covers
household insecticides (product type PT18) and insect repellents (PT19).

Source: the UK Health and Safety Executive's "BPR active substance lists for GB and NI" workbook. It has one sheet
for the EU list (which also applies in Northern Ireland) and one for the GB list, each row a substance in one
product type with its approval status, dates and legal act. ECHA's own pages cannot be read automatically (they
block programs), so this official copy is used; each EU row names the EU legal act it comes from.
"""
import asyncio
import io
import re
from datetime import datetime
from typing import Optional

from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.names import find, norm
from app.regulatory.ingredients.sources.base import Document, Evidence, Finding, fetch

PAGE = "https://www.hse.gov.uk/biocides/active-substances/uk-list-active-substances.htm"
BASE = "https://www.hse.gov.uk/biocides"

HOUSEHOLD_TYPES = ("PT18", "PT19")  # insecticides; repellents and attractants

_APPROVED = ("approved",)            # "Approved", "Approved - under renewal", "Approved - early review initiated"
_REVIEW = ("under review", "under assessment", "notified", "open invitation")


def _status_of(text: str) -> str:
    t = (text or "").strip().lower()
    if t.startswith(_APPROVED):
        return "approved"
    if t.startswith(_REVIEW):
        return "under_review"
    return "not_approved"   # not approved, non-inclusion, expired, application withdrawn, no longer supported


def _day(value) -> Optional[str]:
    if isinstance(value, datetime):
        return value.date().isoformat()
    text = str(value or "").strip()
    return text[:10] if re.match(r"\d{4}-\d{2}-\d{2}", text) else None


class HseWorkbook:
    """Downloads and reads the workbook once for both countries."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.sheets: Optional[dict[str, list[dict]]] = None
        self.document: Optional[Document] = None

    async def load(self) -> None:
        async with self._lock:
            if self.sheets is not None:
                return
            from app.news.http_client import fetch_with_fallback

            page, _ = await fetch_with_fallback(PAGE)
            m = re.search(r'href="([^"]+\.xlsx)"', page.text, re.I)
            if not m:
                raise RuntimeError("The HSE page has no workbook link (the page layout may have changed)")
            href = m.group(1)
            url = href if href.startswith("http") else f"{BASE}/{href.replace('../', '')}"
            data, modified, via = await fetch(url)
            self.sheets = await asyncio.to_thread(_read, data)
            self.document = Document("HSE: BPR active substance lists for GB and NI", url, modified, via)


def _read(data: bytes) -> dict[str, list[dict]]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets: dict[str, list[dict]] = {}
    for ws in book.worksheets:
        key = "EU" if ws.title.upper().startswith("EU BIOCIDAL") else "GB" if ws.title.upper().startswith("GB BIOCIDAL") else None
        if not key:
            continue
        rows = list(ws.iter_rows(values_only=True))
        header_at = next((i for i, r in enumerate(rows[:30]) if any(str(c or "").strip().lower() == "product type" for c in r)), None)
        if header_at is None:
            raise RuntimeError(f"No header row in the {ws.title} sheet")
        header = [" ".join(str(c or "").split()) for c in rows[header_at]]
        sheets[key] = [dict(zip(header, r)) for r in rows[header_at + 1:] if any(r)]
    book.close()
    if set(sheets) != {"EU", "GB"}:
        raise RuntimeError("The HSE workbook no longer has the EU and GB sheets")
    return sheets


def _col(row: dict, *starts: str):
    for k, v in row.items():
        if k.lower().startswith(starts):
            return v
    return None


class BprSource:
    """One country (EU or GB) read from the shared workbook."""

    def __init__(self, key: str, workbook: HseWorkbook) -> None:
        self.key = key
        self.workbook = workbook
        self.country = {
            "EU": {"code": "EU", "name": "European Union", "authority": "EU BPR (ECHA)",
                   "register": "Biocidal active substances, EU list (via HSE)", "url": PAGE},
            "GB": {"code": "GB", "name": "United Kingdom", "authority": "HSE (GB BPR)",
                   "register": "Biocidal active substances, GB list", "url": PAGE},
        }[key]

    async def load(self) -> list[Document]:
        await self.workbook.load()
        return [self.workbook.document]

    async def check(self, name: str, aliases: list[str], cas: Optional[list[str]] = None) -> Finding:
        finding = self._check(aliases, cas)
        if finding.status in ("approved", "under_review", "approved_other"):
            finding.strength = strengths.not_published(
                "The BPR approves the active substance; formats and concentrations are set in each product's "
                "authorisation (SPC), which is not published as open data. Check ECHA's product search (EU) or HSE (GB) "
                "for specific products.")
        return finding

    def _check(self, aliases: list[str], cas: Optional[list[str]]) -> Finding:
        rows = []
        for row in self.workbook.sheets[self.key]:
            names = " | ".join(str(_col(row, k) or "") for k in ("substance name", "common name"))
            row_cas = set(re.findall(r"\d{2,7}-\d{2}-\d", str(_col(row, "cas number") or "")))
            if cas and row_cas:
                # The CAS number decides when both are known: the list's names have typos ("Aalpha-cypermethrin")
                # and alpha-cypermethrin (67375-30-8) is not cypermethrin (52315-07-8).
                if row_cas & set(cas):
                    rows.append(row)
            elif any(find(norm(names), a) is not None for a in aliases):
                rows.append(row)
        if not rows:
            return Finding("not_listed", f"Not in the {self.country['register']}")

        url = self.workbook.document.url
        evidence, by_type = [], {}
        for row in sorted(rows, key=lambda r: str(_col(r, "product type") or "")):
            ptype = str(_col(row, "product type") or "").strip()
            code = ptype.split(" ", 1)[0]
            raw_status = " ".join(str(_col(row, "approval/") or "").split())
            status = _status_of(raw_status)
            start, expiry = _day(_col(row, "approval start")), _day(_col(row, "approval expiry"))
            act = " ".join(str(_col(row, "latest legal") or "").split())
            by_type.setdefault(code, []).append({"status": status, "status_text": raw_status, "start": start,
                                                 "expiry": expiry, "legal_act": act, "product_type": ptype})
            dates = ", ".join(x for x in (f"approved {start}" if start else "", f"expires {expiry}" if expiry else "") if x)
            evidence.append(Evidence(f"{ptype}: {raw_status}" + (f" ({dates})" if dates else "") + (f". {act}" if act else ""),
                                     f"{self.key} list, {code}", url))

        household = [e for code in HOUSEHOLD_TYPES for e in by_type.get(code, [])]
        evidence.sort(key=lambda e: 0 if e.where.endswith(HOUSEHOLD_TYPES) else 1)
        details = {"product_types": by_type, "cas": sorted({str(_col(r, "cas number") or "").strip() for r in rows} - {""})}
        matched = [a for a in aliases if any(find(norm(str(_col(r, "substance name") or "") + " " + str(_col(r, "common name") or "")), a) is not None for r in rows)]

        approved = [e for e in household if e["status"] == "approved"]
        if approved:
            types = ", ".join(sorted({e["product_type"].split(" - ", 1)[0] for e in approved}))
            expiry = min((e["expiry"] for e in approved if e["expiry"]), default=None)
            details["expiry"] = expiry
            return Finding("approved", f"Approved for {types}" + (f", approval expires {expiry}" if expiry else ""),
                           True, evidence, details, matched)
        if any(e["status"] == "under_review" for e in household):
            return Finding("under_review", "Under review for insecticide / repellent use (PT18/PT19)", None, evidence, details, matched)
        other = sorted({c for c, es in by_type.items() if any(e["status"] == "approved" for e in es)})
        if other:
            return Finding("approved_other", f"Approved only for other product types ({', '.join(other)}), not as an insecticide or repellent",
                           False, evidence, details, matched)
        if household:
            word = household[0]["status_text"] or "Not approved"
            return Finding("not_approved", f"{word} for insecticide / repellent use (PT18/PT19)", False, evidence, details, matched)
        return Finding("not_approved", "Listed, but not approved for any product type", False, evidence, details, matched)
