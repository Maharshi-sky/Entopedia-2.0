"""Topic news: topics, date-range search, splitting busy months, judging, the backfill's months and lines."""
from datetime import date, datetime, timezone

import pytest

from app.news import topic_news
from app.news.backfill import month_end, months_back, summary_line, window_line
from app.news.categories import app_category
from app.news.google_news import range_url, within
from app.news.http_client import HttpError
from app.news.topic_news import GoogleRefused, TopicResult, collect, judge, rule_verdict
from app.news.topics import TOPICS, is_crop_news, topic_category, topics_named
from app.news.types import Story


def topic(name: str):
    return topics_named([name])[0]


def story(title: str, published: str | None = "2024-03-10T08:00:00+00:00", publisher: str = "Reuters") -> Story:
    return Story(title=title, publisher=publisher, url=f"https://news.google.com/{abs(hash(title))}", published=published, query="q")


class TestTopics:
    def test_no_crop_topic(self):
        names = " ".join(t.name.lower() for t in TOPICS)
        assert "crop" not in names and "locust" not in names

    def test_headline_must_name_the_topic(self):
        assert topic("Dengue").matches("Dengue cases rise in Delhi")
        assert not topic("Dengue").matches("Delhi weather update")
        assert topic("Bed bugs").matches("Paris fights bed-bug outbreak")
        assert topic("Cockroaches").matches("Roaches found in restaurant kitchen")

    def test_crop_news_is_dropped(self):
        assert is_crop_news("Farmers battle locust attack on wheat crop")
        assert is_crop_news("Pink bollworm hits cotton in Punjab")
        assert not is_crop_news("Mosquito repellent sales rise in monsoon")

    def test_category_from_words_then_topic_default(self):
        assert topic_category(topic("Insecticides & repellents"), "Government bans chlorpyrifos insecticide") == "regulatory & legal"
        assert topic_category(topic("Mosquitoes"), "Scientists release Wolbachia mosquitoes") == "research & science"
        assert topic_category(topic("Malaria"), "Malaria cases rise in Odisha") == "public health"
        assert topic_category(topic("Dengue"), "Dengue: what to know") == "public health"  # the topic's default
        assert topic_category(topic("Termites"), "Termites in old houses") == "other"

    def test_app_categories(self):
        assert app_category("public health") == "Disease"
        assert app_category("research & science") == "Science"

    def test_unknown_topic(self):
        with pytest.raises(ValueError):
            topics_named(["Locusts"])
        assert len(topics_named(None)) == len(TOPICS)
        assert topics_named(["dengue"])[0].name == "Dengue"


class TestDateRange:
    def test_range_url_uses_after_and_before(self):
        url = range_url("dengue", date(2021, 9, 1), date(2021, 10, 1), "IN")
        assert "after%3A2021-09-01" in url and "before%3A2021-10-01" in url and "when" not in url
        assert "ceid=IN:en" in url

    def test_within_drops_stories_outside_the_range(self):
        items = [
            story("old", "2010-05-01T00:00:00+00:00"),
            story("in", "2024-03-10T08:00:00+00:00"),
            story("no date", None),
            story("late", "2024-05-01T00:00:00+00:00"),
        ]
        start = datetime(2024, 3, 1, tzinfo=timezone.utc)
        end = datetime(2024, 4, 1, tzinfo=timezone.utc)
        assert [s.title for s in within(items, start, end)] == ["in", "no date"]
        assert [s.title for s in within(items, start)] == ["in", "no date", "late"]


class TestCollect:
    async def test_busy_range_is_split(self):
        calls = []

        async def search(query, lo, hi, country):
            calls.append((lo, hi))
            n = 100 if (hi - lo).days > 20 else 10
            return [story(f"{lo} {hi} {i}") for i in range(n)], "direct"

        got = await collect(topic("Dengue"), date(2024, 3, 1), date(2024, 4, 1), "IN", search, pause=0)
        assert calls[0] == (date(2024, 3, 1), date(2024, 4, 1))
        assert got.searches == 3
        assert len(got.items) == 120  # the whole month's 100 and each half's 10

    async def test_quiet_month_is_one_search(self):
        async def search(query, lo, hi, country):
            return [story("Dengue cases rise"), story("Dengue cases rise")], "direct"

        got = await collect(topic("Dengue"), date(2024, 3, 1), date(2024, 4, 1), "IN", search, pause=0)
        assert got.searches == 1 and len(got.items) == 1

    async def test_google_refusal(self):
        async def search(query, lo, hi, country):
            raise HttpError(429, "https://news.google.com")

        with pytest.raises(GoogleRefused):
            await collect(topic("Dengue"), date(2024, 3, 1), date(2024, 4, 1), "IN", search, pause=0)


