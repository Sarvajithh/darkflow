from datetime import timedelta

from core import trucks as tk
from core.timeutil import local_at, to_iso
from helpers import CONFIG, SKUS

T = CONFIG["trucks"]
SLOW = CONFIG["fog_travel_slowdown"]
DAY = "2026-12-19"
NO_RUSH = {"hours": [], "factor": 1.0}


def weather(bands_by_hour: dict) -> dict:
    """One route point 'P' with a fog band per IST hour."""
    return {"P": {to_iso(local_at(DAY, f"{h:02d}:00")): {"fog_band": b} for h, b in bands_by_hour.items()}}


def test_local_at_converts_ist_to_utc():
    assert to_iso(local_at(DAY, "04:30")) == "2026-12-18T23:00:00Z"


def test_drive_uses_fog_where_the_truck_is_at_that_time():
    w = weather({4: "none", 5: "very_dense"})
    early = tk.drive(60, ["P"], local_at(DAY, "04:00"), w, SLOW, NO_RUSH)
    late = tk.drive(60, ["P"], local_at(DAY, "05:00"), w, SLOW, NO_RUSH)
    assert early["minutes"] == 60 and early["worst_band"] == "none"
    assert late["minutes"] == 60 * 2.8 and late["very_dense_min"] == 60 * 2.8


def test_early_truck_outruns_fog_that_builds_behind_it():
    w = {f"P{k}": weather({4: "none", 5: "dense", 6: "dense"})["P"] for k in range(4)}
    d = tk.drive(60, ["P0", "P1", "P2", "P3"], local_at(DAY, "04:00"), w, SLOW, NO_RUSH)
    assert d["worst_band"] == "none" and d["minutes"] == 60  # every stretch done before 05:00


RO = T["rush_orders"]


def test_fresh_shortfall_grows_as_leftover_runs_out():
    per_sku = {"MILK": {"leftover": 20, "hourly": [30, 30, 30]}, "BREAD": {"leftover": 60, "hourly": [10, 10, 10]}}
    short = tk.fresh_shortfall(per_sku, 3)
    assert short[0] == 10 / 40          # milk short by 10 of 40 fresh units wanted
    assert short[1] == 30 / 40          # milk empty, bread still covered
    assert short[2] == 30 / 40


def test_on_time_truck_loses_nothing_late_truck_loses_more_each_hour():
    mornings = tk.simulate_mornings([30, 30, 30], RO, seed=1)
    full_short = [1.0, 1.0, 1.0]
    assert sum(tk.lost_order_costs(mornings, 0.0, full_short, RO)) == 0
    one = sum(tk.lost_order_costs(mornings, 1.0, full_short, RO))
    two = sum(tk.lost_order_costs(mornings, 2.0, full_short, RO))
    assert 0 < one < two
    # Expected loss per hour: 30 orders x 60% need fresh x 50% give up x (18% of Rs 180 + Rs 40)
    expected = 30 * 0.6 * 0.5 * (0.18 * 180 + 40)
    assert abs(one / RO["simulations"] - expected) / expected < 0.1


def test_well_stocked_fresh_shelf_means_late_truck_costs_nothing():
    mornings = tk.simulate_mornings([30, 30], RO, seed=1)
    assert sum(tk.lost_order_costs(mornings, 2.0, [0.0, 0.0], RO)) == 0


def test_saving_range_compares_the_same_mornings():
    base = {"_samples": [100.0, 200.0, 300.0, 400.0]}
    chosen = {"_samples": [50.0, 150.0, 250.0, 350.0]}
    assert tk.saving_range(base, chosen) == (50.0, 50.0)  # same customers, so the saving is certain


def test_rejection_from_long_transit_and_short_shelf_life():
    procured = local_at(DAY, "03:00")
    lines = {"MILK-TONED-500": {"qty": 100}}
    ok = tk.rejection(120, procured + timedelta(hours=3), procured, lines, SKUS, T)
    assert ok["value_rs"] == 0 and ok["share"] == 0
    slow = tk.rejection(210, procured + timedelta(hours=5), procured, lines, SKUS, T)  # 1 h over safe
    assert slow["share"] == T["reject_share_per_hour_over"]
    stale = tk.rejection(60, procured + timedelta(hours=30), procured, lines, SKUS, T)  # 48 h milk, 18 h left
    assert stale["refused_lines"] == ["MILK-TONED-500"] and stale["value_rs"] == 100 * 26


