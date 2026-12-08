"""
Product Library bulk import: a spreadsheet template with a "url" column, and reading the Amazon links back out of
a filled-in copy (.xlsx or .csv). Each link is then read and saved one at a time (POST /products/import-url),
so the page can show progress row by row.
"""
import csv
import io
import re
from typing import Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.competitor.extraction import amazon_asin

MAX_ROWS = 200
MAX_FILE_BYTES = 5 * 1024 * 1024
URL_HEADERS = {"url", "urls", "amazon url", "amazon link", "product url", "product link", "link"}
_AMAZON_RE = re.compile(r"^https?://(?:www\.)?(?:amazon\.[a-z.]+|amzn\.(?:in|to|eu)|a\.co)/", re.I)


class ImportFileError(ValueError):
    """The file can't be read as a product list; the message says why."""


def template() -> bytes:
    """The import template: a "url" column to fill with one Amazon product link per row, and a sheet of help."""
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Products"
    sheet["A1"] = "url"
    sheet["A1"].font = Font(bold=True, color="FFFFFF")
    sheet["A1"].fill = PatternFill("solid", fgColor="0F4C3A")
    sheet.column_dimensions["A"].width = 90
    sheet.freeze_panes = "A2"

    help_sheet = wb.create_sheet("How to use")
    lines = [
        "Import products into the Product Library from Amazon links",
        "",
        "1. On the Products sheet, paste one Amazon product link per row under the \"url\" heading, from row 2 down.",
        "   Example: https://www.amazon.in/dp/B0982DRKF9",
        "2. Keep the \"url\" heading in cell A1. Blank rows are skipped.",
        f"3. Up to {MAX_ROWS} links per file. Save as .xlsx (or .csv).",
        "4. In Entopedia: Competitor Intelligence > Product Library > Add Product > Import, and choose the file.",
        "",
        "Each link is read like 'From Amazon link': price, M.R.P., pack sizes and photos from the listing, and the",
        "pack photos read by the AI for the actives, ingredients, claims and registration number.",
        "Links already in the library, links that appear twice and links that aren't Amazon product pages are skipped.",
        "Check the imported products afterwards and correct anything with Edit.",
    ]
    for i, line in enumerate(lines, start=1):
        help_sheet.cell(row=i, column=1, value=line)
    help_sheet["A1"].font = Font(bold=True, size=13)
    help_sheet.column_dimensions["A"].width = 110
    for row in help_sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=False)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _cells_xlsx(data: bytes) -> list[list[str]]:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:  # noqa: BLE001
        raise ImportFileError("The file couldn't be opened as an Excel workbook (.xlsx).") from error
    try:
        # The sheet with a "url" heading; otherwise the first sheet.
        sheets = [wb[name] for name in wb.sheetnames]
        for sheet in sheets:
            rows = [[_cell_text(c) for c in row] for row in sheet.iter_rows(max_row=MAX_ROWS * 2 + 5, values_only=True)]
            if _url_column(rows) is not None:
                return rows
        return [[_cell_text(c) for c in row] for row in sheets[0].iter_rows(max_row=MAX_ROWS * 2 + 5, values_only=True)]
    finally:
        wb.close()


def _cell_text(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _cells_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ImportFileError("The CSV file's text couldn't be read; save it as UTF-8.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [[_cell_text(c) for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def _url_column(rows: list[list[str]]) -> Optional[tuple[int, int]]:
    """(header row, column) of the "url" heading, looked for in the first few rows."""
    for r, row in enumerate(rows[:5]):
        for c, value in enumerate(row):
            if value.strip().lower() in URL_HEADERS:
                return r, c
    return None


def read_links(filename: str, data: bytes) -> list[dict]:
    """The rows of a filled-in template: [{"row": spreadsheet row number, "url": ..., "status": "ready" | "invalid" |
    "repeat", "reason": ...}], blank rows left out."""
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError("The file is over 5 MB; a list of links is far smaller. Check it's the right file.")
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        rows = _cells_xlsx(data)
    elif name.endswith((".csv", ".txt")):
        rows = _cells_csv(data)
    else:
        raise ImportFileError("Use the downloaded template, saved as .xlsx or .csv.")

    found = _url_column(rows)
    if found is None:
        raise ImportFileError('No "url" column found. Keep the heading "url" in the first row of the template.')
    header_row, column = found

    links: list[dict] = []
    seen: dict[str, int] = {}
    for index, row in enumerate(rows[header_row + 1:], start=header_row + 2):
        url = row[column].strip() if column < len(row) else ""
        if not url:
            continue
        if len(links) >= MAX_ROWS:
            raise ImportFileError(f"The file has more than {MAX_ROWS} links. Split it into smaller files.")
        item = {"row": index, "url": url[:2000], "status": "ready", "reason": None}
        if not _AMAZON_RE.match(url):
            item.update(status="invalid", reason="Not an Amazon product link")
        else:
            key = amazon_asin(url) or url.lower()
            if key in seen:
                item.update(status="repeat", reason=f"Same product as row {seen[key]}")
            else:
                seen[key] = index
        links.append(item)
    if not links:
        raise ImportFileError('The "url" column is empty. Add one Amazon link per row under the heading.')
    return links
