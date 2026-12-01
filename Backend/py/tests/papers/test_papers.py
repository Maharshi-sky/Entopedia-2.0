from datetime import date

import pytest

from app.papers import openalex, review
from app.routes import papers_routes

RAW = {
    "id": "https://openalex.org/W123",
    "doi": "https://doi.org/10.1/abc",
    "title": "Transfluthrin <i>resistance</i> in Aedes aegypti",
    "publication_year": 2026,
    "publication_date": "2026-03-04",
    "primary_location": {
        "landing_page_url": "https://www.mdpi.com/x",
        "source": {"display_name": "Insects", "host_organization_name": "MDPI"},
    },
    "open_access": {"is_oa": True},
    "cited_by_count": 7,
    "authorships": [{"author": {"display_name": "A. Rao"}}, {"author": {}}],
    "abstract_inverted_index": {"Mosquito": [0], "resistance": [2], "rising": [1]},
}


class TestOpenAlex:
    def test_parses_a_work(self):
        w = openalex.parse_work(RAW, "q")
        assert w.openalex_id == "W123"
        assert w.title == "Transfluthrin resistance in Aedes aegypti"
        assert w.abstract == "Mosquito rising resistance"
        assert (w.journal, w.publisher, w.doi) == ("Insects", "MDPI", "10.1/abc")
        assert w.published_date == date(2026, 3, 4)
        assert w.open_access and w.cited_by == 7 and w.authors == ["A. Rao"]

    def test_skips_works_without_title(self):
        assert openalex.parse_work({**RAW, "title": None}) is None

    def test_topic_filter(self):
        w = openalex.parse_work(RAW)
        assert openalex.is_on_topic(w)
        off = openalex.parse_work({**RAW, "title": "Maize yield", "abstract_inverted_index": {"soil": [0]}})
        assert not openalex.is_on_topic(off)

    async def test_search_sends_filters(self, httpx_mock):
        httpx_mock.add_response(json={"results": [RAW]})
        works = await openalex.search("transfluthrin", date(2024, 1, 1))
        assert [w.openalex_id for w in works] == ["W123"]
        req = httpx_mock.get_request()
        assert req.url.params["search"] == "transfluthrin"
        assert req.url.params["filter"] == "from_publication_date:2024-01-01,type:article"


class TestReview:
    def test_keeps_valid_reviews_only(self):
        raw = {"papers": [
            {"id": "a", "relevance": 150, "theme": "Resistance", "summary": "s", "insight": "i",
             "pests": ["Aedes", "aedes", ""], "actives": ["Transfluthrin"]},
            {"id": "b", "relevance": "x", "theme": "Resistance"},
            {"id": "zzz", "relevance": 80, "theme": "Resistance"},
            {"id": "c", "relevance": 30, "theme": "Made up", "summary": "", "insight": ""},
        ]}
        out = review.parse_reviews(raw, ["a", "b", "c"])
        assert set(out) == {"a", "c"}
        assert out["a"].relevance == 100 and out["a"].pests == ["Aedes"]
        assert out["c"].theme == "Other"

    def test_bad_answer_gives_nothing(self):
        assert review.parse_reviews("nope", ["a"]) == {}

    def test_prompt_trims_abstract(self):
        prompt = review.build_prompt([{"id": "a", "title": "T", "abstract": "x" * 5000}])
        assert "id: a" in prompt and "x" * review.ABSTRACT_CHARS in prompt and "x" * (review.ABSTRACT_CHARS + 1) not in prompt

    def test_chunks(self):
        assert review.chunks(list(range(7)), 5) == [[0, 1, 2, 3, 4], [5, 6]]


class TestListRoute:
    async def test_lists_relevant_with_filters(self, mocker):
        one = mocker.patch("app.routes.papers_routes.db.query_one", return_value={"n": 1})
        many = mocker.patch("app.routes.papers_routes.db.query_many", return_value=[{"id": "p"}])
        res = await papers_routes.list_papers(theme="Resistance", active="fipronil", open_access=True, limit=500)
        assert res == {"data": [{"id": "p"}], "total": 1}
        sql, params = many.call_args.args
        assert "relevance >= $1" in sql and "theme = $2" in sql and "unnest(actives)" in sql
        assert params == [review.MIN_RELEVANCE, "Resistance", "%fipronil%", True, 200, 0]
        assert one.call_args.args[1] == params[:4]

    async def test_bad_years_rejected(self):
        with pytest.raises(Exception) as e:
            await papers_routes.trigger_refresh(years=50, user=None)
        assert e.value.status_code == 400


class TestReviewPending:
    async def test_skips_without_key(self, mocker):
        mocker.patch("app.papers.refresh.api_key", return_value="")
        from app.papers import refresh
        assert (await refresh.review_pending())["note"].startswith("AI review skipped")

    async def test_reviews_until_none_left(self, mocker):
        from app.papers import refresh
        mocker.patch("app.papers.refresh.api_key", return_value="k")
        rows = [{"id": str(i), "title": "t", "abstract": "a", "journal": "j", "year": 2026} for i in range(7)]
        mocker.patch("app.papers.refresh.db.query_many", side_effect=[rows[:5], rows[5:], []])
        store = mocker.patch("app.papers.refresh._store_review")
        mocker.patch("app.papers.refresh.review.review_batch", side_effect=[
            {str(i): review.Review(80 if i else 20, "Resistance", "s", "i", [], []) for i in range(5)},
            {"5": review.Review(60, "Other", "s", "i", [], [])},  # the AI skipped paper 6
        ])
        res = await refresh.review_pending()
        assert res == {"reviewed": 6, "kept": 5, "note": None}
        assert store.await_count == 6

    async def test_stops_on_rate_limit(self, mocker):
        from app.papers import refresh
        from app.services.groq_service import GroqRateLimited
        mocker.patch("app.papers.refresh.api_key", return_value="k")
        mocker.patch("app.papers.refresh.RATE_LIMIT_WAIT_S", 0)
        mocker.patch("app.papers.refresh.db.query_many", return_value=[{"id": "1", "title": "t"}])
        mocker.patch("app.papers.refresh.review.review_batch", side_effect=GroqRateLimited("429"))
        res = await refresh.review_pending()
        assert res["reviewed"] == 0 and "Groq limit" in res["note"]


class TestClaim:
    async def test_second_run_is_refused(self, mocker):
        from app.papers import refresh
        mocker.patch("app.papers.refresh.close_stale_runs")
        mocker.patch("app.papers.refresh.db.query_one", return_value={"id": 9, "status": "running"})
        with pytest.raises(refresh.PaperRefreshRunning) as e:
            await refresh.start_refresh(None)
        assert e.value.run["id"] == 9

    async def test_background_review_skips_when_nothing_waits(self, mocker):
        from app.papers import refresh
        mocker.patch("app.papers.refresh.api_key", return_value="k")
        mocker.patch("app.papers.refresh.pending_count", return_value=0)
        claim = mocker.patch("app.papers.refresh._claim")
        assert await refresh.start_review() is None
        claim.assert_not_called()
