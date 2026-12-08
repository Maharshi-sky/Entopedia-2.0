"""
India: the Central Insecticides Board & Registration Committee (CIB&RC, Directorate of Plant Protection,
Quarantine & Storage). Three official PDFs, found on the "Registered products" page (their file names carry the
date, so they are looked up each time):

  - pesticides registered under section 9(3) of the Insecticides Act, 1968
  - formulations registered for household / public health use and rodent control
  - pesticides banned, refused registration and restricted in use
"""
import re
from typing import Optional

from app.regulatory.ingredients import strengths
from app.regulatory.ingredients.names import find, locate, norm
from app.regulatory.ingredients.sources.base import Document, Evidence, Finding, clean_item, date_in, fetch, pdf_lines
from app.news.http_client import fetch_with_fallback

BASE = "https://ppqs.gov.in"
PAGE = f"{BASE}/divisions/cib-rc/registered-products"

COUNTRY = {"code": "IN", "name": "India", "authority": "CIB&RC",
           "register": "Insecticides Act 1968: registered, household and banned lists", "url": PAGE}

# Which PDF on the page is which (file names change with each update).
_FILES = {
    "registered": re.compile(r"list_of_pesticides_as_on", re.I),
    "household": re.compile(r"household|public_health", re.I),
    "banned": re.compile(r"banned", re.I),
}


class IndiaSource:
    country = COUNTRY

    def __init__(self) -> None:
        self.documents: list[Document] = []
        self.registered: list[str] = []
        self.household: list[tuple[str, str]] = []   # (section, line)
        self.banned: list[tuple[str, str]] = []      # (section, line)

    async def load(self) -> list[Document]:
        page, _ = await fetch_with_fallback(PAGE)
        links = {kind: None for kind in _FILES}
        for href in re.findall(r'href="([^"]+\.pdf)"', page.text, re.I):
            for kind, pattern in _FILES.items():
                if links[kind] is None and pattern.search(href):
                    links[kind] = href if href.startswith("http") else BASE + href
        missing = [k for k, v in links.items() if not v]
        if missing:
            raise RuntimeError(f"CIB&RC page has no {', '.join(missing)} list (the page layout may have changed)")

        for kind, url in links.items():
            data, modified, via = await fetch(url)
            lines = await pdf_lines(data)
            head = " ".join(lines[:6])
            title = {"registered": "Pesticides registered under section 9(3)",
                     "household": "Insecticides registered for household / public health use",
                     "banned": "Pesticides banned, refused registration and restricted in use"}[kind]
            self.documents.append(Document(title, url, date_in(head) or modified, via))
            if kind == "registered":
                self.registered = [clean_item(l) for l in lines if re.match(r"^\s*\d+\.?\s+\S", l)]
            elif kind == "household":
                self.household = _sections(lines, {"PUBLIC HEALTH": "Public health", "HOUSE HOLD": "Household",
                                                   "HOUSEHOLD": "Household", "RODENT": "Rodent control",
                                                   "COMBINATION": "Combination"})
            else:
                self.banned = _sections(lines, {"WITHDRAWN": "Withdrawn", "REFUSED": "Refused registration",
                                                "RESTRICTED": "Restricted", "BANNED": "Banned"})
        return self.documents

    async def check(self, name: str, aliases: list[str], cas: Optional[list[str]] = None) -> Finding:
        def hits(rows: list[str]) -> list[str]:
            return [r for r in rows if any(find(norm(r), a) is not None for a in aliases)]

        doc = {d.title: d.url for d in self.documents}
        registered = hits(self.registered)
        household = [(s, l) for s, l in self.household if hits([l])]
        banned = [(s, l) for s, l in self.banned if hits([l])]
        matched = sorted({a for a in aliases for r in registered + [l for _, l in household + banned] if find(norm(r), a) is not None})

        evidence = [Evidence(r, "Registered under section 9(3)", doc.get("Pesticides registered under section 9(3)")) for r in registered[:3]]
        evidence += [Evidence(clean_item(l), f"Household / public health list: {s}",
                              doc.get("Insecticides registered for household / public health use")) for s, l in household]
        evidence += [Evidence(clean_item(l), s, doc.get("Pesticides banned, refused registration and restricted in use")) for s, l in banned]

        formulations = [clean_item(l) for s, l in household if s in ("Household", "Combination")]
        public_health = [clean_item(l) for s, l in household if s == "Public health"]
        details = {"registered_9_3": bool(registered), "household_formulations": formulations,
                   "public_health_formulations": public_health}
        url = doc.get("Insecticides registered for household / public health use")
        rows = [r for s, l in household if (r := _strength_row(clean_item(l), s, aliases, url))]
        strength = strengths.summary(
            rows, "highest_registered",
            "Formulations registered by CIB&RC for household and public health use; the strongest registered "
            "formulation, not a legal ceiling. Other strengths or forms need their own registration.")

        def finding(status, summary, household_use):
            return Finding(status, summary, household_use, evidence, details, matched, rows, strength)

        kinds = {s for s, _ in banned}
        if kinds & {"Banned", "Withdrawn"}:
            return finding("banned", f"{' / '.join(sorted(kinds))} in India", False)
        if "Restricted" in kinds:
            rule = clean_item(next(l for s, l in banned if s == "Restricted"))
            rule = re.sub(rf"^({'|'.join(re.escape(w) for w in name.split())})\s+", "", rule, flags=re.I)[:160]
            return finding("restricted", f"Restricted: {rule}" + (f" ({len(formulations)} household formulation(s) registered)" if formulations else ""),
                           bool(formulations) or None)
        if formulations:
            return finding("approved", f"Registered; {len(formulations)} household formulation(s) approved, e.g. {formulations[0]}", True)
        if public_health:
            return finding("approved", f"Registered for public health use ({len(public_health)} formulation(s)); no household formulation listed", False)
        if registered:
            return finding("approved_other", "Registered under section 9(3), but no household or public health formulation is listed", False)
        if "Refused registration" in kinds:
            return finding("not_approved", "Refused registration in India", False)
        return finding("not_listed", "Not in the CIB&RC register of pesticides", None)


