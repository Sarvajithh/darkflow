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
    assert dy.checkout_cost(500, CONFIG, holds=True) == 0
    assert dy.checkout_cost(500, CONFIG, holds=False) > 0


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
