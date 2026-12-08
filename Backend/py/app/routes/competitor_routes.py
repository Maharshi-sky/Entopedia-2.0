"""
Competitor Intelligence: competitor profiles, the product library and Q&A across patents, papers and products.
/api/competitor (also /api/competitors)

Product Library: products are added by hand, from an Amazon link or from pack photos (app/competitor/extraction.py:
the page reviews the draft before saving), or in bulk from a spreadsheet of Amazon links (app/competitor/importer.py).
"""
import re

from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response

from app.competitor import companies, extraction, importer
from app.db.connection import db
from app.middleware.auth import AuthUser, get_current_user
from app.services import llm
from app.services.activity import log_ai_query
from app.services.product_pests import with_inferred
from app.utils.logger import logger
from app.utils.range import clamp_int

router = APIRouter(dependencies=[Depends(get_current_user)])

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def unique_variant_labels(variants):
    """Give every variant of a product its own pack-size label.

    Some products list two Amazon listings with the same pack size (e.g. two "Pack of 2" at different
    prices). The Product Library picks a variant by its label, so a repeated label hides the second one.
    Repeats get the price added ("Pack of 2 · ₹507"), or a number when there is no price ("45ml x 3 (2)").
    """
    if not isinstance(variants, list):
        return variants
    counts: dict[str, int] = {}
    for v in variants:
        if isinstance(v, dict):
            label = str(v.get("pack_size") or "Standard")
            counts[label] = counts.get(label, 0) + 1
    seen: set[str] = set()
    out = []
    for v in variants:
        if not isinstance(v, dict):
            out.append(v)
            continue
        label = str(v.get("pack_size") or "Standard")
        if counts.get(label, 0) > 1:
            price = v.get("price")
            if isinstance(price, (int, float)) and not isinstance(price, bool):
                label = f"{label} · ₹{price:g}"
        n, base = 2, label
        while label in seen:
            label = f"{base} ({n})"
            n += 1
        seen.add(label)
        out.append({**v, "pack_size": label})
    return out


# ── Product library ──────────────────────────────────────────────────────────

def _product_out(row: dict) -> dict:
    row["variants"] = unique_variant_labels(row.get("variants"))
    for key in ("price", "mrp"):
        if row.get(key) is not None:
            row[key] = float(row[key])
    return row


@router.get("/products")
async def list_products(brand: str | None = None, format: str | None = None, active_id: str | None = None):
    try:
        query = "SELECT * FROM competitor_products WHERE 1=1"
        params: list = []
        if brand:
            params.append(brand)
            query += f" AND brand ILIKE ${len(params)}"
        if format:
            params.append(format)
            query += f" AND format ILIKE ${len(params)}"
        if active_id:
            params.append(active_id)
            query += f" AND active_ingredient ILIKE ${len(params)}"
        query += " ORDER BY created_at DESC"
        products = await db.query_many(query, params)
    except Exception as error:  # noqa: BLE001
        logger.error(f"Error fetching competitor products: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch competitor products")
    parents: dict[tuple, str | None] = {}
    for p in products:
        _product_out(p)
        if not p.get("parent_company"):  # added before the field existed: worked out, not stored
            key = (p.get("brand"), p.get("marketed_by"))
            if key not in parents:
                parents[key] = await companies.parent_company(*key)
            p["parent_company"] = parents[key]
    return products


def _strings(value, limit: int, size: int) -> list[str]:
    items = value if isinstance(value, list) else [value] if value else []
    return [s for s in (" ".join(str(v or "").split())[:size] for v in items) if s][:limit]


def _number(value, field: str):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{field} must be a number")
    if number < 0:
        raise HTTPException(status_code=400, detail=f"{field} can't be negative")
    return number


def _image_ref(value) -> str | None:
    """An image the library may show: a web address or one of our stored product photos."""
    text = str(value or "").strip()[:1000]
    if text.startswith("/api/product-photo/") and extraction.photo_name(text.rsplit("/", 1)[-1]):
        return text
    return text if re.match(r"https://", text) else None


