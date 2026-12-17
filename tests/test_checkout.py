from datetime import datetime, timezone

from core.checkout import cart_value, clean_cart, count_correction, hold_seconds, hold_until
from helpers import CONFIG, SKUS


def test_cart_merges_repeated_products():
    lines, errors = clean_cart([{"sku_id": "MILK-TONED-500", "qty": 1}, {"sku_id": "MILK-TONED-500", "qty": 2}],
                               SKUS, 25)
    assert errors == [] and lines == [{"sku_id": "MILK-TONED-500", "qty": 3}]


def test_bad_carts_are_rejected_whole():
    _, errors = clean_cart([{"sku_id": "MILK-TONED-500", "qty": 1}, {"sku_id": "NOPE", "qty": 1}], SKUS, 25)
    assert errors == ["unknown sku 'NOPE'"]
    assert clean_cart([{"sku_id": "MILK-TONED-500", "qty": 0}], SKUS, 25)[1]
    assert clean_cart([{"sku_id": "MILK-TONED-500", "qty": "two"}], SKUS, 25)[1]
    assert clean_cart([], SKUS, 25)[1] == ["empty cart"]
    many = [{"sku_id": s, "qty": 1} for s in SKUS]
    assert "too many" in clean_cart(many, SKUS, 5)[1][0]


def test_cart_value():
    assert cart_value([{"sku_id": "MILK-TONED-500", "qty": 2}], SKUS) == 60


def test_hold_time_is_clamped():
    assert hold_seconds(None, CONFIG) == 600
    assert hold_seconds(5, CONFIG) == 30
    assert hold_seconds(5000, CONFIG) == 900
    now = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    assert hold_until(now, 600) == "2026-12-18T10:10:00Z"


def test_count_finds_extra_units():
    assert count_correction(system_qty=10, counted=12, available=4) == \
        {"diff": 2, "available_change": 2, "reserved_at_risk": 0}


def test_missing_units_come_out_of_available_first():
    assert count_correction(system_qty=10, counted=7, available=5) == \
        {"diff": -3, "available_change": -3, "reserved_at_risk": 0}


def test_missing_more_than_available_flags_paid_orders_at_risk():
    assert count_correction(system_qty=10, counted=2, available=3) == \
        {"diff": -8, "available_change": -3, "reserved_at_risk": 5}
