from datetime import datetime, timezone

import pytest

from app.deals import extract, refresh, search
from app.news.types import Story
from app.routes import deals_routes


def story(title="Godrej Consumer acquires X for Rs 500 crore", url="u1", published="2026-11-20T10:00:00+00:00"):
    return Story(title=title, publisher="Mint", url=url, published=published, query="q")


class TestAmounts:
    @pytest.mark.parametrize("amount,cur,unit,expected", [
        (45, "USD", "million", (45.0, "USD")),
        (1.2, "USD", "billion", (1200.0, "USD")),
        (2825, "INR", "crore", (2825.0, "INR")),
        (50, "INR", "lakh", (0.5, "INR")),
        (500, "EUR", "million", (None, None)),
        (None, "USD", "million", (None, None)),
        (10, "USD", None, (None, None)),
    ])
    def test_normalise(self, amount, cur, unit, expected):
        assert extract.normalise_amount(amount, cur, unit) == expected


class TestParse:
    def test_keeps_deals_in_scope_only(self):
        raw = {"items": [
            {"id": "0", "verdict": "deal", "type": "Acquisition", "company": "X Ltd", "counterparties": ["Godrej Consumer", ""],
             "segment": "Household insecticides", "amount": 500, "amount_currency": "INR", "amount_unit": "crore",
             "stake_percent": 100, "stage": "Full acquisition", "region": "India", "headline": "Godrej buys X"},
            {"id": "1", "verdict": "out_of_scope"},
            {"id": "2", "verdict": "deal", "type": "Acquisition", "company": "Y", "segment": "Pest control services"},
            {"id": "3", "verdict": "deal", "type": "Merger", "company": "Z", "segment": "Household insecticides"},
            {"id": "9", "verdict": "deal"},
        ]}
        out = extract.parse_items(raw, ["0", "1", "2", "3"])
        assert set(out) == {"0", "1", "2", "3"}
        d = out["0"]
        assert (d.verdict, d.amount, d.currency, d.counterparties) == ("deal", 500.0, "INR", ["Godrej Consumer"])
        assert out["1"].verdict == "out_of_scope"
        assert out["2"].verdict == "not_a_deal" and out["3"].verdict == "not_a_deal"

    def test_deal_key_ignores_legal_suffixes(self):
        a = extract.Extracted(verdict="deal", type="Acquisition", company="X Private Limited")
        b = extract.Extracted(verdict="deal", type="Acquisition", company="X Pvt. Ltd.")
        assert extract.deal_key(a, "2026-11-20") == extract.deal_key(b, "2026-11-03") == "Acquisition|x|2026-11"


class TestSearch:
    def test_drops_old_and_undated(self):
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        items = [story(url="a"), story(url="b", published="2020-01-01T00:00:00+00:00"), story(url="c", published=None)]
        assert [s.url for s in search.recent(items, 365, now)] == ["a"]

    def test_queries_cover_companies_and_topics(self):
        q = search.queries()
        assert any("Godrej Consumer Products" in x for x in q) and "biopesticide startup raises funding" in q
        assert not any("Rentokil" in x for x in q)


class TestCheckStories:
    async def test_saves_deals_and_remembers_every_headline(self, mocker):
        mocker.patch("app.deals.refresh.extract.extract_batch", return_value={
            "0": extract.Extracted(verdict="deal", type="Acquisition", company="X", segment="Household insecticides"),
            "1": extract.Extracted(verdict="not_a_deal"),
        })
        save = mocker.patch("app.deals.refresh.save_deal", return_value=("d1", True))
        remember = mocker.patch("app.deals.refresh._remember")
        res = await refresh.check_stories([story(url="a"), story(url="b"), story(url="c")])
        assert res == {"checked": 2, "new": 1, "updated": 0, "note": None}
        save.assert_awaited_once()
        assert [c.args[1:] for c in remember.await_args_list] == [("deal", "d1"), ("not_a_deal", None)]

    async def test_stops_when_groq_limit_hit(self, mocker):
        from app.services.groq_service import GroqRateLimited
        mocker.patch("app.deals.refresh.RATE_LIMIT_WAIT_S", 0)
        mocker.patch("app.deals.refresh.extract.extract_batch", side_effect=GroqRateLimited("429"))
        res = await refresh.check_stories([story()])
        assert res["checked"] == 0 and "Groq limit" in res["note"]

    async def test_second_run_refused(self, mocker):
        mocker.patch("app.deals.refresh.close_stale_runs")
        mocker.patch("app.deals.refresh.db.query_one", return_value={"id": 3, "status": "running"})
        with pytest.raises(refresh.DealRefreshRunning):
            await refresh.start_refresh(None)