def _variants(value) -> list[dict] | None:
    if not isinstance(value, list):
        return None
    variants = []
    for v in value[:20]:
        if not isinstance(v, dict):
            continue
        price = _number(v.get("price"), "variant price")
        link = str(v.get("product_link") or "").strip()[:1000] or None
        variants.append({"pack_size": " ".join(str(v.get("pack_size") or "Standard").split())[:100],
                         "price": price or 0, "product_link": link if link and link.startswith("http") else None})
    return variants or None


async def _same_listing(asin: str | None) -> dict | None:
    """A library product already pointing at this Amazon listing (as its link or one of its pack sizes)."""
    if not asin:
        return None
    pattern = f"/{re.escape(asin)}([/?#]|$)"
    return await db.query_one(
        """SELECT id, brand, name FROM competitor_products
            WHERE asin = $2 OR product_link ~* $1
               OR EXISTS (SELECT 1 FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(variants) = 'array' THEN variants ELSE '[]'::jsonb END) v
                           WHERE v->>'product_link' ~* $1)
            LIMIT 1""",
        [pattern, asin.upper()],
    )


def _product_fields(body: dict) -> dict:
    """The product fields the user can set (adding or editing), checked."""
    brand = str(body.get("brand") or "").strip()
    name = str(body.get("name") or "").strip()
    if not brand or not name:
        raise HTTPException(status_code=400, detail="Brand and product name are required")
    actives = [{"name": str(a.get("name"))[:120], "strength": (str(a.get("strength"))[:60] if a.get("strength") else None)}
               for a in body.get("actives") or [] if isinstance(a, dict) and a.get("name")][:10]
    link = str(body.get("product_link") or "").strip()[:1000] or None
    return {
        "brand": brand[:255], "name": name[:255], "sub_brand": str(body.get("sub_brand") or "")[:255] or None,
        "parent_company": " ".join(str(body.get("parent_company") or "").split())[:255] or None,
        "active_ingredient": str(body.get("active_ingredient") or "")[:500], "actives": actives,
        "format": str(body.get("format") or "LV")[:100],
        "price": _number(body.get("price"), "price") or 0, "mrp": _number(body.get("mrp"), "M.R.P."),
        "currency": str(body.get("currency") or "INR")[:3],
        "claims": _strings(body.get("claims"), 50, 500), "listing_claims": _strings(body.get("listing_claims"), 20, 500),
        "claim_footnotes": _strings(body.get("claim_footnotes"), 10, 500),
        "other_ingredients": extraction.tidy_ingredients(body.get("other_ingredients")),
        # none given: read them from the name, so Pest Vision can suggest the product
        "target_pests": with_inferred(_strings(body.get("target_pests"), 20, 80), name),
        "image_url": _image_ref(body.get("image_url")),
        "images": [i for i in (_image_ref(x) for x in (body.get("images") or [])[:15]) if i],
        "pack_size": str(body.get("pack_size") or "")[:100], "net_quantity": str(body.get("net_quantity") or "")[:100] or None,
        "product_link": link if link and link.startswith("http") else None,
        "asin": (str(body.get("asin"))[:10].upper() if body.get("asin") else None),
        "variants": _variants(body.get("variants")),
        "manufacturer": str(body.get("manufacturer") or "")[:255] or None,
        "marketed_by": str(body.get("marketed_by") or "")[:255] or None,
        "registration_no": str(body.get("registration_no") or "")[:120] or None,
        "warnings": _strings(body.get("warnings"), 6, 300), "directions": str(body.get("directions") or "")[:1000] or None,
    }


async def _fields_with_parent(body: dict) -> dict:
    """The product fields; a parent company left empty is worked out (the brand itself when it is its own company)."""
    fields = _product_fields(body)
    if not fields["parent_company"]:
        fields["parent_company"] = await companies.parent_company(fields["brand"], fields["marketed_by"])
    return fields


