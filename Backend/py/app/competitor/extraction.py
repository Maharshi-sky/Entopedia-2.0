"""
Product Library: a product draft read from an Amazon listing or from photos of the pack.

  Amazon link  -> the listing page (through Zyte, which Amazon doesn't block; a direct request when Zyte isn't set or
                  fails) gives title, brand, price, M.R.P., the image gallery, "About this item", the product details
                  and the pack-size options (each option's own page gives its price). The gallery photos are then read
                  like uploaded photos.
  Photos       -> Groq's vision model (GROQ_VISION_MODEL) reads the packs: brand, product name, format, actives with
                  strength, other ingredients, claims, pests, net quantity, M.R.P., manufacturer, registration number,
                  warnings. One photo per request (see read_pack); the answers are merged.

Uploaded pack photos are kept in file storage (app/services/file_storage.py: Supabase Storage, or the server's disk
while developing) under products/<uuid>.<ext>, and served at /api/product-photo/<name>.

The reading copies only what is printed: a field the photos don't show stays empty, so the draft never carries a
guessed active or claim. Nothing is saved here; the user checks the draft and saves it (POST /products).
"""
import asyncio
import base64
import html as html_lib
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx

from app.news import http_client
from app.services import file_storage, llm
from app.services import groq_service as groq
from app.utils.logger import logger

FORMATS = ["LV", "Coil", "Card", "Aerosol", "Mat", "Cream", "Lotion", "Roll-on", "Spray", "Patch / Band", "Gel",
           "Bait", "Powder", "Incense", "Machine", "Other"]

MAX_GALLERY = 15          # Amazon photos kept per product (the library's limit is 15 too)
MAX_UPLOADS = 8
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_VARIANT_PAGES = 6
VISION_BATCH = 1          # photos per Groq request (see read_pack)
VISION_MAX_PHOTOS = 15    # listing photos read per product: all of them, in the listing's order
RATE_LIMIT_WAIT_S = 30
RATE_LIMIT_TRIES = 4      # tries per photo when Groq's per-minute limit refuses it
VISION_MAX_SIDE = 1600    # photos are scaled down to this before they are sent

_BROWSER_HEADERS = {
    "User-Agent": http_client.USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}


class ExtractionError(RuntimeError):
    """Something the user can act on (bad link, unreadable photos, no AI configured)."""


# ── Amazon listing ───────────────────────────────────────────────────────────

_ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{10})(?:[/?#]|$)", re.I)
_GALLERY_ENTRY_RE = re.compile(
    r'"hiRes":(?:null|"(https://m\.media-amazon\.com/images/I/[^"]+)")[^{}]{0,400}?'
    r'"large":"(https://m\.media-amazon\.com/images/I/[^"]+)"')
_GALLERY_HIRES_RE = re.compile(r'"hiRes":"(https://m\.media-amazon\.com/images/I/[^"]+)"')


def amazon_asin(url: str) -> Optional[str]:
    match = _ASIN_RE.search(url or "")
    return match.group(1).upper() if match else None


def amazon_host(url: str) -> str:
    match = re.match(r"https?://(?:www\.)?(amazon\.[a-z.]+)", url or "", re.I)
    return match.group(1).lower() if match else "amazon.in"


def _text(fragment: str) -> str:
    """Visible text of an HTML fragment, on one line."""
    fragment = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment or "", flags=re.S | re.I)
    fragment = re.sub(r"<br\s*/?>|</(?:p|li|div|tr)>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    lines = [" ".join(html_lib.unescape(line).replace("‎", "").replace("‏", "").split())
             for line in fragment.split("\n")]
    return "\n".join(line for line in lines if line)


def _section(page: str, marker: str, size: int = 20_000) -> str:
    start = page.find(marker)
    return page[start:start + size] if start != -1 else ""


def _money(raw: Optional[str]) -> Optional[float]:
    match = re.search(r"\d[\d,]*(?:\.\d+)?", raw or "")
    if not match:
        return None
    try:
        value = float(match.group(0).replace(",", ""))
    except ValueError:
        return None
    return value if 0 < value < 1_000_000 else None


_INITIAL_RE = re.compile(r"'colorImages':\s*\{\s*'initial':\s*(?:A\.\$\.parseJSON\(')?(\[.*?\])'?\)?\s*\}", re.S)


def _initial_gallery(page: str) -> list[str]:
    """The listing's own gallery as the page shows it (colorImages.initial), without the other variants' photos
    the page also carries."""
    match = _INITIAL_RE.search(page)
    if not match:
        return []
    try:
        items = json.loads(match.group(1).replace("\\'", "'"))
    except ValueError:
        return []
    return [u for u in ((i.get("hiRes") or i.get("large")) for i in items if isinstance(i, dict) and not _is_video(i))
            if isinstance(u, str) and u.startswith("https://m.media-amazon.com/images/I/") and not _VIDEO_URL_RE.search(u)]


# Videos: the listing keeps them apart ("videos"), but a video's poster can show up as a gallery entry; it is left out.
_VIDEO_URL_RE = re.compile(r"\.(?:mp4|m3u8|webm|mov)(?:$|\?)|/vse-vms-|video", re.I)


def _is_video(item: dict) -> bool:
    return bool(item.get("videoUrl") or item.get("isVideo") or item.get("mediaType") == "VIDEO"
                or "VIDEO" in str(item.get("variant") or "").upper())


def _gallery(page: str) -> list[str]:
    """Gallery photos in page order: hiRes where there is one, else that photo's "large" URL; one per photo."""
    urls = _initial_gallery(page) or [(m.group(1) or m.group(2)) for m in _GALLERY_ENTRY_RE.finditer(page)]
    if not urls:
        urls = [m.group(1) for m in _GALLERY_HIRES_RE.finditer(page)]
    urls = [u for u in urls if not _VIDEO_URL_RE.search(u)]
    seen: set[str] = set()
    gallery = []
    for url in urls:
        key = url.split("/images/I/", 1)[-1].split(".", 1)[0]
        if key not in seen:
            seen.add(key)
            gallery.append(url)
    return gallery


def _price(page: str) -> Optional[float]:
    """The price to pay, from the main price block (other widgets on the page carry other prices)."""
    block = _section(page, 'id="corePriceDisplay_desktop_feature_div"', 6000) or _section(page, 'id="corePrice_feature_div"', 6000)
    for pattern in (r'apex-pricetopay-accessibility-label[^>]*>\s*([^<]+)', r'priceToPay[^>]*>.*?a-offscreen">\s*([^<]+)',
                    r'class="a-price-whole">([^<]+)'):
        match = re.search(pattern, block, re.S)
        if match and _money(match.group(1)):
            return _money(match.group(1))
    match = re.search(r'"priceAmount":([0-9.]+)', page)
    return _money(match.group(1)) if match else None


def _mrp(page: str) -> Optional[float]:
    block = _section(page, 'id="corePriceDisplay_desktop_feature_div"', 8000) or page
    match = re.search(r"M\.R\.P\.?:?\s*(?:<[^>]+>\s*)*₹?\s*([\d,]+(?:\.\d+)?)", block)
    return _money(match.group(1)) if match else None


def _detail_rows(page: str) -> dict[str, str]:
    """Label -> value from the product overview and the product details tables / bullets."""
    rows: dict[str, str] = {}
    for marker in ('id="productOverview_feature_div"', 'id="productDetails_techSpec_section_1"',
                   'id="productDetails_detailBullets_sections1"', 'id="detailBullets_feature_div"',
                   'id="prodDetails"'):
        block = _section(page, marker, 25_000)
        if not block:
            continue
        for label, value in re.findall(r"<tr[^>]*>\s*<t[hd][^>]*>(.*?)</t[hd]>\s*<td[^>]*>(.*?)</td>", block, re.S):
            label, value = _text(label).rstrip(" :"), _text(value)
            if label and value and len(label) < 60:
                rows.setdefault(label, value[:300])
        for label, value in re.findall(r'<span class="a-text-bold">(.*?)</span>\s*<span[^>]*>(.*?)</span>', block, re.S):
            label, value = _text(label).rstrip(" :"), _text(value)
            if label and value and len(label) < 60:
                rows.setdefault(label, value[:300])
    return rows


def _bullets(page: str) -> list[str]:
    block = _section(page, 'id="feature-bullets"', 10_000)
    bullets: list[str] = []
    for item in re.findall(r"<li[^>]*>(.*?)</li>", block, re.S):
        text = " ".join(_text(item).split())
        if len(text) >= 4 and text.lower() not in {b.lower() for b in bullets} and "see more product details" not in text.lower():
            bullets.append(text[:500])
    return bullets[:12]


def _important_info(page: str) -> dict[str, str]:
    """"Important information": Ingredients, Directions, Safety Information, Legal Disclaimer, as printed."""
    block = _section(page, 'id="important-information"', 15_000)
    info: dict[str, str] = {}
    for heading, body in re.findall(r"<h4[^>]*>(.*?)</h4>(.*?)(?=<h4|</div>\s*</div>\s*</div>|$)", block, re.S):
        label, text = _text(heading).rstrip(" :"), " ".join(_text(body).split())
        if label and text:
            info[label] = text[:1500]
    return info


def split_ingredients(text: str) -> list[str]:
    """"Transfluthrin, BHT and Perfume" -> ["Transfluthrin", "BHT", "Perfume"]; commas inside brackets are kept."""
    text = re.sub(r"^\s*ingredients?\s*[:\-]\s*", "", " ".join(str(text or "").split()), flags=re.I).strip(" .")
    text = re.sub(r"\s+and\s+(?![^()]*\))", ", ", text, flags=re.I)
    items, depth, current = [], 0, ""
    for ch in text:
        depth += ch in "([{"
        depth = max(0, depth - (ch in ")]}"))
        if ch in ",;" and depth == 0:
            items.append(current.strip(" ."))
            current = ""
        else:
            current += ch
    items.append(current.strip(" ."))
    return [i for i in items if 1 < len(i) < 200][:60]


def _variant_options(page: str, asin: str) -> tuple[Optional[str], list[tuple[str, str]]]:
    """This listing's option label and its siblings that differ in one option (pack size, refill vs kit):
    (current label, [(asin, label)])."""
    match = re.search(r'"dimensionValuesDisplayData"\s*:\s*(\{.*?\})\s*,\s*"', page, re.S)
    if not match:
        return None, []
    try:
        options: dict[str, list[str]] = json.loads(match.group(1))
    except ValueError:
        return None, []
    current = options.get(asin)
    if not current:
        return None, []
    near = {other: values for other, values in options.items()
            if other != asin and len(values) == len(current) and sum(v != c for v, c in zip(values, current)) == 1}
    varying = sorted({i for values in near.values() for i, (v, c) in enumerate(zip(values, current)) if v != c})
    shown = varying or list(range(len(current)))

    def label(values: list[str]) -> str:
        return " · ".join(values[i] for i in shown)

    return label(current), [(other, label(values)) for other, values in near.items()]


def parse_amazon(page: str, url: str) -> dict[str, Any]:
    """What the listing page itself says (no AI)."""
    asin = amazon_asin(url) or (re.search(r'data-csa-c-asin="([A-Z0-9]{10})"', page) or [None, None])[1]
    title_match = re.search(r'id="productTitle"[^>]*>(.*?)</span>', page, re.S)
    title = " ".join(_text(title_match.group(1)).split()) if title_match else None
    rows = _detail_rows(page)
    byline = re.search(r'id="bylineInfo"[^>]*>(.*?)</a>', page, re.S)
    byline_text = _text(byline.group(1)) if byline else ""
    brand = rows.get("Brand") or rows.get("Brand Name")
    if not brand and byline_text:
        brand = re.sub(r"^(Visit the |Brand:\s*)|\s+Store$", "", byline_text).strip() or None
    info = _important_info(page)
    ingredients = split_ingredients(info.get("Ingredients") or rows.get("Ingredients") or "")
    option_label, siblings = _variant_options(page, asin or "")
    host = amazon_host(url)
    return {
        "asin": asin,
        "url": f"https://www.{host}/dp/{asin}" if asin else url,
        "host": host,
        "title": title,
        "brand": brand,
        "price": _price(page),
        "mrp": _mrp(page),
        "images": _gallery(page),
        "bullets": _bullets(page),
        "details": rows,
        "important": info,
        "ingredients": ingredients,
        "option": option_label,
        "siblings": siblings,
        "manufacturer": rows.get("Manufacturer"),
        "net_quantity": rows.get("Net Quantity") or rows.get("Item Volume") or rows.get("Item Weight") or rows.get("Number of Items"),
        "form": rows.get("Item Form") or rows.get("Form"),
    }


async def fetch_page(url: str) -> str:
    """A listing page: through Zyte first (Amazon refuses most direct requests), then directly."""
    if http_client.zyte_configured():
        for attempt in range(2):
            try:
                page = (await http_client.zyte_get(url, timeout_ms=90_000)).text
                if 'id="productTitle"' in page or "dimensionValuesDisplayData" in page:
                    return page
            except Exception as error:  # noqa: BLE001 -- the direct request is tried next
                logger.info(f"Product extraction: Zyte fetch of {url} failed ({attempt + 1}/2): {error}")
            await asyncio.sleep(1.5)
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        for _ in range(2):
            try:
                response = await client.get(url, headers=_BROWSER_HEADERS)
                if response.status_code == 200 and 'id="productTitle"' in response.text:
                    return response.text
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
    raise ExtractionError("Amazon didn't return the product page. Check the link, or try again in a minute.")


async def _variant_prices(host: str, siblings: list[tuple[str, str]]) -> list[dict]:
    """Each sibling option's price, from its own page (in parallel; an option that can't be read is left out)."""
    async def one(item: tuple[str, str]) -> Optional[dict]:
        asin, label = item
        link = f"https://www.{host}/dp/{asin}"
        try:
            page = await fetch_page(link)
        except ExtractionError:
            return None
        price = _price(page)
        return {"pack_size": label, "price": price, "product_link": link, "asin": asin} if price else None

    results = await asyncio.gather(*(one(s) for s in siblings[:MAX_VARIANT_PAGES]))
    return [r for r in results if r]


# ── Photos ───────────────────────────────────────────────────────────────────

def image_type(data: bytes) -> Optional[str]:
    """The image's MIME type from its first bytes; None for anything that isn't a photo we can read."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc"):
        return "image/heic"
    return None


async def download_images(urls: list[str]) -> list[tuple[bytes, str, str]]:
    """(bytes, mime, url) for each photo that downloads; order kept."""
    async def one(client: httpx.AsyncClient, url: str):
        try:
            response = await client.get(url, headers={"User-Agent": http_client.USER_AGENT})
            data = response.content
            mime = image_type(data) if response.status_code == 200 else None
            return (data, mime, url) if mime and len(data) <= MAX_UPLOAD_BYTES else None
        except httpx.HTTPError:
            return None

    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        results = await asyncio.gather(*(one(client, u) for u in urls))
    return [r for r in results if r]


_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
_NAME_RE = re.compile(r"[0-9a-f-]{36}\.(jpg|png|webp|heic)")


def _storage_path(name: str) -> str:
    """Where a product photo is kept (the same rule file_storage.put uses for products/<name>)."""
    if file_storage.configured():
        return f"{file_storage.PREFIX}{file_storage.bucket()}/products/{name}"
    return str(file_storage._local_root() / "products" / name)  # noqa: SLF001


async def save_photo(data: bytes, mime: str) -> str:
    """Stores an uploaded photo; returns the path the app serves it at."""
    name = f"{uuid.uuid4()}.{_EXT[mime]}"
    await file_storage.put(f"products/{name}", data, mime)
    return f"/api/product-photo/{name}"


def photo_name(name: str) -> Optional[str]:
    """The name when it is one of ours (a uuid and a photo extension), else None."""
    return name if _NAME_RE.fullmatch(name or "") else None


async def read_photo(name: str) -> Optional[tuple[bytes, str]]:
    """(bytes, mime) of a stored product photo, or None."""
    if not photo_name(name):
        return None
    data = await file_storage.get(_storage_path(name))
    if not data:
        return None
    return data, image_type(data) or "application/octet-stream"


async def delete_photo(name: str) -> None:
    if photo_name(name):
        await file_storage.delete(_storage_path(name))


PACK_PROMPT = f"""You are reading photos of ONE household insecticide / insect-repellent product (mosquito liquid
vaporiser, coil, mat, card, aerosol, cream, roll-on, patch, gel, bait, etc.), mostly from the Indian market.
The photos may show the front, back and sides of the pack, close-ups of panels, and marketing images.

Copy ONLY what is printed and legible in the photos. Do not use outside knowledge, do not guess, do not translate
claims into your own words. If a field is not visible in any photo, use null (or [] for lists).

COMPOSITION: find the composition panel ("Chemical Composition", "Composition", "Ingredients", "Contains") and copy
EVERY line of it, not only the active. The active ingredient(s) go to "actives"; every other line goes to
"other_ingredients": perfume / fragrance (with the components printed in brackets), propellant (LPG, DME, CO2),
solvent (kerosene, hydrocarbon solvent, isopar), synergist (PBO), stabiliser / antioxidant (BHT), emulsifier, dye,
water, base material (coil / mat / card filler), and anything else listed. Keep each line whole: name, the details in
brackets and the amount exactly as printed ("0.30% w/w", "60.0% w/w", "Q.S."). Leave out the "Total: 100%" line.
When the panel is printed in English and another language, copy the English one; don't list a line twice.

Return one JSON object:
{{
  "brand": string|null,              // main brand as printed, e.g. "Good knight", "All Out", "Odomos", "HIT"
  "sub_brand": string|null,          // e.g. "Gold Flash", "Ultra", "Power Booster"
  "product_name": string|null,       // product name as printed, without the pack size
  "format": one of {json.dumps(FORMATS)} or null,
  "actives": [{{"name": string, "strength": string|null}}],   // active ingredients from the composition panel,
                                     // strength exactly as printed, e.g. "1.6% w/w", "0.88% w/w"
  "other_ingredients": [string],     // every other composition line, whole, e.g.
                                     // "Perfume (Citronellol, coumarin, Eugenol, geraniol, linalool etc) 0.30% w/w",
                                     // "LPG (Propellant) 60.0% w/w", "Deodorised kerosene 96.4% w/w"
  "claims": [string],                // every marketing / benefit claim printed, word for word,
                                     // e.g. "100% protection", "Kills dengue & malaria mosquitoes", "Lasts 60 nights"
                                     // (not footnotes; one entry per claim, no repeats)
  "claim_footnotes": [string],       // footnotes / disclaimers behind claims, e.g. "* Based on lab tests ..."
  "target_pests": [string],          // pests named on the pack, e.g. "mosquitoes", "cockroaches", "flies"
  "net_quantity": string|null,       // per unit, e.g. "45 ml", "10 coils", "625 ml"
  "pack_count": string|null,         // e.g. "Pack of 6", "2 refills"
  "mrp": number|null,                // M.R.P. in rupees as a number
  "manufacturer": string|null,       // "Manufactured by ..." company name
  "marketed_by": string|null,        // "Marketed by ..." company name
  "registration_no": string|null,    // the CIB&RC registration number as printed, usually starting "CIR-" or
                                     // "Reg. No.", e.g. "CIR-119010/2015-Fipronil (GEL)(352)-264". NOT the
                                     // manufacturing licence (Mfg. Lic. No.), batch, GSTIN, FSSAI or customer-care number
  "warnings": [string],              // short caution lines as printed (max 6)
  "directions": string|null,         // how to use, one short paragraph
  "language_note": string|null       // anything unreadable or in another language worth noting
}}"""


def _as_jpeg(data: bytes) -> Optional[str]:
    """The photo as base64 JPEG, scaled down to VISION_MAX_SIDE; None when it can't be read (e.g. HEIC)."""
    from PIL import Image  # local import: only photo reading needs Pillow

    try:
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            image.thumbnail((VISION_MAX_SIDE, VISION_MAX_SIDE))
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=85)
    except Exception:  # noqa: BLE001
        return None
    return base64.b64encode(out.getvalue()).decode()