class TestRoutes:
    async def test_list_filters(self, mocker):
        mocker.patch("app.routes.deals_routes.db.query_one", return_value={"n": 1})
        many = mocker.patch("app.routes.deals_routes.db.query_many", return_value=[{"id": "d"}])
        res = await deals_routes.list_deals(type="IPO", segment="Personal repellents", limit=9999)
        assert res == {"data": [{"id": "d"}], "total": 1}
        sql, params = many.call_args.args
        assert "NOT dismissed" in sql and params == ["IPO", "Personal repellents", 500, 0]

    async def test_list_rejects_unknown_type(self):
        with pytest.raises(Exception) as e:
            await deals_routes.list_deals(type="Merger")
        assert e.value.status_code == 400


class TestSameDeal:
    def e(self, company, parties, type_="Acquisition"):
        return extract.Extracted(verdict="deal", type=type_, company=company, counterparties=parties)

    def test_differently_named_units_match(self):
        saved = {"deal_type": "Acquisition", "company": "FMC India Private Limited", "counterparties": ["Crystal Crop Protection Limited"]}
        assert extract.same_deal(self.e("FMC's India unit", ["Crystal Crop"]), saved)
        assert extract.same_deal(self.e("India crop protection business", ["Crystal"]), saved)

    def test_same_buyer_different_targets_do_not_match(self):
        saved = {"deal_type": "Acquisition", "company": "Muuchstac", "counterparties": ["Godrej Consumer Products"]}
        assert not extract.same_deal(self.e("Raymond Consumer Care", ["Godrej Consumer Products"]), saved)

    def test_type_must_match(self):
        saved = {"deal_type": "Investment", "company": "FMC Corporation", "counterparties": ["Tessenderlo"]}
        assert not extract.same_deal(self.e("FMC Corporation", ["Tessenderlo"], "Funding"), saved)
        assert extract.same_deal(self.e("FMC", ["Tessenderlo Group"], "Investment"), saved)

    def test_acquisition_reported_as_investment_needs_company_and_buyer(self):
        saved = {"deal_type": "Acquisition", "company": "NACL Industries agro-chemical business",
                 "counterparties": ["Coromandel International"]}
        assert extract.same_deal(self.e("NACL", ["Coromandel International"], "Investment"), saved, 8)
        # same business, another investor: a different deal
        fmc = {"deal_type": "Acquisition", "company": "FMC India crop protection business", "counterparties": ["Crystal Crop"]}
        assert not extract.same_deal(self.e("FMC India crop protection business", ["Tessenderlo Group"], "Investment"), fmc, 55)

    def test_announced_then_closed_months_later(self):
        saved = {"deal_type": "Acquisition", "company": "FMC India crop protection business", "counterparties": ["Crystal Crop"]}
        assert extract.same_deal(self.e("FMC India crop protection unit", ["Crystal Crop"]), saved, -147)
        # months apart, a shared company word alone is not enough
        assert not extract.same_deal(self.e("FMC India", ["Dhanuka Agritech"]), saved, -147)
        flub = {"deal_type": "Acquisition", "company": "Bayer's Global Flubendiamide Business", "counterparties": ["Tagros Chemicals"]}
        assert extract.same_deal(self.e("Bayer global Flubendiamide business", ["Tagros Chemicals"]), flub, -291)

    def test_description_only_name_matches_by_buyer(self):
        saved = {"deal_type": "Acquisition", "company": "AgBiTech", "counterparties": ["BASF"]}
        assert extract.same_deal(self.e("biocontrol startup", ["BASF Agricultural Solutions"]), saved)


