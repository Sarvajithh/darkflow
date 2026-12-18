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
    per_variant = len(bt.work_items(CONFIG)) // len(CONFIG["backtest"]["variants"])
    assert total == 150 and per_variant == 17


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