def _merge(answers: list[dict]) -> dict:
    """One pack from the answers for each group of photos: the first value found for each field, lists joined."""
    merged: dict = {}
    for answer in answers:
        for key, value in answer.items():
            if isinstance(value, list):
                seen = merged.setdefault(key, [])
                for item in value:
                    if item not in seen:
                        seen.append(item)
            elif merged.get(key) in (None, "") and value not in (None, ""):
                merged[key] = value
    return merged


async def _read(prompt: str, model: str, images: list[str]) -> str:
    return await groq.groq_service.chat(prompt, system=PACK_PROMPT, model=model, json_mode=True, temperature=0,
                                        images=images, max_tokens=4000, timeout_ms=150_000)


def gallery_order(photos: list, limit: int = VISION_MAX_PHOTOS) -> list:
    """The listing photos to read: every one, in the order the listing shows them, up to `limit`. (The back of the
    pack, with the composition and registration number, can be anywhere in the gallery.)"""
    return list(photos)[:limit]


async def read_pack(images: list[tuple[bytes, str]], context: str = "") -> tuple[dict, str]:
    """The pack fields printed in the photos, and the model that read them.

    Every photo is read, one per request: the vision model reads small print best one photo at a time, and its
    per-minute token limit (about 7,000 on Groq's on-demand tier, ~2,500 per photo) doesn't fit several at once.
    A photo refused for the per-minute limit is tried again after RATE_LIMIT_WAIT_S, up to RATE_LIMIT_TRIES times."""
    if not images:
        return {}, ""
    if not groq.api_key():
        raise ExtractionError("No AI model is set up to read photos (GROQ_API_KEY).")
    readable = [j for j in (_as_jpeg(d) for d, _ in images) if j]
    if not readable:
        raise ExtractionError("These photos couldn't be read; send JPEG, PNG or WebP photos.")
    model = groq.vision_model()
    prompt = "Read these product photos." + (f"\n\nFor context only (the listing text, not the pack):\n{context}" if context else "")
    answers, problems = [], []
    for start in range(0, len(readable), VISION_BATCH):
        try:
            for attempt in range(RATE_LIMIT_TRIES):
                try:
                    text = await _read(prompt, model, readable[start:start + VISION_BATCH])
                    break
                except groq.GroqRateLimited:  # the per-minute limit: wait for it and try again
                    if attempt == RATE_LIMIT_TRIES - 1:
                        raise
                    await asyncio.sleep(RATE_LIMIT_WAIT_S)
            answer = llm.parse_json(text)
            if isinstance(answer, dict):
                answers.append(answer)
        except Exception as error:  # noqa: BLE001 -- the other photos may still read
            problems.append(str(error) or error.__class__.__name__)
    if not answers:
        raise ExtractionError(f"The AI couldn't read the photos ({'; '.join(problems)[:200]}).")
    merged = _merge(answers)
    if len(answers) > 1:
        # Each photo is read alone, so its note ("only the front is visible") is about that photo, not the pack.
        merged.pop("language_note", None)
    return merged, model