class TestJudge:
    def test_rules(self):
        t = topic("Mosquitoes")
        assert rule_verdict(t, story("Mosquito-borne disease cases climb"))
        assert not rule_verdict(t, story("Stock market closes higher"))
        assert not rule_verdict(t, story("Mosquito control for paddy farmers"))
        assert not rule_verdict(t, story("Mosquito Repellent Market Size, Share, Forecast 2034"))
        assert not rule_verdict(t, story("Mosquito coil sales", publisher="openPR"))

    async def test_rules_only_without_ai(self, monkeypatch):
        async def no_verdicts(*args, **kwargs):
            return {}

        monkeypatch.setattr(topic_news, "stored_verdicts", no_verdicts)
        kept = await judge(topic("Malaria"), [story("Malaria cases rise in Odisha"), story("Sensex ends flat")], None)
        assert [k.title for k in kept] == ["Malaria cases rise in Odisha"]
        assert kept[0].relevance == "related" and kept[0].category == "public health"

    async def test_admin_not_relevant_is_kept_out(self, monkeypatch):
        async def human(brand, titles, *args):
            return {"Dengue cases rise": {"relevance": "unrelated", "category": "other"}}

        monkeypatch.setattr(topic_news, "stored_verdicts", human)
        assert await judge(topic("Dengue"), [story("Dengue cases rise")], None) == []

    async def test_model_can_drop_and_categorise(self, monkeypatch):
        async def no_verdicts(*args, **kwargs):
            return {}

        saved = []

        async def save(brand, items, model, version):
            saved.extend(items)

        async def fake_sort(t, items, on_batch):
            items[0].relevance, items[0].category = "unrelated", "other"
            items[1].relevance, items[1].category = "related", "product launch"

        monkeypatch.setattr(topic_news, "stored_verdicts", no_verdicts)
        monkeypatch.setattr(topic_news, "save_verdicts", save)
        monkeypatch.setattr(topic_news, "_ai_sort", fake_sort)
        kept = await judge(
            topic("Mosquitoes"), [story("Mosquito boat restored"), story("Brand launches mosquito patch")], "model-x",
        )
        assert [k.title for k in kept] == ["Brand launches mosquito patch"]
        assert kept[0].category == "product launch"
        assert len(saved) == 2


class TestBackfill:
    def test_five_years_of_months_newest_first(self):
        months = months_back(date(2026, 12, 3), 5)
        assert len(months) == 60
        assert months[0] == date(2026, 12, 1) and months[-1] == date(2022, 1, 1)
        assert months[1] == date(2026, 11, 1)

    def test_month_end(self):
        assert month_end(date(2026, 12, 1)) == date(2027, 1, 1)
        assert month_end(date(2024, 2, 1)) == date(2024, 3, 1)

    def test_line_shows_month_topic_and_counts(self):
        w = {"month": date(2024, 3, 1), "topic": "Dengue", "country": "IN"}
        line = window_line(5, 1560, w, TopicResult(searches=1, found=42, kept=31, saved=28))
        assert "2024-03" in line and "Dengue" in line and "IN" in line
        assert "found 42" in line and "related 31 (28 new)" in line
        assert line.startswith("[   5/1560]")

    def test_nothing_related_shows_na(self):
        w = {"month": date(2022, 1, 1), "topic": "Bed bugs", "country": "US"}
        assert window_line(1, 10, w, TopicResult(searches=1, found=0, kept=0, saved=0)).endswith("related NA")
        assert "found 7" in window_line(1, 10, w, TopicResult(searches=1, found=7, kept=0, saved=0))

    def test_summary(self):
        line = summary_line({"done": 3, "total": 10, "failed": 1, "pending": 6, "running": 0, "empty": 1,
                             "searches": 4, "found": 50, "kept": 30, "saved": 25})
        assert "3/10 done" in line and "6 to go" in line and "25 new stories saved" in line


def test_refresh_window_is_recent():
    # the refresh searches topics for at most NEWS_TOPIC_MAX_DAYS days
    from app.news.refresh import topic_max_days

    assert topic_max_days() == 30