# The ingredient's own strength, written right after its name: "Transfluthrin 01.60 % Liquid Vaporizer",
# "Imidacloprid 30.5 w/w SC", "Lambda cyhalothrin 9.7% w/w(10% w/v)".
_STRENGTH = re.compile(r"^\s*[:\-]?\s*(\d+(?:\.\d+)?)\s*(%|w/w|w/v)?\s*(w/w|w/v)?", re.I)


def _strength_row(line: str, section: str, aliases: list[str], url: Optional[str]) -> Optional[dict]:
    m = next((m for a in aliases if (m := locate(line, a))), None)
    if not m:
        return None
    s = _STRENGTH.match(line[m.end():])
    value = strengths.to_number(s.group(1)) if s and (s.group(2) or s.group(3) or "%" in line) else None
    basis = next((b.lower() for b in (s.group(3), s.group(2)) if b and b.lower() in ("w/w", "w/v")), None) if s else None
    if basis is None:
        near = re.search(r"\b(w/w|w/v)\b", line[m.end(): m.end() + 40], re.I)
        basis = near.group(1).lower() if near else None
    fmt = strengths.format_name(line)
    if not fmt:
        # The form is usually the last word(s): "Imiprothrin 00.05 % + Cypermethrin 01 % CL" -> "CL"
        tail = re.split(r"%|w/[wv]", line)[-1]
        tail = re.sub(r"\(.*?\)|[^A-Za-z ]", " ", tail).strip()
        fmt = tail[:40] or None
    household = section in ("Household", "Combination")
    return strengths.row(fmt, value, "%", basis, audience="Household" if household else section, household=household,
                         original=line, combination="+" in line, url=url)


_ITEM = re.compile(r"^\s*(\d{1,3})\s*\.?(?:\s+|$)")


def _is_heading(line: str) -> bool:
    """A section heading: "III. PESTICIDES RESTRICTED…", "B. HOUSE HOLD", or a line in capitals. Description
    text inside an entry ("…are banned completely.") is not a heading."""
    if re.match(r"^\s*([IVX]{1,4}|[A-H])\.\s+\S", line):
        return True
    letters = [ch for ch in line if ch.isalpha()]
    return len(letters) >= 6 and sum(ch.isupper() for ch in letters) / len(letters) > 0.85 and len(line) < 160


def _sections(lines: list[str], headings: dict[str, str]) -> list[tuple[str, str]]:
    """Each numbered entry, its wrapped lines joined ("5." / "Cypermethrin" / "Cypermethrin 3% Smoke Generator is
    to be used only…" -> one entry), tagged with the section heading above it. A number starts a new entry only when
    it follows the previous one (or restarts at 1), so "6 % tablet" inside a description doesn't."""
    section: Optional[str] = None
    entries: list[list] = []          # [section, text]
    last = 0
    for line in lines:
        m = _ITEM.match(line)
        number = int(m.group(1)) if m else None
        if number is not None and (number == last + 1 or number == 1):
            last = number
            if section:
                entries.append([section, line])
            continue
        if _is_heading(line):
            upper = line.upper()
            for word, label in headings.items():
                if word in upper:
                    section = label
                    break
            continue
        if entries and entries[-1][0] == section:
            entries[-1][1] += " " + line   # continuation of the current entry
    return [(s, " ".join(t.split())) for s, t in entries]
