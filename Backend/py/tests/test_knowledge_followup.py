"""Knowledge Hub follow-up questions: rewritten from the chat's last turns so they can be searched."""
import pytest

from app.services import groq_service, knowledge

TURNS = [
    {"question": "What is temephos used for?", "answer": "Temephos kills mosquito larvae in water [S1][S2]."},
]


@pytest.fixture(autouse=True)
def groq_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")


async def test_first_question_is_put_in_english(monkeypatch):
    sent = {}

    async def fake_chat(prompt, **kwargs):
        sent["prompt"] = prompt
        return "Search question: Which insecticide works against cockroaches?"

    monkeypatch.setattr(groq_service.groq_service, "chat", fake_chat)
    got = await knowledge.standalone_question("cockroach ke liye kaunsi dawai best hai?", [])
    assert got == "Which insecticide works against cockroaches?"
    assert "Conversation" not in sent["prompt"]


async def test_without_a_key_the_question_is_searched_as_asked(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "")
    assert await knowledge.standalone_question("What is Bti?", TURNS) == "What is Bti?"


async def test_first_question_falls_back_to_itself(monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("Groq HTTP 500")

    monkeypatch.setattr(groq_service.groq_service, "chat", fail)
    assert await knowledge.standalone_question("What is Bti?", []) == "What is Bti?"


async def test_follow_up_is_rewritten(monkeypatch):
    sent = {}

    async def fake_chat(prompt, **kwargs):
        sent["prompt"] = prompt
        return 'Standalone question: "What are the side effects of temephos?"'

    monkeypatch.setattr(groq_service.groq_service, "chat", fake_chat)
    got = await knowledge.standalone_question("What are its side effects?", TURNS)
    assert got == "What are the side effects of temephos?"
    assert "What is temephos used for?" in sent["prompt"] and "[S1]" not in sent["prompt"]


async def test_model_failure_falls_back_to_last_question(monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("Groq HTTP 500")

    monkeypatch.setattr(groq_service.groq_service, "chat", fail)
    got = await knowledge.standalone_question("Side effects?", TURNS)
    assert got == "What is temephos used for? Side effects?"


def test_history_text_drops_citations_and_shortens():
    long = {"question": "Q2", "answer": "word " * 400}
    text = knowledge.history_text([*TURNS, long])
    assert text.startswith("User: What is temephos used for?\nAssistant: Temephos kills mosquito larvae in water.")
    assert "[S" not in text
    assert text.endswith("…") and len(text) < 900
