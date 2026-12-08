"""
Knowledge Hub: text from uploaded files, split into chunks, stored for full-text search, and
answers to questions grounded in the best-matching chunks (via app.services.llm).

  extract_text  file -> [(page, text)]   PDF pages, Excel sheets, Word, CSV, plain text
  index_document  extract + chunk + store; sets the document's status (runs in the background)
  search          chunks matching a question, best first
"""
import asyncio
import csv
import io
import os
import re
from typing import Optional

from app.db.connection import db
from app.services import embeddings, file_storage
from app.utils.logger import logger

ALLOWED_TYPES = {"pdf", "xlsx", "docx", "csv", "txt"}
MAX_BYTES = min(int(os.getenv("MAX_FILE_SIZE", "50000000")), 25 * 1024 * 1024)
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 150


# ── Text extraction (blocking; run in a thread) ─────────────────────────────

def _pdf(data: bytes) -> list[tuple[Optional[int], str]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]


def _xlsx(data: bytes) -> list[tuple[Optional[int], str]]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for i, sheet in enumerate(book.worksheets):
        lines = [f"Sheet: {sheet.title}"]
        for row in sheet.iter_rows(values_only=True):
            cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
            if cells:
                lines.append(" | ".join(cells))
        out.append((i + 1, "\n".join(lines)))
    book.close()
    return out


def _docx(data: bytes) -> list[tuple[Optional[int], str]]:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells if c.text.strip()))
    return [(None, "\n".join(parts))]


def _text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _csv(data: bytes) -> list[tuple[Optional[int], str]]:
    rows = csv.reader(io.StringIO(_text(data)))
    return [(None, "\n".join(" | ".join(c.strip() for c in r if c.strip()) for r in rows))]


def extract_text(data: bytes, file_type: str) -> list[tuple[Optional[int], str]]:
    if file_type == "pdf":
        return _pdf(data)
    if file_type == "xlsx":
        return _xlsx(data)
    if file_type == "docx":
        return _docx(data)
    if file_type == "csv":
        return _csv(data)
    return [(None, _text(data))]


# ── OCR for scanned PDF pages ───────────────────────────────────────────────
# A page whose text layer is (nearly) empty is a scan or a photo: it is rendered to an image and the Groq vision
# model writes out its text. One request per page, so at most KNOWLEDGE_OCR_MAX_PAGES pages a document.

OCR_MIN_CHARS = 20
OCR_SYSTEM = """You transcribe the text in a scanned document page.
Write out all the text on the page exactly as written, in reading order. Keep headings and paragraphs on their
own lines. Write table rows as cells separated by " | ". Do not translate, summarise, explain or add anything.
If the page has no text, reply with exactly: NO_TEXT"""


def ocr_max_pages() -> int:
    return max(0, int(os.getenv("KNOWLEDGE_OCR_MAX_PAGES", "30")))


def _render_pages(data: bytes, indexes: list[int]) -> list[str]:
    """The pages (0-based) as base64 JPEGs, about 1600 px on the long side: enough for small print."""
    import base64

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        out = []
        for i in indexes:
            page = pdf[i]
            width, height = page.get_size()
            image = page.render(scale=min(3.0, 1600 / max(width, height, 1))).to_pil().convert("RGB")
            page.close()
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=80)
            out.append(base64.b64encode(buffer.getvalue()).decode())
        return out
    finally:
        pdf.close()


OCR_RATE_WAIT_SECONDS = 30
OCR_RATE_TRIES = 4


async def _ocr_page(image: str) -> str:
    """One page's text. A page image is many tokens, so Groq's per-minute limit is hit easily: indexing runs in
    the background, so it waits and tries again instead of giving up on the page."""
    from app.services import groq_service as groq

    for attempt in range(OCR_RATE_TRIES):
        try:
            text = await groq.groq_service.chat(
                "Transcribe this page.", system=OCR_SYSTEM, model=groq.vision_model(), images=[image],
                temperature=0, max_tokens=4096, timeout_ms=120_000,
            )
            return "" if text.strip() == "NO_TEXT" else text
        except groq.GroqRateLimited:
            if attempt == OCR_RATE_TRIES - 1:
                raise
            logger.info(f"Knowledge OCR: Groq usage limit, waiting {OCR_RATE_WAIT_SECONDS}s")
            await asyncio.sleep(OCR_RATE_WAIT_SECONDS)
    return ""


