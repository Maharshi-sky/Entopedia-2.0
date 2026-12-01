import pytest
from fastapi import HTTPException

from app.middleware.auth import AuthUser
from app.routes import deliverable_routes as routes

PAGE = {"title": "Cover", "points": ["12 patents"], "sources": ["Patent Sheet Analyser"]}
USER = AuthUser(id="11111111-1111-1111-1111-111111111111", email="a@b.c", role="marketing")
OTHER = AuthUser(id="22222222-2222-2222-2222-222222222222", email="d@e.f", role="marketing")
ADMIN = AuthUser(id="33333333-3333-3333-3333-333333333333", email="g@h.i", role="admin")
DID = "44444444-4444-4444-4444-444444444444"


class TestCleanPages:
    def test_keeps_title_points_and_sources(self):
        assert routes._clean_pages([PAGE]) == [PAGE]

    @pytest.mark.parametrize("bad", [[], "x", [{"title": "t"}], [{"title": 1, "points": [], "sources": []}]])
    def test_rejects_malformed_pages(self, bad):
        with pytest.raises(HTTPException) as e:
            routes._clean_pages(bad)
        assert e.value.status_code == 400

    def test_rejects_too_many_pages(self):
        with pytest.raises(HTTPException):
            routes._clean_pages([PAGE] * (routes.MAX_PAGES + 1))


class TestSave:
    async def test_saves_and_logs(self, mocker):
        execute = mocker.patch("app.routes.deliverable_routes.db.execute")
        log = mocker.patch("app.routes.deliverable_routes.log_activity")
        res = await routes.save_deliverable(
            None, {"template": "teardown", "title": " Teardown · 25 Nov ", "pages": [PAGE]}, USER
        )
        assert res["title"] == "Teardown · 25 Nov" and res["page_count"] == 1
        params = execute.call_args.args[1]
        assert params[1:4] == ["teardown", "Teardown · 25 Nov", USER.id]
        assert params[4] == {"pages": [PAGE]}
        log.assert_awaited_once()

    async def test_rejects_unknown_template(self):
        with pytest.raises(HTTPException) as e:
            await routes.save_deliverable(None, {"template": "nope", "title": "x", "pages": [PAGE]}, USER)
        assert e.value.status_code == 400


class TestDelete:
    async def test_only_creator_or_admin(self, mocker):
        mocker.patch("app.routes.deliverable_routes.db.query_one", return_value={"created_by": USER.id})
        execute = mocker.patch("app.routes.deliverable_routes.db.execute")
        mocker.patch("app.routes.deliverable_routes.log_activity")
        with pytest.raises(HTTPException) as e:
            await routes.delete_deliverable(DID, None, OTHER)
        assert e.value.status_code == 403
        assert (await routes.delete_deliverable(DID, None, ADMIN)) == {"deleted": True}
        assert (await routes.delete_deliverable(DID, None, USER)) == {"deleted": True}
        assert execute.await_count == 2

    async def test_bad_id_is_not_found(self):
        with pytest.raises(HTTPException) as e:
            await routes.get_deliverable("not-a-uuid")
        assert e.value.status_code == 404