# ── Draft ────────────────────────────────────────────────────────────────────

_TOTAL_RE = re.compile(r"^\s*total\b", re.I)


def tidy_ingredients(values: Any, limit: int = 40) -> list[str]:
    """Composition lines, whole: pieces split at the commas inside brackets are joined back
    ("Perfume (Citronellol", "coumarin", "linalool etc) 0.30% w/w" -> one line), the "Total: 100%" line is left out."""
    if not isinstance(values, list):
        return []
    lines: list[str] = []
    current = ""
    for value in values:
        piece = " ".join(str(value or "").split())
        if not piece:
            continue
        current = f"{current}, {piece}" if current else piece
        if current.count("(") <= current.count(")") and current.count("[") <= current.count("]"):
            lines.append(current)
            current = ""
    if current:
        lines.append(current)
    seen: set[str] = set()
    result = []
    for line in lines:
        line = line.strip(" ,;")[:400]
        if line and not _TOTAL_RE.match(line) and line.lower() not in seen:
            seen.add(line.lower())
            result.append(line)
    return result[:limit]


def _clean_list(values: Any, limit: int = 40, size: int = 300) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: set[str] = set()
    result = []
    for v in values:
        text = " ".join(str(v or "").split())[:size]
        if text and text.lower() not in seen:
            seen.add(text.lower())
            result.append(text)
    return result[:limit]