async def read_pages(data: bytes, file_type: str) -> tuple[list[tuple[Optional[int], str]], Optional[str]]:
    """The file's text by page, scanned PDF pages read by OCR, and a note on pages that could not be read."""
    pages = await asyncio.to_thread(extract_text, data, file_type)
    if file_type != "pdf":
        return pages, None
    scanned = [i for i, (_, text) in enumerate(pages) if len(text.strip()) < OCR_MIN_CHARS]
    if not scanned:
        return pages, None

    from app.services import groq_service as groq

    if not groq.api_key():
        return pages, f"{len(scanned)} scanned page(s) not read: OCR needs GROQ_API_KEY"
    todo = scanned[: ocr_max_pages()]
    read = failed = 0
    for start in range(0, len(todo), 5):  # rendered a few at a time, so a long scan is not all in memory
        batch = todo[start : start + 5]
        images = await asyncio.to_thread(_render_pages, data, batch)
        for i, image in zip(batch, images):
            try:
                text = await _ocr_page(image)
            except Exception as error:  # noqa: BLE001
                failed += 1
                logger.warning(f"Knowledge OCR: page {i + 1} failed: {error}")
                continue
            if text.strip():
                pages[i] = (pages[i][0], text)
                read += 1
    logger.info(f"Knowledge OCR: {len(scanned)} scanned page(s), {read} read")

    notes = []
    if len(scanned) > len(todo):
        notes.append(f"OCR read only the first {len(todo)} of {len(scanned)} scanned pages")
    if failed:
        notes.append(f"OCR failed on {failed} page(s); press Re-index to try again")
    return pages, "; ".join(notes) or None


