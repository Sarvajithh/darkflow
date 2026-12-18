from datetime import date, timedelta

from core import day as dy
from core.timeutil import local_at, to_iso
from helpers import CONFIG, SKUS

TD = CONFIG["twin_day"]
STORE = {"store_id": "DS-TEST", "lat": 28.5, "lon": 77.2, "route_min": 60}


def week(bands_by_day: list[str]) -> list[dict]:
    days = []
    for i, band in enumerate(bands_by_day):
        d = (date(2025, 12, 20) + timedelta(days=i)).isoformat()
        rows = {to_iso(local_at(d, f"{h:02d}:00")): {"fog_band": band if 2 <= h <= 9 else "none", "temp_c": 12.0}
                for h in range(24)}
        days.append({"date": d, "plan": rows, "recheck": rows, "actual": rows})
    return days


def test_take_fefo_versus_newest_first():
    old = dy.batch("MILK-TONED-500", 5, local_at("2025-12-20", "10:00"), "old")
    new = dy.batch("MILK-TONED-500", 5, local_at("2025-12-21", "10:00"), "new")
    assert dy.take([old, new], 3, newest_first=False) == 0 and old["qty"] == 2
    assert dy.take([old, new], 3, newest_first=True) == 0 and new["qty"] == 2
    assert dy.take([old, new], 10, newest_first=False) == 6  # only 4 left


def test_baseline_orders_up_to_last_week_plus_safety():
    on_hand = [dy.batch("MILK-TONED-500", 20, local_at("2025-12-21", "10:00"), "x")]
    assert dy.baseline_order([100.0] * 7, on_hand, TD) == 90  # 100 x 1.1 - 20


def test_holds_remove_the_phantom_stock_cost():
    assert dy.checkout_cost(500, CONFIG, holds=True)["cash_rs"] == 0
    without = dy.checkout_cost(500, CONFIG, holds=False)
    assert without["oversold"] == 500 * TD["phantom_order_share"]
    assert without["cash_rs"] > 0 and without["goodwill_rs"] > 0  # penalty kept out of cash


def test_clear_days_send_every_truck_at_the_regular_time():
    res = dy.simulate_city([STORE], week(["none"] * 4), SKUS, CONFIG)
    assert len(res) == 2  # two warm-up days dropped
    for r in res:
        assert r["worlds"]["full"]["truck"]["option"] == "regular"
        assert r["savings"]["night_trucks"] == 0
        assert set(r["savings"]) == {"shelf_planner", "night_trucks", "rider_dispatch", "safe_checkout", "total"}


def test_store_without_software_never_marks_down():
    res = dy.simulate_city([STORE], week(["dense"] * 4), SKUS, CONFIG)
    assert all(r["worlds"]["none"]["discount_rs"] == 0 for r in res)


def test_same_inputs_same_answer():
    a = dy.simulate_city([STORE], week(["none", "dense", "dense"]), SKUS, CONFIG, warmup_days=1)
    b = dy.simulate_city([STORE], week(["none", "dense", "dense"]), SKUS, CONFIG, warmup_days=1)
    assert [r["savings"] for r in a] == [r["savings"] for r in b]


def test_live_truck_decisions_are_used_not_remade():
    days = week(["none", "none", "dense"])
    forced = {days[2]["date"]: {"DS-TEST": {"name": "early", "depart_local": "03:30"}}}
    res = dy.simulate_city([STORE], days, SKUS, CONFIG, departures=forced)
    assert res[-1]["worlds"]["full"]["truck"]["option"] == "early"
    assert res[-1]["worlds"]["shelf"]["truck"]["option"] == "regular"


def test_a_store_can_carry_its_own_fog():
    days = week(["none", "none", "none"])
    dense = week(["dense"] * 3)[2]["actual"]
    days[2]["stores"] = {"DS-TEST": {"plan": dense, "recheck": dense, "actual": dense}}
    res = dy.simulate_city([STORE], days, SKUS, CONFIG)
    assert res[-1]["dense_fog_hours"] == 8


def test_headline_is_cash_and_penalties_are_kept_apart():
    res = dy.simulate_city([STORE], week(["dense"] * 4), SKUS, CONFIG)
    for r in res:
        for w in r["worlds"].values():
            assert w["cash_rs"] == round(sum(w[k] for k in dy.CASH_BUCKETS), 2)
            assert "goodwill_rs" not in dy.CASH_BUCKETS and "safety_rs" not in dy.CASH_BUCKETS
        assert set(r["orders_kept"]) == set(r["savings"]) == set(r["goodwill"])


def test_trucks_drive_through_route_fog_when_the_store_has_a_route():
    days = week(["none"] * 3)
    dense = week(["dense"] * 3)[2]["actual"]
    days[2]["stores"] = {"DS-TEST": {"road": {"P1": dense, "P2": dense}}}
    store = dict(STORE, route_points=["P1", "P2"], route_min=100)
    regular = {days[2]["date"]: {"DS-TEST": {"name": "regular", "depart_local": "04:30"}}}
    foggy = dy.simulate_city([store], days, SKUS, CONFIG, departures=regular)[-1]
    clear = dy.simulate_city([dict(STORE, route_min=100)], week(["none"] * 3), SKUS, CONFIG, departures=regular)[-1]
    # Same store fog (none), same departure: only the road fog differs, and it makes the truck late.
    assert foggy["worlds"]["full"]["truck"]["ready"] > clear["worlds"]["full"]["truck"]["ready"]


def test_riders_only_carry_orders_the_shelf_filled():
    # A regular truck on a dense-fog morning arrives stale, so the no-Darkflow store fills fewer orders.
    r = dy.simulate_city([STORE], week(["dense"] * 4), SKUS, CONFIG)[-1]
    assert r["worlds"]["none"]["orders"] < r["worlds"]["full"]["orders"]
    # Its riders are judged on those orders, not on the orders Darkflow's fuller shelf filled.
    assert r["riders"]["baseline"]["late_orders"] <= r["riders"]["baseline_on_darkflow_orders"]["late_orders"]