def _str(value: Any, size: int = 255) -> Optional[str]:
    text = " ".join(str(value or "").split())[:size]
    return text if text and text.lower() not in ("null", "none", "n/a") else None


def _format_of(*hints: Optional[str]) -> Optional[str]:
    """One of FORMATS from the pack's answer, the listing's form or the title."""
    text = " ".join(h for h in hints if h).lower()
    if not text:
        return None
    for value in FORMATS:
        if hints[0] and hints[0].strip().lower() == value.lower():
            return value
    rules = [("LV", r"vapori[sz]er|\blv\b|refill"), ("Coil", r"\bcoils?\b"), ("Mat", r"\bmats?\b"), ("Card", r"\bcards?\b"),
             ("Aerosol", r"aerosol|spray can"), ("Cream", r"cream"), ("Lotion", r"lotion"), ("Roll-on", r"roll[- ]?on"),
             ("Patch / Band", r"patch|band|sticker"), ("Gel", r"\bgel\b"), ("Bait", r"\bbait"), ("Powder", r"powder|chalk"),
             ("Incense", r"incense|agarbatti|dhoop|stick"), ("Spray", r"spray"), ("Machine", r"machine")]
    for value, pattern in rules:
        if re.search(pattern, text):
            return value
    return None


_UNITS = [(r"milli ?lit(?:er|re)s?", "ml"), (r"kilo ?grams?", "kg"), (r"lit(?:er|re)s?", "L"), (r"grams?|gm", "g")]
_QUANTITY_RE = re.compile(r"\s(?:\d+(?:\.\d+)?\s?(?:ml|l|ltr|g|gm|kg|n|pcs|coils?|mats?|cards?|refills?)\b"
                          r"|(?:combo\s+)?pack\s+of\s+\d+|\(pack\s+of\s+\d+\)|x\s?\d+\b).*$", re.I)


