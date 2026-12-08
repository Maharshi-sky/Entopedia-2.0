"""Ingredients Watch and Registration Radar on Postgres (ported from the MongoDB version)."""
from unittest.mock import AsyncMock

import asyncpg
import pytest

from app.regulatory import runs
from app.regulatory.ingredients import names, patents
from app.regulatory.ingredients.sources.base import Finding
from app.regulatory.radar import pipeline as radar
from app.regulatory.radar.competitors import group_of


class TestRun:
    async def test_nested_set_writes_the_whole_state(self, mocker):
        execute = mocker.patch("app.regulatory.runs.db.execute", new=AsyncMock())
        run = runs.Run("reg_radar_runs", {"id": 7, "status": "running", "countries": {"US": {"status": "waiting"}}})
        await run.set(**{"countries.US.status": "loading", "countries.BR.status": "done"})
        assert run.get("countries.US.status") == "loading"
        assert run.get("countries.BR.status") == "done"
        sql, params = execute.call_args.args
        assert sql.startswith("UPDATE reg_radar_runs SET status = $2, countries = $3")
        assert params == [7, "running", {"US": {"status": "loading"}, "BR": {"status": "done"}}]

    async def test_finish_sets_status_and_time(self, mocker):
        mocker.patch("app.regulatory.runs.db.execute", new=AsyncMock())
        run = runs.Run("reg_ingredient_runs", {"id": 1, "status": "running"})
        await run.finish("partial", error="Could not read: BR")
        assert run.data["status"] == "partial"
        assert run.data["finished_at"] is not None
        assert run.data["error"] == "Could not read: BR"

    async def test_second_run_reports_the_running_one(self, mocker):
        mocker.patch("app.regulatory.runs.db.execute", new=AsyncMock())
        mocker.patch("app.regulatory.runs.db.query_one",
                     new=AsyncMock(side_effect=[asyncpg.UniqueViolationError("dup"), {"id": 3, "status": "running"}]))
        with pytest.raises(runs.CheckRunning) as error:
            await runs.Run.start("reg_radar_runs", None, "busy", countries={})
        assert error.value.run == {"id": 3, "status": "running"}

    def test_unknown_table_is_refused(self):
        with pytest.raises(ValueError):
            runs.Run("users", {"id": 1})


class TestRadar:
    def test_group_is_returned_under_its_api_name(self):
        assert radar.filing_out({"id": "US:1", "competitor_group": "Reckitt"}) == {"id": "US:1", "group": "Reckitt"}

    def test_competitor_groups_by_registrant_or_brand(self):
        assert group_of("S.C. JOHNSON & SON, INC.") == "SC Johnson"
        assert group_of("Dexter Latina", "BAYGON GEL") == "SC Johnson"
        assert group_of("Some Local Co") is None

    async def test_store_upserts_and_reports_a_new_filing(self, mocker):
        execute = mocker.patch("app.regulatory.radar.pipeline.db.execute", new=AsyncMock())
        rec = {"_id": "US:123-45", "country": "US", "reg_no": "123-45", "product": "RAID MAX", "company": "SC Johnson",
               "group": "SC Johnson", "event": "new", "event_date": "2026-11-30", "date_basis": "registration date",
               "actives": [{"name": "Imiprothrin", "strength": "0.1%"}], "other_names": None, "filed_year": "2026"}
        result = await radar._store(9, rec, None, baseline=False)
        assert result["_id"] == "US:123-45" and result["event_label"] == "New registration"
        sql, params = execute.call_args.args
        assert "competitor_group" in sql and "ON CONFLICT (id) DO UPDATE" in sql
        assert params[0] == "US:123-45"
        assert 2026 in params and [] in params  # filed_year as a number, other_names as a list

    async def test_unchanged_filing_is_not_reported(self, mocker):
        mocker.patch("app.regulatory.radar.pipeline.db.execute", new=AsyncMock())
        rec = {"_id": "BR:1", "country": "BR", "event": "renewal", "event_date": "2026-10-01", "date_basis": "x"}
        existing = {"event": "renewal", "event_date": "2026-10-01"}
        assert await radar._store(2, rec, existing, baseline=False) is None


class TestIngredients:
    def test_names_normalise_and_split(self):
        assert names.norm("Transfluthrin") == names.norm("  TRANSFLUTHRIN ")
        assert len(names.split_ingredients("Transfluthrin 1.6% w/w, Prallethrin 0.5%")) == 2

    def test_finding_as_doc_has_label(self):
        doc = Finding("approved", "Registered for household use").as_doc()
        assert doc["label"] == "Approved" and doc["evidence"] == []

    def test_patent_summary_of_failed_search(self):
        assert patents.summary({"error": "HTTP 429"}) == {"error": "HTTP 429"}
        assert patents.summary(None) is None

    async def test_patent_refresh_skips_recent_result(self, mocker):
        mocker.patch("app.regulatory.ingredients.patents.db.query_one", new=AsyncMock(return_value={"?column?": 1}))
        search = mocker.patch("app.regulatory.ingredients.patents.search", new=AsyncMock())
        assert await patents.refresh({"id": "i1", "name": "Transfluthrin"}) == "skipped"
        search.assert_not_called()

    async def test_failed_patent_search_keeps_previous_result(self, mocker):
        mocker.patch("app.regulatory.ingredients.patents.db.query_one", new=AsyncMock(return_value=None))
        mocker.patch("app.regulatory.ingredients.patents.search", new=AsyncMock(side_effect=RuntimeError("HTTP 429")))
        execute = mocker.patch("app.regulatory.ingredients.patents.db.execute", new=AsyncMock())
        assert await patents.refresh({"id": "i1", "name": "Transfluthrin"}) == "failed"
        sql = execute.call_args.args[0]
        assert "error = EXCLUDED.error" in sql and "regions" not in sql.split("DO UPDATE")[1]
