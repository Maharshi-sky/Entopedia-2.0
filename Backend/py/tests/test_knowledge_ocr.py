"""Knowledge Hub OCR: scanned PDF pages (no text layer) are rendered and read by the vision model."""
import io

import pypdfium2 as pdfium
import pytest

from app.services import groq_service, knowledge


def blank_pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(595, 842)
    buffer = io.BytesIO()
    pdf.save(buffer)
    pdf.close()
    return buffer.getvalue()


@pytest.fixture
def groq_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")


async def test_scanned_pages_are_read(monkeypatch, groq_key):
    seen = []

    async def fake_chat(prompt, **kwargs):
        seen.append(kwargs["images"][0])
        return f"Mosquito larvae survey page {len(seen)}"

    monkeypatch.setattr(groq_service.groq_service, "chat", fake_chat)
    pages, note = await knowledge.read_pages(blank_pdf(2), "pdf")
    assert pages == [(1, "Mosquito larvae survey page 1"), (2, "Mosquito larvae survey page 2")]
    assert note is None
    assert all(len(img) > 100 for img in seen)  # base64 JPEGs were sent


async def test_page_limit_and_failures_are_noted(monkeypatch, groq_key):
    monkeypatch.setenv("KNOWLEDGE_OCR_MAX_PAGES", "2")
    calls = []

    async def fake_chat(prompt, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("Groq HTTP 500")
        return "NO_TEXT" if len(calls) == 3 else "Termite damage report"

    monkeypatch.setattr(groq_service.groq_service, "chat", fake_chat)
    pages, note = await knowledge.read_pages(blank_pdf(3), "pdf")
    assert len(calls) == 2
    assert pages[0] == (1, "Termite damage report") and pages[1][1] == ""
    assert "first 2 of 3" in note and "failed on 1" in note


async def test_usage_limit_waits_and_tries_again(monkeypatch, groq_key):
    calls, waits = [], []

    async def limited_once(prompt, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise groq_service.GroqRateLimited("limit")
        return "Cockroach bait trial"

    async def no_wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(groq_service.groq_service, "chat", limited_once)
    monkeypatch.setattr(knowledge.asyncio, "sleep", no_wait)
    pages, note = await knowledge.read_pages(blank_pdf(1), "pdf")
    assert pages[0][1] == "Cockroach bait trial" and note is None
    assert waits == [knowledge.OCR_RATE_WAIT_SECONDS]


async def test_no_key_skips_ocr(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "")
    pages, note = await knowledge.read_pages(blank_pdf(1), "pdf")
    assert pages[0][1] == "" and "GROQ_API_KEY" in note


async def test_text_files_are_not_ocrd(monkeypatch, groq_key):
    async def boom(*args, **kwargs):
        raise AssertionError("no OCR for text files")

    monkeypatch.setattr(groq_service.groq_service, "chat", boom)
    pages, note = await knowledge.read_pages(b"Bed bug notes", "txt")
    assert pages == [(None, "Bed bug notes")] and note is None