def _tidy_quantity(text: Optional[str]) -> Optional[str]:
    """"200.0 Milliliters" -> "200 ml"."""
    if not text:
        return text
    text = re.sub(r"(\d+)\.0+\b", r"\1", text)
    for pattern, unit in _UNITS:
        text = re.sub(rf"(\d)\s*(?:{pattern})\b", rf"\1 {unit}", text, flags=re.I)
    return text


def _name_from_title(title: str) -> Optional[str]:
    """The product name part of a listing title: before the first "|" / ", " / " - ", without the pack size."""
    first = re.split(r"\s*\|\s*|,\s+|\s[-–]\s", title.strip(), maxsplit=1)[0]
    return _str(_QUANTITY_RE.sub("", first).strip(" ,-|")) or _str(first)


def _pest(text: str) -> str:
    return text.capitalize() if text.isupper() else text


def _active_string(actives: list[dict]) -> str:
    return ", ".join(f"{a['name']} {a['strength']}".strip() if a.get("strength") else a["name"] for a in actives)


# Insecticide actives: pyrethroids by their ending (also catches label misspellings such as "Transflutherin"),
# and the common non-pyrethroid actives and repellents by name.
_ACTIVE_RE = re.compile(
    r"\b\w*(?:thrin|therin)\b|\ba\.\s?i\.|\bactive ingredient\b|\b(?:fipronil|imidacloprid|indoxacarb|hydramethylnon"
    r"|dinotefuran|thiamethoxam|spinosad|propoxur|chlorpyrifos|boric acid|deet|diethyl\s*-?\s*toluamide|picaridin"
    r"|icaridin|ir3535)\b",
    re.I,
)
_STRENGTH_RE = re.compile(r"\s*[:\-]?\s*(\d[\d.,]*\s*\.?\s*%.*|\d[\d.,]*\s*(?:mg|g|ml)\b.*)$", re.I)


