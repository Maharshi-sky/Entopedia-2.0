"""Pest Vision suggests products made for the identified pest, and product names imply target pests."""
import pytest

from app.routes import pest_vision_routes as pv
from app.services.product_pests import infer_target_pests, with_inferred


class TestInferTargetPests:
    @pytest.mark.parametrize("name,expected", [
        ("Mortein 2-in-1 Mosquito and Cockroach Killer", ["Mosquito", "Cockroach"]),
        ("Kala Hit", ["Cockroach"]),
        ("HIT Anti Roach Gel", ["Cockroach"]),
        ("Good knight Fabric Roll-on Machhar repellent", ["Mosquito"]),
        ("Bed Bug Killer Spray", ["Bed bug"]),
        ("Fruit Fly Trap", ["Fruit fly"]),
        ("Fly and Fruit Fly Trap", ["Fruit fly", "Fly"]),
        ("Rat Glue Pad", ["Rodent"]),
        ("Good Knight Advanced Fast Card", ["Mosquito"]),
        ("Itch Relief Spray Fast Relief from Itching Due To Insect Bites", []),
        ("Anti-dandruff shampoo", []),
    ])
    def test_reads_pests_from_the_name(self, name, expected):
        assert infer_target_pests(name) == expected

    def test_given_pests_win(self):
        assert with_inferred(["Ant"], "Mosquito coil") == ["Ant"]
        assert with_inferred([], "Mosquito coil") == ["Mosquito"]
        assert with_inferred(None, None) == []


class TestRelatedProducts:
    async def test_filters_by_pest_type_and_ranks_by_actives(self, monkeypatch):
        seen = {}

        async def fake_query_many(sql, params):
            seen["sql"], seen["params"] = sql, params
            return [{"id": "p1", "name": "Roach gel"}]

        monkeypatch.setattr(pv.db, "query_many", fake_query_many)
        profile = pv.SPECIES_PROFILES["Periplaneta americana"]
        out = await pv.related_products(profile)
        assert out == [{"id": "p1", "name": "Roach gel"}]
        assert "target_pests" in seen["sql"]
        assert seen["params"] == ["Cockroach", profile["recommended_actives"]]

    def test_pick_drops_other_pests_dedupes_and_ranks_named_first(self):
        rows = [
            {"id": "1", "name": "All-in-One Insect Spray"},
            {"id": "2", "name": "Cockroach Killer Bait Gel"},
            {"id": "3", "name": "Rat Glue Trap"},
            {"id": "4", "name": "rat glue  trap"},
            {"id": "5", "name": "Ultrasonic Repeller for Mosquito"},
        ]
        assert [r["id"] for r in pv.pick_products(rows, "Rodent")] == ["3", "1"]
        assert len(pv.pick_products([{"id": str(i), "name": f"Roach gel {i}"} for i in range(9)], "Cockroach")) == 4

    async def test_saved_products_are_replaced_and_unidentified_get_none(self, monkeypatch):
        async def fake_related(profile):
            return [{"id": "fresh", "pest": profile["pest_type"]}]

        monkeypatch.setattr(pv, "related_products", fake_related)
        old = {"in_library": True, "species": "Cimex lectularius", "related_products": [{"id": "stale"}]}
        assert (await pv.with_products(old))["related_products"] == [{"id": "fresh", "pest": "Bed bug"}]
        unlisted = {"in_library": False, "species": None, "related_products": [{"id": "stale"}]}
        assert "related_products" not in await pv.with_products(unlisted)

    async def test_db_error_gives_no_products(self, monkeypatch):
        async def broken(sql, params):
            raise RuntimeError("down")

        monkeypatch.setattr(pv.db, "query_many", broken)
        assert await pv.related_products(pv.SPECIES_PROFILES["Cimex lectularius"]) == []