def opts(early, regular, wait):
    return {"early": {"option": "early", "total_rs": early}, "regular": {"option": "regular", "total_rs": regular},
            "wait": {"option": "wait", "total_rs": wait}}


def test_early_slots_go_to_trucks_that_gain_most():
    chosen = tk.assign({"A": opts(300, 900, 5000), "B": opts(300, 1800, 5000),
                        "C": opts(300, 1200, 5000), "D": opts(300, 0, 5000)}, slots=2)
    assert {k for k, c in chosen.items() if c["option"] == "early"} == {"B", "C"}
    assert chosen["A"]["option"] == "regular" and chosen["D"]["option"] == "regular"


def test_recheck_only_lets_booked_trucks_go_early():
    chosen = tk.assign({"A": opts(300, 900, 5000), "B": opts(300, 1800, 5000)}, slots=2, allowed_early={"A"})
    assert chosen["A"]["option"] == "early" and chosen["B"]["option"] == "regular"


def test_clear_night_nobody_pays_for_early():
    chosen = tk.assign({"A": opts(300, 0, 4000), "B": opts(300, 0, 4000)}, slots=2)
    assert all(c["option"] == "regular" for c in chosen.values())


def test_best_per_option_keeps_cheapest_wait_time():
    costs = [{"option": "wait", "total_rs": 900}, {"option": "wait", "total_rs": 400},
             {"option": "regular", "total_rs": 700}]
    assert tk.best_per_option(costs)["wait"]["total_rs"] == 400


FH = CONFIG["trucks"]["freshness_hit"]
RO = CONFIG["trucks"]["rush_orders"]


def test_stale_stock_counts_road_time_plus_waiting_past_regular_pickup():
    t = CONFIG["trucks"]
    regular = local_at("2026-12-20", "04:30")
    assert tk.hours_over_safe(90, regular, regular, t) == 0                   # normal clear morning
    assert tk.hours_over_safe(90, regular - timedelta(hours=1), regular, t) == 0  # early: no waiting
    assert tk.hours_over_safe(180, regular, regular, t) == 0.5                # crawled through fog
    assert tk.hours_over_safe(90, regular + timedelta(hours=4), regular, t) == 3.0  # waited 4 h


def test_sales_drop_ramps_from_zero_with_no_cliff():
    assert tk.sales_drop(0, FH) == 0
    assert tk.sales_drop(1 / 60, FH) < 0.01                   # one minute over costs almost nothing
    assert tk.sales_drop(1, FH) == FH["drop_after_1h"]
    assert tk.sales_drop(FH["hours_to_cap"], FH) == FH["sales_drop_cap"]
    assert tk.sales_drop(100, FH) == FH["sales_drop_cap"]


def test_orders_after_counts_only_the_rest_of_the_day():
    day = [10.0] * 5
    assert tk.orders_after(day, 0) == 50
    assert tk.orders_after(day, 2.5) == 25
    assert tk.orders_after(day, 9) == 0


def test_day_quality_is_zero_when_fresh_and_grows_when_stale():
    lines = {"MILK-TONED-500": {"qty": 100}, "BUTTER-100": {"qty": 10}}
    fresh = tk.day_quality(0, 400, lines, SKUS, 1.0, [], RO, FH)
    assert fresh["total_rs"] == 0
    stale = tk.day_quality(2, 400, lines, SKUS, 1.0, [], RO, FH)
    staler = tk.day_quality(4, 400, lines, SKUS, 1.0, [], RO, FH)
    assert 0 < stale["total_rs"] < staler["total_rs"]
    assert stale["refunds_rs"] > 0 and stale["spoilage_rs"] > 0


def test_refused_lines_are_not_charged_spoilage_twice():
    lines = {"MILK-TONED-500": {"qty": 100}}
    kept = tk.day_quality(2, 0, lines, SKUS, 1.0, [], RO, FH)
    refused = tk.day_quality(2, 0, lines, SKUS, 1.0, ["MILK-TONED-500"], RO, FH)
    assert kept["spoilage_rs"] > 0 and refused["spoilage_rs"] == 0