async def _insert_product(body: dict, user: AuthUser) -> dict:
    competitor_id = body.get("competitor_id")
    fields = {
        **await _fields_with_parent(body),
        "competitor_id": competitor_id if isinstance(competitor_id, str) and UUID_RE.match(competitor_id) else None,
        "source": body.get("source") if body.get("source") in ("amazon", "photos", "manual") else "manual",
        "read_by": body.get("read_by") if isinstance(body.get("read_by"), dict) else None,
        "created_by": user.id,
    }
    columns = list(fields)
    row = await db.query_one(
        f"""INSERT INTO competitor_products ({', '.join(columns)}, created_at, updated_at)
            VALUES ({', '.join(f'${i}' for i in range(1, len(columns) + 1))}, NOW(), NOW()) RETURNING *""",
        list(fields.values()),
    )
    return _product_out(row)


@router.post("/products", status_code=201)
async def create_product(body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    return await _insert_product(body, user)


@router.put("/products/{product_id}")
async def update_product(product_id: str, body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    """Edits a product; how it was added (source, read_by) and when stay as they were."""
    if not UUID_RE.match(product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    fields = {**await _fields_with_parent(body), "updated_by": user.id}
    sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(fields, 2))
    row = await db.query_one(
        f"UPDATE competitor_products SET {sets}, updated_at = NOW() WHERE id = $1 RETURNING *",
        [product_id, *fields.values()],
    )
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return _product_out(row)


@router.delete("/products/{product_id}")
async def delete_product(product_id: str):
    """Removes a product from the library, with the pack photos uploaded for it (when no other product uses them)."""
    if not UUID_RE.match(product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    product = await db.query_one("DELETE FROM competitor_products WHERE id = $1 RETURNING image_url, images", [product_id])
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    for ref in {product.get("image_url"), *(product.get("images") or [])}:
        if isinstance(ref, str) and ref.startswith("/api/product-photo/"):
            used = await db.query_one(
                "SELECT 1 FROM competitor_products WHERE image_url = $1 OR $1 = ANY(images) LIMIT 1", [ref])
            if not used:
                try:
                    await extraction.delete_photo(ref.rsplit("/", 1)[-1])
                except Exception as error:  # noqa: BLE001 -- the product is gone either way
                    logger.warning(f"Product photo {ref} could not be removed: {error}")
    return {"deleted": True, "id": product_id}


def _extraction_failed(error: Exception) -> HTTPException:
    if isinstance(error, extraction.ExtractionError):
        return HTTPException(status_code=422, detail=str(error))
    logger.error(f"Product extraction failed: {error!r}")
    return HTTPException(status_code=502, detail="The product couldn't be read right now. Try again in a minute.")


def _exists_reason(existing: dict) -> str:
    return f"Already in the library: {existing.get('brand')} · {existing.get('name')}"


@router.post("/products/extract-url")
async def extract_from_link(body: dict = Body(...)):
    """A product draft from an Amazon listing: the page's details and prices, and its photos read by the AI."""
    url = str(body.get("url") or "").strip()[:2000]
    try:
        draft = await extraction.from_amazon(url)
        draft["parent_company"] = await companies.parent_company(draft.get("brand"), draft.get("marketed_by"))
    except Exception as error:  # noqa: BLE001
        raise _extraction_failed(error)
    existing = await _same_listing(draft.get("asin"))
    draft["duplicate"] = {"id": existing["id"], "brand": existing.get("brand"), "name": existing.get("name")} if existing else None
    return draft


@router.get("/products/import-template")
async def import_template():
    """The bulk import spreadsheet: one Amazon product link per row under the "url" heading."""
    return Response(
        importer.template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="product-import-template.xlsx"'},
    )


@router.post("/products/import-file")
async def import_file(file: UploadFile = File(...)):
    """The Amazon links in a filled-in import template (.xlsx or .csv), each marked ready, already in the library,
    a repeat of an earlier row, or not an Amazon link. Nothing is saved yet: the page imports the ready rows one
    at a time with /products/import-url."""
    data = await file.read(importer.MAX_FILE_BYTES + 1)
    try:
        links = importer.read_links(file.filename or "", data)
    except importer.ImportFileError as error:
        raise HTTPException(status_code=400, detail=str(error))
    for link in links:
        if link["status"] == "ready":
            existing = await _same_listing(extraction.amazon_asin(link["url"]))
            if existing:
                link.update(status="exists", reason=_exists_reason(existing), existing_id=existing["id"])
    return {"filename": file.filename, "links": links}


@router.post("/products/import-url")
async def import_from_link(body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    """Reads one Amazon listing (as /products/extract-url) and saves it straight to the library.
    {"status": "added", "product"} or {"status": "exists", "reason"} when the listing is already there."""
    url = str(body.get("url") or "").strip()[:2000]
    existing = await _same_listing(extraction.amazon_asin(url))
    if existing:
        return {"status": "exists", "reason": _exists_reason(existing)}
    try:
        draft = await extraction.from_amazon(url)
        draft["parent_company"] = await companies.parent_company(draft.get("brand"), draft.get("marketed_by"))
    except Exception as error:  # noqa: BLE001
        raise _extraction_failed(error)
    # The short link's ASIN is only known once the page is read.
    existing = await _same_listing(draft.get("asin"))
    if existing:
        return {"status": "exists", "reason": _exists_reason(existing)}
    if not draft.get("brand") or not draft.get("name"):
        raise HTTPException(status_code=422, detail="The listing didn't show the brand or product name; add it with "
                                                    "From Amazon link to fill them in.")
    product = await _insert_product({**draft, "source": "amazon"}, user)
    return {"status": "added", "product": product}


@router.post("/products/extract-images")
async def extract_from_photos(files: list[UploadFile] = File(...)):
    """A product draft from photos of the pack (front, back, sides), read by the AI. The photos are kept for the card."""
    if len(files) > extraction.MAX_UPLOADS:
        raise HTTPException(status_code=400, detail=f"Up to {extraction.MAX_UPLOADS} photos at a time")
    photos = []
    for file in files:
        data = await file.read(extraction.MAX_UPLOAD_BYTES + 1)
        if len(data) > extraction.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"{file.filename}: photos can be up to 10 MB")
        mime = extraction.image_type(data)
        if not mime or mime == "image/heic":
            raise HTTPException(status_code=400, detail=f"{file.filename}: use JPEG, PNG or WebP photos")
        photos.append((data, mime))
    try:
        draft = await extraction.from_photos(photos)
        draft["parent_company"] = await companies.parent_company(draft.get("brand"), draft.get("marketed_by"))
        return draft
    except Exception as error:  # noqa: BLE001
        raise _extraction_failed(error)


@router.get("/products/photos/{name}")
async def product_photo(name: str):
    try:
        photo = await extraction.read_photo(name)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Product photo {name}: {error}")
        photo = None
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")
    data, mime = photo
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff"})


# ── Competitors ──────────────────────────────────────────────────────────────

_OWNS = """(bo.competitor_id = c.id OR cp.competitor_id = c.id OR cp.brand ILIKE '%' || c.name || '%')"""


@router.get("")
@router.get("/")
async def list_competitors(search: str | None = None, limit: int | str | None = 20, offset: int | str | None = 0):
    limit_v, offset_v = clamp_int(limit, 20, 1, 500), clamp_int(offset, 0, 0, 100_000)
    try:
        query = f"""
            SELECT c.*,
              (SELECT COUNT(DISTINCT cp.id)::int FROM competitor_products cp
                 LEFT JOIN brand_owners bo ON bo.brand = cp.brand WHERE {_OWNS}) AS sku_count,
              (SELECT COUNT(DISTINCT cp.id)::int FROM competitor_products cp
                 LEFT JOIN brand_owners bo ON bo.brand = cp.brand
                WHERE {_OWNS} AND cp.created_at >= NOW() - INTERVAL '90 days') AS launch_count,
              (SELECT COUNT(*)::int FROM patents p WHERE p.filer ILIKE '%' || c.name || '%') AS patent_count,
              (SELECT COUNT(*)::int FROM patents p
                WHERE p.filer ILIKE '%' || c.name || '%' AND p.filing_date > NOW() - INTERVAL '18 months') AS active_filing_count,
              (SELECT COUNT(DISTINCT cp.format)::int FROM competitor_products cp
                 LEFT JOIN brand_owners bo ON bo.brand = cp.brand WHERE {_OWNS}) AS format_count
            FROM competitors c
        """
        params: list = []
        if search:
            params.append(f"%{search}%")
            query += f" WHERE c.name ILIKE ${len(params)}"
        query += f" ORDER BY c.threat_score DESC NULLS LAST LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        competitors = await db.query_many(query, [*params, limit_v, offset_v])
        total = await db.query_one(
            "SELECT COUNT(*)::int AS count FROM competitors" + (" WHERE name ILIKE $1" if search else ""),
            [f"%{search}%"] if search else [],
        )
        return {"data": competitors, "pagination": {"limit": limit_v, "offset": offset_v, "total": total["count"] if total else 0}}
    except Exception as error:  # noqa: BLE001
        logger.error(f"Competitor list error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch competitors")


# ── Competitor Intelligence Q&A ──────────────────────────────────────────────

QA_SYSTEM = """You are the competitor intelligence analyst of Entopedia, a household pest-control intelligence platform.
Answer ONLY from the records given. Each record starts with a label such as [P1] (patent), [R1] (research paper)
or [K1] (product). Cite every fact with its label, e.g. "... filed in 2023 [P2]".
If the records do not answer the question, say so plainly instead of guessing. Keep facts (from the records)
apart from your own conclusions, and mark conclusions as such. Be concise."""

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,}")
_STOP = {"the", "and", "for", "with", "what", "which", "are", "who", "how", "does", "did", "has", "have", "their",
         "about", "from", "that", "this", "there", "into", "any", "all", "most", "recent", "recently", "latest", "new",
         "happened", "tell", "show", "give", "list", "can", "you", "was", "were", "been", "its", "our", "they",
         # words that name the record type rather than its subject
         "patent", "patents", "paper", "papers", "product", "products", "company", "companies", "competitor",
         "competitors", "file", "files", "filed", "filing", "filings", "news", "story", "stories", "record", "records"}


def question_terms(question: str, limit: int = 8) -> list[str]:
    """The distinctive words of a question, for finding records that mention them."""
    return list(dict.fromkeys(w.lower() for w in _WORD.findall(question) if w.lower() not in _STOP))[:limit]


def _text_of(row: dict, fields: list[str]) -> str:
    return " ".join(" ".join(map(str, v)) if isinstance(v, list) else str(v or "") for v in (row.get(f) for f in fields)).lower()


def rank_by_terms(rows: list[dict], terms: list[str], fields: list[str], limit: int) -> list[dict]:
    """The `limit` rows mentioning the most distinct terms (stable, so the incoming order breaks ties)."""
    def score(row: dict) -> int:
        text = _text_of(row, fields)
        return sum(term[:-1] in text if len(term) > 4 and term.endswith("s") else term in text for term in terms)

    return sorted(rows, key=score, reverse=True)[:limit]


async def _best(table: str, fields: dict[str, str], terms: list[str], where: str, order: str, limit: int) -> list[dict]:
    """The rows that mention the most of the question's words (newest first among equals). `fields` maps each field
    to its SQL text (arrays joined)."""
    base = f"SELECT * FROM {table} WHERE {where}"
    if not terms:
        return await db.query_many(f"{base} ORDER BY {order} LIMIT {limit}")
    text = " || ' ' || ".join(f"COALESCE({sql}, '')" for sql in fields.values())
    candidates = await db.query_many(
        f"{base} AND ({text}) ILIKE ANY($1::text[]) ORDER BY {order} LIMIT 400", [[f"%{t}%" for t in terms]])
    return rank_by_terms(candidates, terms, list(fields), limit)


def _day(value) -> str:
    return str(value)[:10] if value else "-"


async def _qa_records(question: str) -> list[dict]:
    """Patents, papers and products sharing the most words with the question."""
    terms = question_terms(question)
    records: list[dict] = []
    patent_fields = {"title": "title", "filer": "filer", "abstract": "abstract", "ai_summary": "ai_summary",
                     "active_ingredients": "array_to_string(active_ingredients, ' ')", "format": "format"}
    for p in await _best("patents", patent_fields, terms, "TRUE", "filing_date DESC NULLS LAST", 15):
        records.append({"kind": "patent", "title": f"{p.get('patent_number')} {p.get('title')}", "text":
                        f"{p.get('patent_number')}: {p.get('title')} — filer {p.get('filer')}, filed {_day(p.get('filing_date'))}, "
                        f"actives {', '.join(p.get('active_ingredients') or []) or '-'}, format {p.get('format') or '-'}. "
                        f"{(p.get('ai_summary') or p.get('abstract') or '')[:300]}"})
    paper_fields = {"title": "title", "summary": "summary", "abstract": "abstract",
                    "actives": "array_to_string(actives, ' ')", "pests": "array_to_string(pests, ' ')"}
    for r in await _best("research_papers", paper_fields, terms, "COALESCE(relevance, 0) >= 50",
                         "published_date DESC NULLS LAST", 8):
        records.append({"kind": "paper", "title": r.get("title"), "text":
                        f"{r.get('title')} ({r.get('journal') or '-'}, {r.get('year') or '-'}). {r.get('summary') or (r.get('abstract') or '')[:300]}"})
    product_fields = {"brand": "brand", "name": "name", "active_ingredient": "active_ingredient", "format": "format",
                      "claims": "array_to_string(claims, ' ')"}
    for k in await _best("competitor_products", product_fields, terms, "TRUE", "created_at DESC", 10):
        records.append({"kind": "product", "title": f"{k.get('brand')} {k.get('name')}", "text":
                        f"{k.get('brand')} {k.get('name')} — {k.get('format') or '-'}, active {k.get('active_ingredient') or '-'}, "
                        f"₹{k.get('price') or '-'}; claims: {'; '.join((k.get('claims') or [])[:4])}"})
    return records


@router.post("/q-and-a")
async def competitor_qa(body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    question = str(body.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    records = await _qa_records(question[:1000])
    if not records:
        return {"question": question, "answer": "There are no patents, papers or products in Entopedia yet to answer from.",
                "sources": [], "confidence": "low"}
    prefix = {"patent": "P", "paper": "R", "product": "K"}
    counters: dict[str, int] = {}
    sources, lines = [], []
    for r in records:
        counters[r["kind"]] = counters.get(r["kind"], 0) + 1
        ref = f"{prefix[r['kind']]}{counters[r['kind']]}"
        sources.append({"ref": ref, "type": r["kind"], "title": r["title"]})
        lines.append(f"[{ref}] {r['text']}")
    try:
        result = await llm.complete("Records:\n" + "\n".join(lines) + f"\n\nQuestion: {question}", system=QA_SYSTEM, max_tokens=900)
    except llm.LLMUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error))
    except Exception as error:  # noqa: BLE001
        logger.error(f"Competitor Q&A failed: {error}")
        raise HTTPException(status_code=502, detail="The AI didn't answer; try again in a minute")
    # Some models cite with full-width brackets (【K1】): written as [K1], as the page and the prompt expect.
    answer = result.text.replace("【", "[").replace("】", "]")
    cited = [s for s in sources if f"[{s['ref']}]" in answer]
    confidence = "high" if len(cited) >= 2 else "medium" if cited else "low"
    await log_ai_query(user.id, ["competitor-intelligence"], f"[Competitor Q&A] {question}", answer,
                       confidence=confidence, tokens_used=result.tokens, sources=cited)
    return {"question": question, "answer": answer, "sources": cited, "confidence": confidence, "model": result.model}


@router.get("/{competitor_id}/summary")
async def competitor_summary(competitor_id: str):
    if not UUID_RE.match(competitor_id):
        raise HTTPException(status_code=404, detail="Competitor not found")
    try:
        competitor = await db.query_one("SELECT * FROM competitors WHERE id = $1", [competitor_id])
        if not competitor:
            raise HTTPException(status_code=404, detail="Competitor not found")
        owns = "(bo.competitor_id = $1 OR cp.competitor_id = $1 OR cp.brand ILIKE '%' || $2 || '%')"
        breakdowns = await db.query_many(
            f"""SELECT cp.brand, cp.format, COUNT(DISTINCT cp.id)::int AS skus
                  FROM competitor_products cp LEFT JOIN brand_owners bo ON bo.brand = cp.brand
                 WHERE {owns} GROUP BY cp.brand, cp.format ORDER BY skus DESC""",
            [competitor_id, competitor["name"]],
        )
        format_totals: dict[str, int] = {}
        for row in breakdowns:
            format_totals[row["format"]] = format_totals.get(row["format"], 0) + row["skus"]
        patents = await db.query_many(
            "SELECT id, title, publication_number, filing_date FROM patents WHERE filer ILIKE $1 ORDER BY filing_date DESC LIMIT 10",
            [f"%{competitor['name']}%"],
        )
        launches = await db.query_one(
            f"""SELECT COUNT(DISTINCT cp.id)::int AS count FROM competitor_products cp
                  LEFT JOIN brand_owners bo ON bo.brand = cp.brand
                 WHERE {owns} AND cp.created_at >= NOW() - INTERVAL '90 days'""",
            [competitor_id, competitor["name"]],
        )
        return {
            "competitor_id": competitor["id"], "name": competitor["name"], "total_skus": sum(format_totals.values()),
            "launches_90d": launches["count"] if launches else 0, "format_split": format_totals,
            "brand_breakdown": breakdowns, "patents_count": len(patents), "recent_patents": patents,
        }
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001
        logger.error(f"Competitor summary error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch competitor summary")


@router.get("/{competitor_id}")
async def competitor_detail(competitor_id: str):
    if not UUID_RE.match(competitor_id):
        raise HTTPException(status_code=404, detail="Competitor not found")
    try:
        competitor = await db.query_one("SELECT * FROM competitors WHERE id = $1", [competitor_id])
        if not competitor:
            raise HTTPException(status_code=404, detail="Competitor not found")
        products = await db.query_many(
            """SELECT DISTINCT name FROM competitor_products cp LEFT JOIN brand_owners bo ON bo.brand = cp.brand
                WHERE bo.competitor_id = $1 OR cp.competitor_id = $1 OR cp.brand ILIKE '%' || $2 || '%'""",
            [competitor["id"], competitor["name"]],
        )
        patents = await db.query_many(
            "SELECT * FROM patents WHERE filer ILIKE $1 ORDER BY filing_date DESC LIMIT 50", [f"%{competitor['name']}%"])
        registrations = await db.query_one(
            """SELECT COUNT(*)::int AS count FROM regulations
                WHERE active_ingredient IN (SELECT DISTINCT active_ingredient FROM competitor_products
                                             WHERE brand ILIKE '%' || $1 || '%')""",
            [competitor["name"]],
        )
        return {**competitor, "products": sorted(p["name"] for p in products if p["name"]), "patents": len(patents),
                "recent_filings": patents[:5], "registrations": registrations["count"] if registrations else 0}
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001
        logger.error(f"Competitor detail error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch competitor")
