from datetime import date

import pytest
from fastapi import HTTPException

from app.deals import alerts
from app.middleware.auth import AuthUser
from app.routes import deals_routes, notifications_routes

ADMIN = AuthUser(id="33333333-3333-3333-3333-333333333333", email="a@b.c", role="admin")
DID = "44444444-4444-4444-4444-444444444444"


class TestWatched:
    def test_finds_competitors_by_company_or_brand(self):
        assert alerts.watched_groups("Muuchstac", ["Godrej Consumer Products"], "") == ["Godrej Consumer Products"]
        assert alerts.watched_groups("X", [], "Mortein maker Reckitt sells unit") == ["Reckitt"]
        assert alerts.watched_groups("AgBiTech", ["BASF"], "BASF buys AgBiTech") == []

    def test_word_boundaries(self):
        assert alerts.watched_groups("Maxon Ltd", [], "Maxon raises funds") == []


class TestAlertDeal:
    deal = {"id": DID, "deal_date": "2026-11-25", "deal_type": "Acquisition", "company": "X",
            "counterparties": ["Godrej Consumer Products"], "headline": "Godrej Consumer buys X"}

    async def test_recent_competitor_deal_notifies_each_user(self, mocker):
        mocker.patch("app.deals.alerts._recipients", return_value=["u1", "u2"])
        execute = mocker.patch("app.deals.alerts.db.execute", side_effect=["INSERT 0 1", "INSERT 0 0"])
        told = await alerts.alert_deal(self.deal, today=date(2026, 11, 30))
        assert told == 1 and execute.await_count == 2
        sql, params = execute.call_args.args
        assert "competitor_deal" in sql and params[3]["deal_id"] == DID

    async def test_old_or_unwatched_deals_are_quiet(self, mocker):
        recipients = mocker.patch("app.deals.alerts._recipients", return_value=["u1"])
        assert await alerts.alert_deal({**self.deal, "deal_date": "2026-01-01"}, today=date(2026, 11, 30)) == 0
        assert await alerts.alert_deal({**self.deal, "counterparties": ["BASF"], "headline": "BASF buys X"}, today=date(2026, 11, 30)) == 0
        recipients.assert_not_called()


class TestCleanDeal:
    full = {"deal_type": "Acquisition", "segment": "Household insecticides", "status": "completed",
            "deal_date": "2026-11-01", "company": "X", "headline": "Y buys X", "counterparties": ["Y", ""],
            "amount": "120.5", "currency": "INR", "stake_percent": 51}

    def test_full_deal(self):
        out = deals_routes.clean_deal(self.full, partial=False)
        assert out["counterparties"] == ["Y"] and str(out["amount"]) == "120.5" and out["currency"] == "INR"

    def test_partial_edit_only_returns_sent_fields(self):
        assert deals_routes.clean_deal({"status": "cancelled"}, partial=True) == {"status": "cancelled"}
        assert deals_routes.clean_deal({"amount": None}, partial=True) == {"amount": None, "currency": None}

    @pytest.mark.parametrize("bad", [
        {"deal_type": "Merger"}, {"segment": "Pest control services"}, {"status": "rumoured"},
        {"deal_date": "2099-01-01"}, {"amount": 5, "currency": "EUR"}, {"amount": -1, "currency": "USD"},
        {"stake_percent": 150}, {"company": ""},
    ])
    def test_rejects_bad_fields(self, bad):
        with pytest.raises(HTTPException) as e:
            deals_routes.clean_deal(bad, partial=True)
        assert e.value.status_code == 400


class TestEditAndAdd:
    async def test_edit_marks_edited(self, mocker):
        one = mocker.patch("app.routes.deals_routes.db.query_one", return_value={"id": DID})
        mocker.patch("app.routes.deals_routes.log_activity")
        res = await deals_routes.edit_deal(DID, None, {"status": "cancelled", "amount": 10, "currency": "USD"}, ADMIN)
        assert res["changed"] == ["amount", "currency", "status"]
        sql, params = one.call_args.args
        assert "edited_at = NOW()" in sql and params[0] == DID and params[-1] == ADMIN.id

    async def test_add_needs_a_source_link(self):
        with pytest.raises(HTTPException) as e:
            await deals_routes.add_deal(None, {**TestCleanDeal.full, "source_url": "not a link"}, ADMIN)
        assert e.value.status_code == 400

    async def test_add_saves_and_alerts(self, mocker):
        mocker.patch("app.routes.deals_routes.known_parties", return_value=[])
        execute = mocker.patch("app.routes.deals_routes.db.execute")
        mocker.patch("app.routes.deals_routes.log_activity")
        alert = mocker.patch("app.routes.deals_routes.alerts.alert_deal_id")
        res = await deals_routes.add_deal(None, {**TestCleanDeal.full, "source_url": "https://economictimes.com/a"}, ADMIN)
        params = execute.call_args.args[1]
        assert params[1] == f"manual|{res['id']}" and params[13][0]["url"] == "https://economictimes.com/a"
        alert.assert_awaited_once_with(res["id"])


class TestNotifications:
    async def test_list_is_own_and_counts_unread(self, mocker):
        many = mocker.patch("app.routes.notifications_routes.db.query_many", return_value=[{"id": "n"}])
        mocker.patch("app.routes.notifications_routes.db.query_one", return_value={"n": 3})
        res = await notifications_routes.list_notifications(limit=999, user=ADMIN)
        assert res == {"data": [{"id": "n"}], "unread": 3}
        assert many.call_args.args[1] == [ADMIN.id, 50]

    async def test_read_other_users_notification_is_not_found(self, mocker):
        mocker.patch("app.routes.notifications_routes.db.query_one", return_value=None)
        with pytest.raises(HTTPException) as e:
            await notifications_routes.read_one(DID, ADMIN)
        assert e.value.status_code == 404
