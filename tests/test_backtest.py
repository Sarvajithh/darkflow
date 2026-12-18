from core import backtest as bt
from core import day as dy
from core.timeutil import local_at, to_iso
from helpers import CONFIG, SKUS

HEADER = "station,valid,vsby,tmpf,dwpf,sknt\n"


def key(day: str, hhmm: str) -> str:
    return to_iso(local_at(day, hhmm))


def report(vis_m=10000.0, temp_c=12.0, dewpt_c=5.0, wind_ms=1.0) -> dict:
    return {"vis_m": vis_m, "temp_c": temp_c, "dewpt_c": dewpt_c, "wind_ms": wind_ms}


def test_parse_asos_keeps_the_worst_visibility_in_each_ist_hour():
    # 22:30 and 23:00 UTC are 04:00 and 04:30 IST on the 20th: the same IST hour.
    text = HEADER + "VIDP,2025-12-19 22:30,0.50,50.00,48.20,4.00\nVIDP,2025-12-19 23:00,0.03,M,M,M\n"
    rows = bt.parse_asos(text)
    h = rows[key("2025-12-20", "04:00")]
    assert round(h["vis_m"]) == 48           # 0.03 miles, not the earlier 0.5
    assert h["temp_c"] == 10.0 and h["dewpt_c"] == 9.0  # "M" (missing) doesn't wipe the earlier report
    assert round(h["wind_ms"], 2) == 2.06


def test_gaps_borrow_a_near_report_and_long_gaps_stay_missing():
    keys = [key("2025-12-20", f"{h:02d}:00") for h in range(8)]
    obs = {keys[0]: report(100.0), keys[7]: report(5000.0)}
    filled, missing = bt.fill_gaps(obs, keys, max_gap=2)
    assert filled[keys[2]]["vis_m"] == 100.0 and filled[keys[5]]["vis_m"] == 5000.0
    assert missing == {keys[3], keys[4]}


def test_fog_coming_from_calm_saturated_air_or_fog_already_seen():
    assert bt.fog_coming(report(temp_c=9.0, dewpt_c=8.0, wind_ms=1.0), CONFIG) == "dense"
    assert bt.fog_coming(report(temp_c=9.0, dewpt_c=8.0, wind_ms=6.0), CONFIG) == "none"  # wind mixes it out
    assert bt.fog_coming(report(temp_c=15.0, dewpt_c=5.0), CONFIG) == "none"              # dry air
    assert bt.fog_coming(report(vis_m=40.0), CONFIG) == "very_dense"
    assert bt.fog_coming(None, CONFIG) == "none"


def test_views_use_only_what_was_known_at_each_moment():
    obs = {key("2025-12-19", f"{h:02d}:00"): report() for h in range(24)}
    obs[key("2025-12-19", "21:00")] = report(temp_c=9.0, dewpt_c=8.5, wind_ms=0.5)  # 22:00: fog coming
    obs.update({key("2025-12-20", f"{h:02d}:00"): report() for h in range(24)})
    obs[key("2025-12-20", "05:00")] = report(vis_m=150.0)  # it came, briefly
    views, fog_night = bt.day_views("2025-12-20", obs, {}, CONFIG)
    at5, at14 = key("2025-12-20", "05:00"), key("2025-12-20", "14:00")
    assert views["plan"][at5]["fog_band"] == "dense"        # the 22:00 cue, up to mid-morning
    assert views["plan"][at14]["fog_band"] == "none"
    assert views["riders"][at5]["fog_band"] == "none"       # riders book on fog seen, not on the cue
    assert views["actual"][at5]["fog_band"] == "dense"
    assert fog_night == {"persistence": False, "plan": True, "recheck": False, "actual": True}


def test_recheck_sees_the_night_so_far():
    obs = {key("2025-12-20", f"{h:02d}:00"): report() for h in range(24)}
    obs[key("2025-12-20", "01:00")] = report(vis_m=300.0)
    obs[key("2025-12-20", "02:00")] = report(vis_m=150.0)
    views, _ = bt.day_views("2025-12-20", obs, {}, CONFIG)
    assert views["recheck"][key("2025-12-20", "01:00")]["fog_band"] == "moderate"  # already happened
    assert views["recheck"][key("2025-12-20", "06:00")]["fog_band"] == "dense"     # seen at 03:00, lasts
    assert views["recheck"][key("2025-12-20", "12:00")]["fog_band"] == "none"      # burnt off by noon


def test_stores_are_repeatable_and_chunks_even():
    lucknow = {**next(c for c in CONFIG["backtest"]["cities"] if c["city"] == "Lucknow"), "stores": 15}
    assert bt.make_stores(lucknow, CONFIG) == bt.make_stores(lucknow, CONFIG)
    sizes = [len(bt.chunk_stores(lucknow, i, CONFIG)) for i in range(bt.chunk_count(lucknow, CONFIG))]
    assert sizes == [8, 7]
    assert all(20 < s["route_min"] < 120 for s in bt.make_stores(lucknow, CONFIG))
    total = sum(c["stores"] for c in CONFIG["backtest"]["cities"])
    per_variant = sum(1 for w in bt.work_items(CONFIG) if w["variant"] == "base")
    assert total == 150 and per_variant == 17
    assert not any(w["variant"].startswith("_") for w in bt.work_items(CONFIG))  # notes aren't variants


