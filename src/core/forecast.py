"""Rules-based demand forecast. The interface (forecast() -> hourly p50/p90) is what an ML model
would later implement too, so callers never need to change."""

import math
from datetime import datetime, timedelta

from core.timeutil import IST, floor_local_hour, to_iso

Z90 = 1.2816  # standard-normal value for the 90th percentile


def festival_multiplier(category: str, local_day: str, festivals: list[dict]) -> float:
    for f in festivals:
        if f["date"] == local_day:
            return f["multipliers"].get(category, 1.0)
    return 1.0


def cold_strength(temp_c: float | None, bands: list[dict]) -> float:
    """0 = normal weather, 1 = cold wave. Bands are ordered coldest first."""
    if temp_c is None:
        return 0.0
    for band in bands:
        if temp_c <= band["max_c"]:
            return band["strength"]
    return 0.0


def hourly_mean(sku: dict, hour: datetime, weather: dict | None, cfg: dict) -> float:
    local = hour.astimezone(IST)
    mean = sku["base_units_per_hour"] * cfg["hourly_profile"][local.hour]
    mean *= festival_multiplier(sku["category"], local.date().isoformat(), cfg["festivals"])
    if weather:
        # cold_elasticity > 1 means colder -> more demand (milk, halwa); < 1 means less (ice cream)
        mean *= sku["cold_elasticity"] ** cold_strength(weather.get("temp_c"), cfg["temperature_bands"])
        mean *= cfg["fog_demand_uplift"].get(weather.get("fog_band"), 1.0)
        mean *= cfg["aqi_demand_uplift"].get(weather.get("aqi_band"), 1.0)
    return mean


def forecast(sku: dict, start: datetime, hours: int, weather_by_hour: dict, cfg: dict) -> list[dict]:
    """Hourly forecast from the IST hour containing `start`. weather_by_hour is keyed by UTC ISO hour.
    Hours with no weather row fall back to calendar-only demand."""
    first = floor_local_hour(start)
    out = []
    for i in range(hours):
        h = first + timedelta(hours=i)
        mean = hourly_mean(sku, h, weather_by_hour.get(to_iso(h)), cfg)
        out.append({"hour": to_iso(h), "p50": mean, "p90": mean + Z90 * math.sqrt(mean)})
    return out


def total_p50(fc: list[dict]) -> float:
    return sum(x["p50"] for x in fc)


def period_quantile(mean_total: float, z: float) -> float:
    """Demand over a period treated as Poisson: variance == mean, so spread grows like sqrt(mean).
    Summing hourly p90s instead would overstate the high case: busy and quiet hours average out."""
    return max(0.0, mean_total + z * math.sqrt(mean_total))