def chunk(pages: list[tuple[Optional[int], str]]) -> list[tuple[Optional[int], str]]:
    """Each page's text in pieces of about CHUNK_CHARS, overlapping a little, cut at sentence or line ends."""
    out: list[tuple[Optional[int], str]] = []
    for page, raw in pages:
        text = re.sub(r"[ \t]+", " ", raw.replace("\x00", "")).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        start = 0
        while start < len(text):
            end = min(len(text), start + CHUNK_CHARS)
            if end < len(text):
                cut = max(text.rfind(". ", start + CHUNK_CHARS // 2, end), text.rfind("\n", start + CHUNK_CHARS // 2, end))
                if cut > start:
                    end = cut + 1
            piece = text[start:end].strip()
            if len(piece) > 40:
                out.append((page, piece))
            if end >= len(text):
                break
            start = max(end - CHUNK_OVERLAP, start + 1)
    return out


# ── Indexing ────────────────────────────────────────────────────────────────

async def index_document(document_id: str, storage_path: str, file_type: str, data: Optional[bytes] = None) -> None:
    """
    Extracts, chunks and stores one document; never raises (the status says what happened). `data` is the file
    when the caller has it (an upload); otherwise it is read from storage.
    """
    name = storage_path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    try:
        if data is None:
            data = await file_storage.get(storage_path)
            if data is None:
                raise ValueError("the stored file is missing")
        pages, note = await read_pages(data, file_type)
        pieces = chunk(pages)
        if not pieces:
            raise ValueError(f"no readable text found{f' ({note})' if note else ''}")
        # For meaning search; None (embeddings unavailable) leaves the chunks findable by their words only.
        vectors = await embeddings.embed_passages([text for _, text in pieces]) or [None] * len(pieces)

        pool = db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM knowledge_chunks WHERE document_id = $1::uuid", document_id)
                await conn.executemany(
                    """INSERT INTO knowledge_chunks (document_id, idx, page, content, embedding)
                       VALUES ($1::uuid, $2, $3, $4, $5::vector)""",
                    [(document_id, i, page, text, embeddings.to_pg(vectors[i])) for i, (page, text) in enumerate(pieces)],
                )
                await conn.execute(
                    # On an indexed document, `error` is a note: pages OCR could not read.
                    """UPDATE knowledge_documents SET status = 'indexed', error = $5, pages = $2, chunks = $3,
                              chars = $4, indexed_at = NOW() WHERE id = $1::uuid""",
                    document_id, len(pages), len(pieces), sum(len(t) for _, t in pieces), note,
                )
        logger.info(f"Knowledge: indexed {name} ({len(pieces)} chunks)")
    except Exception as error:  # noqa: BLE001
        message = str(error) or error.__class__.__name__
        logger.warning(f"Knowledge: could not index {name}: {message}")
        try:
            await db.execute(
                "UPDATE knowledge_documents SET status = 'failed', error = $2 WHERE id = $1::uuid",
                [document_id, message[:500]],
            )
        except Exception:  # noqa: BLE001
            pass


# Indexing takes seconds to a few minutes; 'processing' this long means the server stopped mid-way.
# While a document is 'processing', indexed_at holds when a re-index started (NULL for a fresh upload), so
# "started" is COALESCE(indexed_at, created_at). Once indexed, indexed_at is when it finished.
STUCK_AFTER_MINUTES = 30
STARTED = "COALESCE(indexed_at, created_at)"


async def mark_reindexing(document_id: str) -> bool:
    """Sets the document back to 'processing' unless it is being indexed right now. False when it is."""
    row = await db.query_one(
        f"""UPDATE knowledge_documents SET status = 'processing', error = NULL, indexed_at = NOW()
             WHERE id::text = $1
               AND (status <> 'processing' OR {STARTED} < NOW() - interval '{STUCK_AFTER_MINUTES} minutes')
            RETURNING id""",
        [document_id],
    )
    return row is not None


async def reindex_interrupted() -> int:
    """
    On server start: documents left 'processing' (the server stopped mid-way) are indexed again from storage,
    one at a time. Ones started in the last two minutes are left alone: another server may be on them.
    """
    rows = await db.query_many(
        f"""SELECT id::text AS id, filename, file_type, storage_path FROM knowledge_documents
             WHERE status = 'processing' AND {STARTED} < NOW() - interval '2 minutes'
             ORDER BY created_at"""
    )
    done = 0
    for r in rows:
        # Claimed first (start time set to now), so another server starting at the same time skips it.
        claimed = await db.query_one(
            f"""UPDATE knowledge_documents SET indexed_at = NOW()
                 WHERE id::text = $1 AND status = 'processing' AND {STARTED} < NOW() - interval '2 minutes'
                RETURNING id""",
            [r["id"]],
        )
        if not claimed:
            continue
        logger.info(f"Knowledge: indexing {r['filename']} again (it was interrupted)")
        await index_document(r["id"], r["storage_path"], r["file_type"])
        done += 1
    return done


# ── The question to search with ─────────────────────────────────────────────
# "What about its side effects?" can't be searched as it is: the last few questions and answers of the chat are
# used to rewrite it as a question that stands alone, which is searched; the answer prompt also gets them.
# Every question is also put in English, because the documents and the embedding model are English
# ("keede ki dawai" finds nothing; "insecticide" does).

HISTORY_TURNS = 3
_CITATION = re.compile(r"\s*\[S\d+\]")

REWRITE_SYSTEM = """You turn a user's question into an English search question for a library of documents on
insects, pests, pest control and public health.
- Write it in English: translate Hindi, Hinglish or any other language.
- When a conversation is given, replace words like "it", "they", "this", "that one", "the second" with what they
  refer to in the conversation, so the question can be understood on its own.
- Keep the user's meaning; do not answer the question or add new topics.
- If the question is already English and stands alone, return it unchanged.
Reply with the question only, on one line."""


_MODEL_CITATION = re.compile(r"【\s*(S\d+)[^】]*】")


def tidy_citations(answer: str) -> str:
    """gpt-oss models sometimes cite as 【S1†L13-L16】; the page shows them as asked: [S1]."""
    return _MODEL_CITATION.sub(r"[\1]", answer)


def rewrite_model() -> str:
    """A small, fast model: the rewrite is one short sentence."""
    return os.getenv("KNOWLEDGE_REWRITE_MODEL") or "openai/gpt-oss-20b"


def history_text(turns: list[dict]) -> str:
    """Earlier questions and answers, oldest first; answers shortened and their [S#] citations removed (those
    numbers belonged to the excerpts of that answer, not to the ones given now)."""
    parts = []
    for t in turns:
        answer = _CITATION.sub("", str(t.get("answer") or "")).strip()
        if len(answer) > 700:
            answer = answer[:700].rsplit(" ", 1)[0] + " …"
        parts.append(f"User: {str(t.get('question') or '').strip()}\nAssistant: {answer}")
    return "\n\n".join(parts)


async def standalone_question(question: str, turns: list[dict]) -> str:
    """The question in English and standing alone (using the chat's earlier turns, when there are any)."""
    from app.services import groq_service as groq

    if not groq.api_key():
        return question
    conversation = f"Conversation:\n{history_text(turns)}\n\n" if turns else ""
    try:
        text = await groq.groq_service.chat(
            f"{conversation}Question: {question}\n\nSearch question:",
            system=REWRITE_SYSTEM, model=rewrite_model(), temperature=0, max_tokens=600, timeout_ms=30_000,
        )
        line = " ".join(text.split())
        for label in ("search question:", "standalone question:"):
            if line.lower().startswith(label):
                line = line[len(label):]
        line = line.strip().strip('"').strip()
        if 3 <= len(line) <= 600:
            return line
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Knowledge: could not rewrite the question ({error}); searching with it as asked")
    # Without the model, the previous question's words still point the search at the right documents.
    return f"{turns[-1].get('question') or ''} {question}".strip() if turns else question


# ── Search ──────────────────────────────────────────────────────────────────

# Two searches, merged: by words (Postgres full text, stemmed) and by meaning (pgvector, cosine distance between
# embeddings). Reciprocal rank fusion adds 1/(RRF_K + rank) from each list, so a chunk near the top of both
# wins. The best chunks are then picked with at most PER_DOCUMENT from one file (unless too few other files
# match), and the best few get the chunks just before and after them, so an excerpt doesn't stop mid-thought.

CANDIDATES = 20
RRF_K = 60
PER_DOCUMENT = 3
WITH_NEIGHBOURS = 3
CONTEXT_CHARS = 12_000  # excerpts sent to the model; keeps a question inside Groq's per-minute token limit
_CHUNK_COLUMNS = "c.id, c.document_id, c.idx, c.page, c.content, d.filename"


def fuse(keyword: list[dict], meaning: list[dict]) -> list[dict]:
    """The chunks of both lists by reciprocal rank fusion, best first."""
    scores: dict[int, float] = {}
    rows: dict[int, dict] = {}
    for ranked in (keyword, meaning):
        for rank, row in enumerate(ranked):
            scores[row["id"]] = scores.get(row["id"], 0.0) + 1.0 / (RRF_K + rank + 1)
            rows.setdefault(row["id"], row)
    return [rows[i] for i in sorted(scores, key=lambda i: -scores[i])]


def pick(ranked: list[dict], limit: int, per_document: int = PER_DOCUMENT) -> list[dict]:
    """The best `limit` chunks, at most `per_document` from one file; topped up past that when too few files match."""
    chosen, skipped, count = [], [], {}
    for row in ranked:
        doc = str(row["document_id"])
        if count.get(doc, 0) < per_document:
            chosen.append(row)
            count[doc] = count.get(doc, 0) + 1
        else:
            skipped.append(row)
        if len(chosen) == limit:
            return chosen
    return chosen + skipped[: limit - len(chosen)]


def with_neighbours(hits: list[dict], neighbours: dict[tuple[str, int], str], budget: int = CONTEXT_CHARS) -> list[dict]:
    """
    The hits within `budget` characters; the first WITH_NEIGHBOURS hits also get the chunk before and after
    them (when not a hit themselves and the budget allows). `neighbours` maps (document_id, idx) to content.
    """
    taken = {(str(h["document_id"]), h["idx"]) for h in hits}
    out, used = [], 0
    for n, hit in enumerate(hits):
        content = hit["content"]
        if used + len(content) > budget and out:
            break
        doc = str(hit["document_id"])
        if n < WITH_NEIGHBOURS:
            before = neighbours.get((doc, hit["idx"] - 1)) if (doc, hit["idx"] - 1) not in taken else None
            after = neighbours.get((doc, hit["idx"] + 1)) if (doc, hit["idx"] + 1) not in taken else None
            for extra, place in ((before, "before"), (after, "after")):
                if extra and used + len(content) + len(extra) <= budget:
                    content = f"{extra}\n…\n{content}" if place == "before" else f"{content}\n…\n{extra}"
        out.append({**hit, "content": content})
        used += len(content)
    return out


async def _by_words(question: str, only: str, params: list) -> list[dict]:
    return await db.query_many(
        f"""WITH q AS (
              SELECT to_tsquery('english', string_agg(quote_literal(lexeme) || ':*', ' | ')) AS query
                FROM unnest(tsvector_to_array(to_tsvector('english', $1))) AS lexeme
            )
            SELECT {_CHUNK_COLUMNS}
              FROM knowledge_chunks c
              JOIN knowledge_documents d ON d.id = c.document_id AND d.status = 'indexed'
              CROSS JOIN q
             WHERE q.query IS NOT NULL AND c.tsv @@ q.query {only}
             ORDER BY ts_rank_cd(c.tsv, q.query) DESC
             LIMIT {CANDIDATES}""",
        [question, *params],
    )


async def _by_meaning(question: str, only: str, params: list) -> list[dict]:
    vector = await embeddings.embed_query(question)
    if vector is None:
        return []
    return await db.query_many(
        f"""SELECT {_CHUNK_COLUMNS}
              FROM knowledge_chunks c
              JOIN knowledge_documents d ON d.id = c.document_id AND d.status = 'indexed'
             WHERE c.embedding IS NOT NULL {only}
             ORDER BY c.embedding <=> $1::vector
             LIMIT {CANDIDATES}""",
        [embeddings.to_pg(vector), *params],
    )


async def search(question: str, limit: int = 8, document_ids: Optional[list[str]] = None) -> list[dict]:
    """The chunks that best answer the question, best first, each with a little context around it."""
    params: list = [document_ids] if document_ids else []
    only = "AND c.document_id::text = ANY($2::text[])" if document_ids else ""
    keyword, meaning = await asyncio.gather(_by_words(question, only, params), _by_meaning(question, only, params))
    hits = pick(fuse(keyword, meaning), limit)
    if not hits:
        return []
    wanted = [(str(h["document_id"]), h["idx"] + d) for h in hits[:WITH_NEIGHBOURS] for d in (-1, 1)]
    rows = await db.query_many(
        """SELECT c.document_id::text AS document_id, c.idx, c.content
             FROM knowledge_chunks c
             JOIN unnest($1::text[], $2::int[]) AS w(document_id, idx)
               ON c.document_id::text = w.document_id AND c.idx = w.idx""",
        [[w[0] for w in wanted], [w[1] for w in wanted]],
    )
    return with_neighbours(hits, {(r["document_id"], r["idx"]): r["content"] for r in rows})


# ── Embedding chunks indexed before meaning search ──────────────────────────

async def embed_missing(everything: bool = False) -> int:
    """Embeds chunks that have no embedding (all chunks with `everything`). Prints progress; returns the count."""
    rows = await db.query_many(
        f"SELECT id, content FROM knowledge_chunks {'' if everything else 'WHERE embedding IS NULL'} ORDER BY id"
    )
    if not rows:
        print("Every chunk already has an embedding.")
        return 0
    done = 0
    for start in range(0, len(rows), 64):
        batch = rows[start : start + 64]
        vectors = await embeddings.embed_passages([r["content"] for r in batch])
        if vectors is None:
            print("Embeddings are unavailable (is fastembed installed?); stopped.")
            break
        await db.execute(
            """UPDATE knowledge_chunks c SET embedding = v.embedding::vector
                 FROM unnest($1::bigint[], $2::text[]) AS v(id, embedding) WHERE c.id = v.id""",
            [[r["id"] for r in batch], [embeddings.to_pg(v) for v in vectors]],
        )
        done += len(batch)
        print(f"  {done}/{len(rows)} chunks embedded")
    return done