def test_variant_overrides_a_copy():
    cons = bt.with_variant(CONFIG, CONFIG["backtest"]["variants"]["conservative"])
    assert cons["twin_day"]["phantom_order_share"] == 0.0
    assert cons["trucks"]["freshness_hit"]["drop_after_1h"] == 0.05
    assert CONFIG["twin_day"]["phantom_order_share"] == 0.01  # untouched


def test_riders_book_on_the_riders_view_when_there_is_one():
    d = "2025-12-20"
    rows = lambda band: {key(d, f"{h:02d}:00"): {"fog_band": band, "temp_c": 12.0}  # noqa: E731
                         for h in range(24)}
    roster = dy.clear_day_roster(SKUS, CONFIG)
    by_hour = [10.0] * 24
    # dense, not very_dense: in very dense fog a rider carries so few orders that an extra one
    # isn't worth the incentive, so the planner books nobody either way.
    cue_only = {"date": d, "plan": rows("dense"), "riders": rows("none"), "actual": rows("none")}
    assert dy.rider_costs(by_hour, cue_only, roster, SKUS, CONFIG, darkflow=True)["extra_rider_hours"] == 0
    no_riders_view = {k: v for k, v in cue_only.items() if k != "riders"}
    assert dy.rider_costs(by_hour, no_riders_view, roster, SKUS, CONFIG, darkflow=True)["extra_rider_hours"] > 0


def rec(store, date, total, truck="regular", regular_drop=0.0, truck_drop=0.0, low=False, city="A"):
    pieces = {p: total / 4 for p in bt.PIECES}
    return {"date": date, "store_id": store, "city": city, "savings": {**pieces, "total": total},
            "orders_kept": {**{p: 1.0 for p in bt.PIECES}, "total": 4.0}, "goodwill": 50.0,
            "sales_rs": 10000.0, "dense_fog_hours": 3 if regular_drop else 0, "truck": truck,
            "truck_drop": truck_drop, "regular_drop": regular_drop, "regular_reject": 0.0, "low_data": low}


def test_summary_counts_cash_calls_and_skips_low_data():
    night = lambda plan, actual: {"persistence": False, "plan": plan, "recheck": plan, "actual": actual,  # noqa: E731
                                  "low_data": False}
    chunks = [
        {"city": "A", "variant": "base", "stores": [{"store_id": "S1", "city": "A", "lat": 0, "lon": 0}],
         "records": [rec("S1", "2025-12-01", 1000, truck="early", regular_drop=0.1),
                     rec("S1", "2025-12-02", -300, truck="early"),
                     rec("S1", "2025-12-03", 99999, low=True)],
         "nights": {"2025-12-01": night(True, True), "2025-12-02": night(True, False),
                    "2025-12-03": {**night(False, False), "low_data": True}}},
        {"city": "A", "variant": "conservative", "stores": [], "nights": {},
         "records": [rec("S1", "2025-12-01", 400), rec("S1", "2025-12-02", -300)]},
    ]
    s = bt.summarise(chunks, CONFIG)
    assert s["variants"]["base"]["cash_saved"]["total"] == 700.0   # the low-data day is left out
    assert s["skipped_store_days"] == 1
    assert s["headline"]["conservative"]["cash_saved"] == 100.0
    assert s["trucks"]["early_runs"] == 2 and s["trucks"]["early_needed"] == 1
    assert s["night_calls"]["plan"]["fog_called_and_came"] == 1 and s["night_calls"]["plan"]["false_alarms"] == 1
    assert bt.store_totals(chunks)[0]["cash_saved"] == 700.0


def test_stale_mornings_count_early_trucks_that_were_still_stale():
    recs = [rec("S1", "d1", 0, truck="early", regular_drop=0.16, truck_drop=0.04),  # early, less stale
            rec("S2", "d1", 0, regular_drop=0.10, truck_drop=0.10),                 # missed
            rec("S3", "d1", 0)]                                                     # clear
    t = bt.truck_calls(recs)
    assert t["stale_mornings_without_darkflow"] == 2 and t["stale_mornings_with_darkflow"] == 2
    assert t["stale_mornings_missed"] == 1
    assert t["fresh_sales_hit_without"] == 0.13 and t["fresh_sales_hit_with"] == 0.07