def split_actives(actives: list[dict], other: list[str]) -> tuple[list[dict], list[str]]:
    """Moves composition lines that are actives (the reader sometimes files them under other ingredients)
    into actives: "Transflutherin a.i. 0.88.% (w/w)" -> {"name": "Transflutherin", "strength": "0.88% (w/w)"}."""
    known = {a["name"].lower() for a in actives}
    rest = []
    for line in other:
        if not _ACTIVE_RE.search(line):
            rest.append(line)
            continue
        m = _STRENGTH_RE.search(line)
        name = line[: m.start()] if m else line
        name = re.sub(r"\(?\b(?:a\.\s?i\.|active ingredient)\)?", "", name, flags=re.I).strip(" ,:;-")
        strength = re.sub(r"(\d)\.\s*%", r"\1%", m.group(1)).strip() if m else None
        if name and name.lower() not in known:
            known.add(name.lower())
            actives.append({"name": name[:120], "strength": (strength or None) and strength[:60]})
    return actives, rest


_AI_RE = re.compile(r"\(?\b(?:a\.\s?i\.?|active ingredient)(?=[\s)]|$)\)?", re.I)


def build_draft(pack: dict, listing: Optional[dict], model: str, images_read: int) -> dict:
    listing = listing or {}
    actives = []
    for a in pack.get("actives") or []:
        name_ = _str(_AI_RE.sub(" ", str(a.get("name") or "")).strip(" ,:;-"), 120) if isinstance(a, dict) else None
        if name_:
            actives.append({"name": name_, "strength": _str(a.get("strength"), 60)})
    brand = _str(pack.get("brand")) or _str(listing.get("brand"))
    title = listing.get("title") or ""
    name = _str(pack.get("product_name")) or (_name_from_title(title) if title else None)
    if name and brand and not name.lower().startswith(brand.lower()) and len(name) < 60:
        name = f"{brand} {name}" if brand.lower() not in name.lower() else name
    pack_size = _str(listing.get("option"), 100)
    if not pack_size:
        pieces = [p for p in (_str(pack.get("net_quantity"), 60), _str(pack.get("pack_count"), 60)) if p]
        pack_size = " x ".join(pieces) if pieces else _str(listing.get("net_quantity"), 100)
    pack_size = _tidy_quantity(pack_size)
    claims = _clean_list(pack.get("claims"), 30)
    other = tidy_ingredients(pack.get("other_ingredients"), 30) or [i for i in listing.get("ingredients") or []
                                                              if not any(i.lower().startswith(a["name"].lower()) for a in actives)]
    actives, other = split_actives(actives, other)
    if not actives and listing.get("ingredients"):
        notes = ["The pack photos don't show the active strength; the listing's ingredient list is under other ingredients."]
    else:
        notes = []
    if pack.get("language_note"):
        notes.append(str(pack["language_note"])[:300])
    # The listing's M.R.P. is printed text on the page; the photo reader sometimes takes a unit price for it.
    mrp = listing.get("mrp") or (pack.get("mrp") if isinstance(pack.get("mrp"), (int, float)) else None)
    return {
        "brand": brand,
        "sub_brand": _str(pack.get("sub_brand")),
        "name": name,
        "format": _format_of(_str(pack.get("format")), listing.get("form"), title, name),
        "actives": actives,
        "active_ingredient": _active_string(actives),
        "other_ingredients": other,
        "claims": claims,
        "claim_footnotes": _clean_list(pack.get("claim_footnotes"), 10, 500),
        "listing_claims": listing.get("bullets") or [],
        "target_pests": [_pest(t) for t in _clean_list(pack.get("target_pests"), 20, 80)],
        "pack_size": pack_size,
        "net_quantity": _tidy_quantity(_str(pack.get("net_quantity"), 60) or _str(listing.get("net_quantity"), 100)),
        "price": listing.get("price") or mrp,
        "mrp": mrp,
        "currency": "INR",
        "manufacturer": _str(pack.get("manufacturer")) or _str(listing.get("manufacturer")),
        "marketed_by": _str(pack.get("marketed_by")),
        "registration_no": _str(pack.get("registration_no"), 120),
        "warnings": _clean_list(pack.get("warnings"), 6),
        "directions": _str(pack.get("directions"), 1000) or _str((listing.get("important") or {}).get("Directions"), 1000),
        "notes": notes,
        "read_by": {"model": model or None, "images_read": images_read},
    }


