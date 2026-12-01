from app.routes.competitor_routes import unique_variant_labels


def test_repeated_labels_get_price_or_number():
    out = unique_variant_labels([
        {"pack_size": "Pack of 2", "price": 269, "product_link": "a"},
        {"pack_size": "Pack of 2", "price": 507, "product_link": "b"},
        {"pack_size": "45ml x 3", "price": None},
        {"pack_size": "45ml x 3", "price": None},
        {"pack_size": "700ml", "price": 292.5},
    ])
    assert [v["pack_size"] for v in out] == [
        "Pack of 2 · ₹269", "Pack of 2 · ₹507", "45ml x 3", "45ml x 3 (2)", "700ml",
    ]
    assert out[1]["product_link"] == "b"


def test_same_label_and_price_still_unique():
    out = unique_variant_labels([{"pack_size": "1 count", "price": 105}, {"pack_size": "1 count", "price": 105}])
    assert [v["pack_size"] for v in out] == ["1 count · ₹105", "1 count · ₹105 (2)"]


def test_leaves_non_lists_alone():
    assert unique_variant_labels(None) is None
