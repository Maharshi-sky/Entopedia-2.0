"""What every country check returns, the status words, and helpers for reading official files."""
import asyncio
import io
import re
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Optional

from app.news.http_client import download

# Status of one ingredient in one country, most to least favourable for selling a household product there.
STATUSES = {
    "approved": "Approved",            # approved / registered for household or insecticide use
    "approved_other": "Other uses",    # approved, but not for household or insecticide use
    "exempt": "Exempt",                # allowed without registration (US minimum-risk list)
    "under_review": "Under review",
    "restricted": "Restricted",
    "not_approved": "Not approved",    # refused, expired, excluded, all registrations cancelled
    "banned": "Banned",
    "not_listed": "Not listed",        # not in this register at all
    "error": "Check failed",
}


@dataclass
class Evidence:
    text: str                          # the register's own words for this ingredient
    where: str = ""                    # which document / section / column it came from
    url: Optional[str] = None


@dataclass
class Finding:
    status: str
    summary: str
    household: Optional[bool] = None   # approved for household use (None: the register doesn't say)
    evidence: list[Evidence] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    matched: list[str] = field(default_factory=list)  # the names that were found in the register
    formulations: list[dict] = field(default_factory=list)  # strengths.row(): format, strength, audience
    strength: Optional[dict] = None                         # strengths.summary(): the maximum and the formats

    def as_doc(self) -> dict:
        return {"status": self.status, "label": STATUSES[self.status], "summary": self.summary,
                "household": self.household, "matched": self.matched, "details": self.details,
                "evidence": [{"text": e.text[:600], "where": e.where, "url": e.url} for e in self.evidence[:12]],
                "formulations": self.formulations[:80], "strength": self.strength}


@dataclass
class Document:
    """An official file a check read: shown on the page as the source, with its date."""
    title: str
    url: str
    as_of: Optional[str] = None        # the date the publisher gives the data (ISO), when known
    via: str = "direct"

    def as_doc(self) -> dict:
        return {"title": self.title, "url": self.url, "as_of": self.as_of, "via": self.via}


async def fetch(url: str) -> tuple[bytes, Optional[str], str]:
    """(bytes, Last-Modified as an ISO date, direct|zyte)."""
    data, headers, via = await download(url)
    modified = None
    if headers.get("last-modified"):
        try:
            modified = parsedate_to_datetime(headers["last-modified"]).date().isoformat()
        except (TypeError, ValueError):
            modified = None
    return data, modified, via


def _pdf_lines(data: bytes) -> list[str]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    lines: list[str] = []
    for page in reader.pages:
        lines.extend(" ".join(line.split()) for line in (page.extract_text() or "").splitlines())
    return [line for line in lines if line]


async def pdf_lines(data: bytes) -> list[str]:
    """Text lines of a PDF (read in a thread: big PDFs take a few seconds)."""
    return await asyncio.to_thread(_pdf_lines, data)


async def pdf_text(data: bytes) -> str:
    return " ".join(await pdf_lines(data))


def date_in(text: str) -> Optional[str]:
    """The first date written like 31.03.2026 or 31/03/2026 in `text`, as ISO."""
    m = re.search(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\b", text or "")
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    y = y + 2000 if y < 100 else y
    if not (1 <= d <= 31 and 1 <= mo <= 12):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


def clean_item(line: str) -> str:
    """A register line without its list number ("25. Allethrin 04 % Mat" -> "Allethrin 04 % Mat")."""
    return re.sub(r"^\s*(\(?\d{1,4}\s*[.)]?|\(?[ivxIVX]{1,4}[.)]|[a-zA-Z][.)])\s+", "", line).strip()
