import random

from core.geo import corridor, haversine_km, point_near
from core.orders import basket, new_order
from core.rider_supply import book_riders, clear_day_shifts, late_order_rs, login_factor, plan_hours
from core.seeding import clear_day_orders, initial_riders
from helpers import CONFIG, SKUS, STORES

R = CONFIG["riders"]
LATE = late_order_rs(R, CONFIG["trucks"]["rush_orders"])


def test_fog_cold_and_dawn_reduce_logins():
    clear = login_factor(12, "none", 15.0, R)
    worst = login_factor(5, "very_dense", 3.0, R)
    assert clear == 0.92
    assert round(worst, 3) == round(0.92 * R["login"]["fog"]["very_dense"] * 0.85 * 0.85, 3)


def test_fog_hour_needs_more_riders_and_gets_fewer():
    riders = [{"shift_start": 0, "shift_end": 24}] * 6
    clear, fog = plan_hours([
        {"hour": "h1", "local_hour": 12, "orders": 10, "fog_band": "none", "temp_c": 15.0},
        {"hour": "h2", "local_hour": 6, "orders": 10, "fog_band": "dense", "temp_c": 4.0},
    ], riders, R, LATE)
    assert fog["required"] > clear["required"]
    assert fog["expected"] < clear["expected"]
    assert fog["incentive"] and not clear["incentive"]


def test_riders_seeded_near_store_and_staffed_for_a_clear_day():
    shifts = clear_day_shifts(clear_day_orders(list(SKUS.values()), CONFIG), R)
    riders = initial_riders(STORES, shifts)
    store = next(s for s in STORES if s["store_id"] == "DS-SAKET")
    mine = [r for r in riders if r["store_id"] == "DS-SAKET"]
    assert len(mine) == len(shifts)
    assert all(haversine_km(r["lat"], r["lon"], store["lat"], store["lon"]) <= 2.6 for r in mine)
    # Clear day, every hour: riders who show up can carry that hour's typical orders.
    orders = clear_day_orders(list(SKUS.values()), CONFIG)
    rows = plan_hours([{"hour": str(h), "local_hour": h, "orders": orders[h], "fog_band": "none", "temp_c": 15.0}
                       for h in range(24)], mine, R, LATE)
    assert not any(row["incentive"] for row in rows)
    assert all(b - a <= R["shift_hours"] for a, b in shifts)


def test_riders_booked_only_when_worth_the_incentive():
    assert book_riders(2.7, orders_per_rider=2.5, late_rs=40, r=R) == 2
    assert book_riders(0.6, orders_per_rider=2.5, late_rs=40, r=R) == 0   # no part-riders
    assert book_riders(3.0, orders_per_rider=0.5, late_rs=40, r=R) == 0   # not worth the incentive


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
