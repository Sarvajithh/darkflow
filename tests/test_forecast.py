from datetime import datetime, timezone

from core.forecast import forecast, hourly_mean, period_quantile, total_p50
from core.timeutil import IST
from helpers import CONFIG, SKUS

MILK, HALWA, ICECREAM = SKUS["MILK-TONED-500"], SKUS["HALWA-250"], SKUS["ICECREAM-500"]


def at_ist(y, m, d, h):
    return datetime(y, m, d, h, tzinfo=IST)


def test_morning_peak_beats_night():
    assert hourly_mean(MILK, at_ist(2026, 12, 18, 8), None, CONFIG) > 5 * hourly_mean(MILK, at_ist(2026, 12, 18, 3), None, CONFIG)


def test_new_years_eve_boosts_sweets():
    normal = hourly_mean(HALWA, at_ist(2026, 12, 29, 19), None, CONFIG)
    nye = hourly_mean(HALWA, at_ist(2026, 12, 31, 19), None, CONFIG)
    assert nye == normal * 2.5


def test_cold_wave_raises_milk_and_lowers_ice_cream():
    cold, mild = {"temp_c": 3.0}, {"temp_c": 18.0}
    h = at_ist(2026, 12, 18, 8)
    assert hourly_mean(MILK, h, cold, CONFIG) > hourly_mean(MILK, h, mild, CONFIG)
    assert hourly_mean(ICECREAM, h, cold, CONFIG) < hourly_mean(ICECREAM, h, mild, CONFIG)


def test_dense_fog_and_severe_aqi_add_demand():
    h = at_ist(2026, 12, 18, 8)
    clear = hourly_mean(MILK, h, {"temp_c": 18.0, "fog_band": "none", "aqi_band": "good"}, CONFIG)
    smog = hourly_mean(MILK, h, {"temp_c": 18.0, "fog_band": "dense", "aqi_band": "severe"}, CONFIG)
    assert smog > clear


def test_forecast_steps_on_ist_hours_and_uses_weather_rows():
    start = datetime(2026, 12, 17, 23, 45, tzinfo=timezone.utc)  # 05:15 IST
    weather = {"2026-12-17T23:30:00Z": {"temp_c": 2.0}}           # the 05:00 IST row
    fc = forecast(MILK, start, 3, weather, CONFIG)
    assert [x["hour"] for x in fc] == ["2026-12-17T23:30:00Z", "2026-12-18T00:30:00Z", "2026-12-18T01:30:00Z"]
    assert fc[0]["p50"] > hourly_mean(MILK, at_ist(2026, 12, 18, 5), None, CONFIG)  # cold row applied
    assert all(x["p90"] > x["p50"] for x in fc)
    assert total_p50(fc) == sum(x["p50"] for x in fc)


def test_period_quantile_spread_grows_slower_than_mean():
    assert period_quantile(100, 1.28) - 100 < 2 * (period_quantile(25, 1.28) - 25) + 1e-9
    assert period_quantile(0, 1.28) == 0
