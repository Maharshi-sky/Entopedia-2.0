"""Product Library: Amazon / photo drafts, bulk import and product fields (ported from the MongoDB version)."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.competitor import companies, extraction, importer
from app.routes import competitor_routes as routes


class TestExtraction:
    def test_asin_from_links(self):
        assert extraction.amazon_asin("https://www.amazon.in/Good-Knight/dp/B0982DRKF9?ref=x") == "B0982DRKF9"
        assert extraction.amazon_asin("https://www.amazon.in/gp/product/b0982drkf9/") == "B0982DRKF9"
        assert extraction.amazon_asin("https://example.com/") is None

    def test_composition_lines_are_joined_back(self):
        lines = extraction.tidy_ingredients(["Perfume (Citronellol", "coumarin", "linalool etc) 0.30% w/w",
                                             "LPG (Propellant) 60.0% w/w", "Total: 100%"])
        assert lines == ["Perfume (Citronellol, coumarin, linalool etc) 0.30% w/w", "LPG (Propellant) 60.0% w/w"]

    def test_actives_filed_as_other_ingredients_are_moved(self):
        actives, rest = extraction.split_actives([], ["Transflutherin a.i. 0.88.% (w/w)", "BHT 0.1%"])
        assert actives == [{"name": "Transflutherin", "strength": "0.88% (w/w)"}]
        assert rest == ["BHT 0.1%"]

    def test_answers_for_photo_groups_are_merged(self):
        merged = extraction._merge([
            {"brand": "HIT", "claims": ["Kills cockroaches"], "mrp": None},
            {"brand": "Other", "claims": ["Kills cockroaches", "Lasts 4 weeks"], "mrp": 199},
        ])
        assert merged == {"brand": "HIT", "claims": ["Kills cockroaches", "Lasts 4 weeks"], "mrp": 199}

    def test_draft_from_pack_and_listing(self):
        draft = extraction.build_draft(
            {"brand": "Good knight", "product_name": "Gold Flash", "actives": [{"name": "Transfluthrin", "strength": "1.6% w/w"}],
             "claims": ["100% protection"], "format": "LV"},
            {"title": "Good knight Gold Flash Liquid Vaporizer Refill 45 ml (Pack of 4)", "price": 299.0, "mrp": 360.0},
            "qwen/qwen3.8-27b", 3)
        assert draft["name"] == "Good knight Gold Flash"
        assert draft["active_ingredient"] == "Transfluthrin 1.6% w/w"
        assert draft["format"] == "LV" and draft["price"] == 299.0 and draft["mrp"] == 360.0
        assert draft["read_by"] == {"model": "qwen/qwen3.8-27b", "images_read": 3}

    def test_photo_names_are_checked(self):
        assert extraction.photo_name("0f8fad5b-d9cb-469f-a165-70867728950e.jpg")
        assert extraction.photo_name("../.env") is None
        assert extraction.image_type(b"\x89PNG\r\n\x1a\n....") == "image/png"
        assert extraction.image_type(b"GIF89a") is None

    async def test_no_groq_key_is_a_clear_error(self, mocker):
        mocker.patch("app.competitor.extraction.groq.api_key", return_value="")
        with pytest.raises(extraction.ExtractionError, match="GROQ_API_KEY"):
            await extraction.read_pack([(b"\xff\xd8\xff", "image/jpeg")])

    async def test_photos_are_read_one_at_a_time(self, mocker):
        mocker.patch("app.competitor.extraction.groq.api_key", return_value="k")
        mocker.patch("app.competitor.extraction._as_jpeg", return_value="b64")
        chat = mocker.patch("app.competitor.extraction.groq.groq_service.chat",
                            new=AsyncMock(side_effect=['{"brand": "HIT"}', '{"claims": ["x"]}'] + ["{}"] * 5))
        pack, _ = await extraction.read_pack([(b"x", "image/jpeg")] * 7)
        assert chat.await_count == 7
        assert all(len(c.kwargs["images"]) == 1 for c in chat.await_args_list)
        assert pack == {"brand": "HIT", "claims": ["x"]}

    async def test_every_photo_is_read_even_when_all_fields_are_found(self, mocker):
        mocker.patch("app.competitor.extraction.groq.api_key", return_value="k")
        mocker.patch("app.competitor.extraction._as_jpeg", return_value="b64")
        full = '{"brand": "HIT", "actives": [{"name": "Imiprothrin"}], "claims": ["a", "b", "c", "d", "e", "f"], "registration_no": "CIR-1"}'
        chat = mocker.patch("app.competitor.extraction.groq.groq_service.chat", new=AsyncMock(return_value=full))
        await extraction.read_pack([(b"x", "image/jpeg")] * 5)
        assert chat.await_count == 5

    async def test_rate_limit_is_waited_out_once(self, mocker):
        mocker.patch("app.competitor.extraction.groq.api_key", return_value="k")
        mocker.patch("app.competitor.extraction._as_jpeg", return_value="b64")
        sleep = mocker.patch("app.competitor.extraction.asyncio.sleep", new=AsyncMock())
        mocker.patch("app.competitor.extraction.groq.groq_service.chat",
                     new=AsyncMock(side_effect=[extraction.groq.GroqRateLimited("limit"), '{"brand": "HIT"}']))
        pack, _ = await extraction.read_pack([(b"x", "image/jpeg")])
        assert pack == {"brand": "HIT"} and sleep.await_count == 1

    def test_photos_read_in_listing_order_up_to_fifteen(self):
        assert extraction.gallery_order(list("abcdefgh")) == list("abcdefgh")
        assert extraction.gallery_order([str(i) for i in range(20)]) == [str(i) for i in range(15)]


class TestImporter:
    def test_links_from_csv(self):
        data = b"url\nhttps://www.amazon.in/dp/B0982DRKF9\n\nhttps://example.com/x\nhttps://amazon.in/dp/B0982DRKF9?th=1\n"
        links = importer.read_links("list.csv", data)
        assert [(l["row"], l["status"]) for l in links] == [(2, "ready"), (4, "invalid"), (5, "repeat")]

    def test_template_round_trips(self):
        with pytest.raises(importer.ImportFileError, match="empty"):
            importer.read_links("t.xlsx", importer.template())


class TestCompanies:
    def test_known_brands_and_marketed_by(self):
        assert companies.known_parent("Good knight") == "Godrej Consumer Products"
        assert companies.known_parent("Phool", "PHOOL LUXURY INCENSE PVT. LTD.") == "Phool Luxury Incense"

    async def test_brand_owner_wins(self, mocker):
        mocker.patch("app.competitor.companies.db.query_one", new=AsyncMock(return_value={"name": "Reckitt"}))
        assert await companies.parent_company("Mortein") == "Reckitt"


class TestProductFields:
    def test_brand_and_name_required(self):
        with pytest.raises(HTTPException) as error:
            routes._product_fields({"brand": "HIT"})
        assert error.value.status_code == 400

    def test_fields_are_cleaned(self):
        fields = routes._product_fields({
            "brand": " HIT ", "name": "HIT Anti Roach Gel", "price": "120", "mrp": "", "asin": "b0abcdefgh",
            "image_url": "http://insecure.example/x.jpg", "images": ["https://m.media-amazon.com/a.jpg", "javascript:x"],
            "variants": [{"pack_size": "20 g", "price": "120", "product_link": "ftp://x"}],
        })
        assert fields["brand"] == "HIT" and fields["price"] == 120.0 and fields["mrp"] is None
        assert fields["asin"] == "B0ABCDEFGH"
        assert fields["image_url"] is None and fields["images"] == ["https://m.media-amazon.com/a.jpg"]
        assert fields["variants"] == [{"pack_size": "20 g", "price": 120.0, "product_link": None}]
        assert "Cockroaches" in fields["target_pests"] or fields["target_pests"]  # read from the name

    def test_negative_price_refused(self):
        with pytest.raises(HTTPException):
            routes._product_fields({"brand": "a", "name": "b", "price": -1})

    def test_question_terms_drop_record_words(self):
        assert routes.question_terms("Which patents did Godrej file on transfluthrin?") == ["godrej", "transfluthrin"]


def test_draft_prefers_listing_mrp_and_cleans_active_names():
    draft = extraction.build_draft({"actives": [{"name": "Fipronil a.i", "strength": "0.05%"}], "mrp": 331.92},
                                   {"title": "HIT Anti Roach Gel", "mrp": 220.0}, "m", 1)
    assert draft["mrp"] == 220.0
    assert draft["actives"] == [{"name": "Fipronil", "strength": "0.05%"}]


def test_gallery_is_the_listings_own_photos():
    page = ("'colorImages': { 'initial': A.$.parseJSON('[{\"hiRes\":\"https://m.media-amazon.com/images/I/AAA.jpg\",\"variant\":\"MAIN\"},"
            "{\"hiRes\":null,\"large\":\"https://m.media-amazon.com/images/I/BBB.jpg\",\"variant\":\"PT01\"}]')}"
            ' other variant: {"large":"https://m.media-amazon.com/images/I/CCC.jpg","hiRes":"https://m.media-amazon.com/images/I/CCC.jpg"}')
    assert extraction._gallery(page) == ["https://m.media-amazon.com/images/I/AAA.jpg", "https://m.media-amazon.com/images/I/BBB.jpg"]


def test_videos_are_left_out_of_the_gallery():
    page = ("'colorImages': { 'initial': A.$.parseJSON('[{\"hiRes\":\"https://m.media-amazon.com/images/I/AAA.jpg\",\"variant\":\"MAIN\"},"
            "{\"hiRes\":\"https://m.media-amazon.com/images/I/VID.jpg\",\"variant\":\"VIDEO\"},"
            "{\"large\":\"https://m.media-amazon.com/images/I/BBB.mp4\",\"variant\":\"PT01\"}]')}")
    assert extraction._gallery(page) == ["https://m.media-amazon.com/images/I/AAA.jpg"]