def test_replay_numbers_add_up_to_the_simulated_day():
    from test_day import STORE, week
    store = {**STORE, "city": "Delhi NCR"}
    result = dy.simulate_city([store], week(["dense"] * 4), SKUS, CONFIG)[-1]
    r = bt.replay(result, store, CONFIG)
    for side in ("without", "with"):
        assert all(len(r[side][k]) == 24 for k in ("orders", "out_of_stock", "riders", "late", "shared"))
    assert len(r["fog"]) == 24 and r["fog"][5] == "dense"
    # The page's "saved" figure is the gap between the two sides' losses.
    assert abs(r["without"]["cash_lost"] - r["with"]["cash_lost"] - r["savings"]["total"]) < 1.0


def test_night_codes_for_the_map():
    assert bt.night_code(rec("S", "d", 0, truck="early", regular_drop=0.1)) == "E"
    assert bt.night_code(rec("S", "d", 0, truck="early")) == "e"
    assert bt.night_code(rec("S", "d", 0, truck_drop=0.2)) == "S"
    assert bt.night_code(rec("S", "d", 0)) == "."
    assert bt.night_code(rec("S", "d", 0, low=True)) == "-" and bt.night_code(None) == "-"


def test_picks_include_the_failures_and_skip_low_data():
    records = [rec("S1", "2025-12-01", 3000, truck="early", regular_drop=0.2),
               rec("S2", "2025-12-01", -200, truck="early"),
               rec("S3", "2025-12-02", 500, truck_drop=0.3),
               rec("S4", "2025-12-03", 880),
               rec("S6", "2025-12-05", 1500),
               rec("S7", "2025-12-06", 2000, truck="early", regular_drop=0.1),
               rec("S5", "2025-12-04", 99999, low=True)]
    picks = {p["label"]: p["store_id"] for p in bt.pick_replays(records)}
    # S1 is both the biggest day and the best fog morning: Biggest day keeps it, fog morning takes S7.
    assert picks == {"Biggest day": "S1", "Fog morning, early truck": "S7", "Early truck, no fog": "S2",
                     "Missed fog": "S3", "Clear day": "S4"}


def test_winter_map_has_a_night_for_every_city_and_store():
    city = CONFIG["backtest"]["cities"][0]["city"]
    nights = {"2025-12-01": {"actual": True, "plan": True, "low_data": False, "worst_vis_m": 80.0},
              "2025-12-02": {"actual": False, "plan": False, "low_data": False, "worst_vis_m": 4000.0}}
    chunks = [{"city": city, "variant": "base", "stores": [{"store_id": "S1", "city": city, "lat": 1, "lon": 2}],
               "nights": nights,
               "records": [rec("S1", "2025-12-01", 1000, truck="early", regular_drop=0.1, city=city),
                           rec("S1", "2025-12-02", 200, city=city)]}]
    m = bt.winter_map(chunks, CONFIG)
    assert m["dates"] == ["2025-12-01", "2025-12-02"]
    first = m["cities"][0]["nights"]
    assert first[0]["fog"] and first[0]["vis_m"] == 80.0 and first[0]["cash"] == 1000.0
    assert len(m["cities"]) == len(CONFIG["backtest"]["cities"])
    assert m["stores"] == [{"store_id": "S1", "city": city, "lat": 1, "lon": 2, "cash": 1200.0, "nights": "E."}]


def test_a_stricter_rule_calls_fog_less_often():
    d = "2025-12-20"
    yesterday = "2025-12-19"
    # 22:00 report: clear, but air 1.5 degC from its dew point with 2.5 m/s of wind.
    obs = {key(yesterday, "21:00"): report(temp_c=8.0, dewpt_c=6.5, wind_ms=2.5)}
    loose, strict, off = (bt.with_variant(CONFIG, CONFIG["backtest"]["variants"][v])
                          for v in ("rule_loose", "rule_strict", "rule_off"))
    assert bt.fog_coming(obs[key(yesterday, "21:00")], loose) == "dense"
    assert bt.fog_coming(obs[key(yesterday, "21:00")], strict) == "none"
    assert bt.fog_coming(obs[key(yesterday, "21:00")], off) == "none"


def test_summary_publishes_the_assumptions_it_used():
    rows = bt.assumptions(CONFIG)
    phantom = next(a for a in rows if a["label"].startswith("Orders sold from stock"))
    assert phantom["value"] == CONFIG["twin_day"]["phantom_order_share"]
    assert all(a["source"] for a in rows)


def test_stale_mornings_get_a_reason():
    # d1: only the 03:00 recheck saw it, too late to book a night shift, so it counts as not called.
    nights = {("A", "d1"): {"plan": False, "recheck": True}, ("A", "d2"): {"plan": True, "recheck": True}}
    recs = [rec("S1", "d1", 0, truck_drop=0.1), rec("S1", "d2", 0, truck_drop=0.1),
            rec("S2", "d2", 0, truck="early", truck_drop=0.05), rec("S3", "d2", 0)]
    assert bt.stale_reasons(recs, nights) == {"fog_not_called": 1, "called_but_no_early_slot": 1,
                                              "early_truck_still_stale": 1}