async def from_amazon(url: str) -> dict:
    url = (url or "").strip()
    if not re.match(r"https?://(www\.)?amazon\.[a-z.]+/", url, re.I) and not re.match(r"https?://(amzn\.(in|to|eu)|a\.co)/", url, re.I):
        raise ExtractionError("Paste an Amazon product link (amazon.in/... or amzn.in/...).")
    page = await fetch_page(url)
    listing = parse_amazon(page, url)
    if not listing.get("title"):
        raise ExtractionError("That page isn't an Amazon product page.")

    photos_task = asyncio.create_task(download_images(gallery_order(listing["images"][:MAX_GALLERY])))
    variants_task = asyncio.create_task(_variant_prices(listing["host"], listing["siblings"]))
    photos = await photos_task
    context = "\n".join(filter(None, [
        f"Title: {listing['title']}", f"Brand: {listing['brand']}" if listing.get("brand") else "",
        *(f"{k}: {v}" for k, v in list(listing["details"].items())[:12])]))
    try:
        pack, model = await read_pack([(d, m) for d, m, _ in photos], context)
        problem = None
    except ExtractionError as error:   # the listing alone still makes a draft
        pack, model, problem = {}, "", str(error)
    variants = await variants_task

    draft = build_draft(pack, listing, model, len(photos))
    if problem:
        draft["notes"].insert(0, f"{problem} The draft has the listing details only.")
    if not photos:
        draft["notes"].insert(0, "The listing's photos couldn't be downloaded, so only the listing text was used.")
    current = {"pack_size": draft["pack_size"] or "Standard", "price": listing.get("price"), "product_link": listing["url"],
               "asin": listing["asin"]}
    draft |= {
        "source": "amazon",
        "product_link": listing["url"],
        "asin": listing["asin"],
        "listing_title": listing["title"],
        "image_url": listing["images"][0] if listing["images"] else None,
        "images": listing["images"][:MAX_GALLERY],
        "variants": [current, *variants] if variants else [current],
        "listing_details": listing["details"],
    }
    return draft


async def from_photos(files: list[tuple[bytes, str]]) -> dict:
    """files: (bytes, mime) already checked."""
    if not files:
        raise ExtractionError("Add at least one photo of the pack.")
    pack, model = await read_pack(files)
    draft = build_draft(pack, None, model, len(files))
    urls = [await save_photo(data, mime) for data, mime in files]
    draft |= {"source": "photos", "product_link": None, "asin": None, "image_url": urls[0], "images": urls,
              "variants": None}
    if not any([draft["brand"], draft["name"], draft["actives"], draft["claims"]]):
        draft["notes"].insert(0, "Nothing readable was found on these photos. Try closer, sharper photos of the front and back.")
    return draft
