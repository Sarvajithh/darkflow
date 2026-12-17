import random

from core.geo import corridor, haversine_km, point_near
from core.orders import basket, new_order
from core.rider_supply import login_factor, plan_hours
from core.seeding import initial_riders
from helpers import CONFIG, SKUS, STORES

R = CONFIG["riders"]


def test_fog_cold_and_dawn_reduce_logins():
    clear = login_factor(12, "none", 15.0, R)
    worst = login_factor(5, "very_dense", 3.0, R)
    assert clear == 0.92
    assert round(worst, 3) == round(0.92 * 0.6 * 0.85 * 0.85, 3)


def test_fog_hour_needs_more_riders_and_gets_fewer():
    riders = [{"shift_start": 0, "shift_end": 24}] * 6
    clear, fog = plan_hours([
        {"hour": "h1", "local_hour": 12, "orders": 10, "fog_band": "none", "temp_c": 15.0},
        {"hour": "h2", "local_hour": 6, "orders": 10, "fog_band": "dense", "temp_c": 4.0},
    ], riders, R)
    assert fog["required"] > clear["required"]
    assert fog["expected"] < clear["expected"]
    assert fog["incentive"] and not clear["incentive"]


def test_riders_seeded_near_store_with_dawn_gap():
    riders = initial_riders(STORES, 8)
    store = next(s for s in STORES if s["store_id"] == "DS-SAKET")
    mine = [r for r in riders if r["store_id"] == "DS-SAKET"]
    assert len(mine) == 8 and len(riders) == 40
    assert all(haversine_km(r["lat"], r["lon"], store["lat"], store["lon"]) <= 2.6 for r in mine)
    assert not any(r["shift_start"] <= 5 < r["shift_end"] for r in mine)  # nobody on shift at 05:00


def test_point_near_and_corridor():
    rng = random.Random(1)
    for _ in range(200):
        lat, lon = point_near(rng, 28.5, 77.2, 3.0)
        assert haversine_km(28.5, 77.2, lat, lon) <= 3.01
    assert corridor(28.5, 77.2, 28.52, 77.2) == "N"
    assert corridor(28.5, 77.2, 28.5, 77.23) == "E"
    assert corridor(28.5, 77.2, 28.47, 77.2) == "S"


def test_new_order_shape():
    rng = random.Random(3)
    store = next(s for s in STORES if s["store_id"] == "DS-SAKET")
    weights = {sid: 1.0 for sid in SKUS}
    from datetime import datetime, timezone
    o = new_order(store, datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc), rng, weights, SKUS,
                  CONFIG["order_generator"])
    assert o["items"] == sum(l["qty"] for l in o["lines"]) >= 1
    assert o["status"] == "queued" and o["corridor"] in "NESW"
    assert sum(basket(random.Random(0), {"A": 1.0, "B": 0.0}, 5).values()) == 5
    assert basket(random.Random(0), {"A": 1.0, "B": 0.0}, 5) == {"A": 5}