class TestPartyNames:
    known = ["BASF", "Crystal Crop", "Godrej Consumer Products", "UPL", "Tessenderlo Group"]

    @pytest.mark.parametrize("names,expected", [
        (["BASF Agricultural Solutions"], ["BASF"]),
        (["Crystal Crop Protection Limited", "Crystal"], ["Crystal Crop"]),
        (["AMVAC", "American Vanguard"], ["American Vanguard"]),
        (["Godrej Industries"], ["Godrej Industries"]),
        (["UPL Brazil arm", "UPL step-down subsidiary", "Advanta (UPL)"], ["UPL"]),
        (["Tessenderlo"], ["Tessenderlo Group"]),
    ])
    def test_one_name_per_company(self, names, expected):
        assert extract.canonical_parties(names, self.known) == expected


class TestStatus:
    def test_status_kept_or_defaulted(self):
        base = {"verdict": "deal", "type": "IPO", "company": "Syngenta", "segment": "Crop protection / agrochem"}
        out = extract.parse_items({"items": [{**base, "id": "0", "status": "delayed"}, {**base, "id": "1", "status": "rumoured"}]}, ["0", "1"])
        assert out["0"].status == "delayed" and out["1"].status == "announced"


class TestGatherStops:
    async def test_stops_after_repeated_refusals(self, mocker):
        calls = mocker.patch("app.deals.search.search_google_news", side_effect=RuntimeError("HTTP 429"))
        stories, failed = await search.gather(365, pause_s=0)
        assert stories == [] and failed == len(search.queries())
        assert calls.call_count == search.STOP_AFTER_FAILURES


class TestPublisherLink:
    async def test_google_links_resolved_others_kept(self, mocker):
        mocker.patch("app.deals.refresh.LINK_PAUSE_S", 0)
        mocker.patch("app.deals.refresh.resolve_google", return_value="https://economictimes.com/x")
        assert await refresh.publisher_link("https://news.google.com/rss/articles/abc") == "https://economictimes.com/x"
        assert await refresh.publisher_link("https://reuters.com/y") == "https://reuters.com/y"

    async def test_blocked_gives_none(self, mocker):
        mocker.patch("app.deals.refresh.LINK_PAUSE_S", 0)
        mocker.patch("app.deals.refresh.resolve_google", side_effect=RuntimeError("HTTP 429"))
        assert await refresh.publisher_link("https://news.google.com/rss/articles/abc") is None


class TestForeignCurrency:
    def test_eur_and_gbp_become_usd_at_the_year_average(self):
        # €3m in 2026 at 0.868185 EUR per US$; £3.6bn in 2025 at 0.759185 GBP per US$
        assert extract.normalise_amount(3, "EUR", "million", 2026) == (round(3 / 0.868185, 3), "USD")
        assert extract.normalise_amount(3.6, "GBP", "billion", 2025) == (round(3600 / 0.759185, 3), "USD")
        assert extract.normalise_amount(100, "JPY", "billion", 2024) == (round(100000 / 151.429233, 3), "USD")

    def test_no_year_or_unknown_currency_stays_undisclosed(self):
        assert extract.normalise_amount(3, "EUR", "million") == (None, None)
        assert extract.normalise_amount(3, "ZAR", "million", 2026) == (None, None)
        assert extract.normalise_amount(3, "CHF", "million", 2026) == (round(3 / 0.802022, 3), "USD")
        assert extract.normalise_amount(3, "EUR", "crore", 2026) == (None, None)

    def test_year_outside_the_table_uses_the_nearest(self):
        assert extract.normalise_amount(10, "EUR", "million", 2030) == (round(10 / 0.868185, 3), "USD")

    def test_parse_items_uses_each_headlines_year(self):
        base = {"verdict": "deal", "type": "Funding", "company": "BugBiome", "segment": "Natural / bio actives",
                "amount": 3, "amount_currency": "EUR", "amount_unit": "million"}
        out = extract.parse_items({"items": [{**base, "id": "0"}]}, ["0"], {"0": 2026})
        assert (out["0"].amount, out["0"].currency) == (round(3 / 0.868185, 3), "USD")
        assert extract._year("2026-11-30T10:00:00+00:00") == 2026 and extract._year(None) is None
