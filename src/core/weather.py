"""Turns Open-Meteo responses into one row per (point, hour). No network or AWS code here."""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# Defaults match data/config.json. Kept here too so this module works without the Config table.
FOG_BANDS = {"very_dense": 50, "dense": 200, "moderate": 500, "shallow": 1000}       # IMD, metres
AQI_BANDS = {"good": 30, "satisfactory": 60, "moderate": 90, "poor": 120, "very_poor": 250}  # PM2.5

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
FORECAST_VARS = "temperature_2m,visibility,relative_humidity_2m,wind_speed_10m"
AIR_VARS = "pm2_5"


def fog_band(visibility_m: float | None, bands: dict = FOG_BANDS) -> str:
    if visibility_m is None:
        return "unknown"
    for label in ("very_dense", "dense", "moderate", "shallow"):  # tightest first
        if visibility_m < bands[label]:
            return label
    return "none"


def aqi_band(pm25: float | None, bands: dict = AQI_BANDS) -> str:
    if pm25 is None:
        return "unknown"
    for label in ("good", "satisfactory", "moderate", "poor", "very_poor"):
        if pm25 <= bands[label]:
            return label
    return "severe"


def forecast_params(lat: float, lon: float, days: int = 2) -> dict:
    return {"latitude": lat, "longitude": lon, "hourly": FORECAST_VARS,
            "forecast_days": days, "timezone": "Asia/Kolkata"}


def air_params(lat: float, lon: float, days: int = 2) -> dict:
    return {"latitude": lat, "longitude": lon, "hourly": AIR_VARS,
            "forecast_days": days, "timezone": "Asia/Kolkata"}


def hourly_rows(point_id: str, forecast: dict, air: dict | None,
                fetched_at: datetime, keep_hours: int = 72) -> list[dict]:
    """Joins the forecast and air-quality responses on their hour.

    Open-Meteo returns local (IST) hours like "2026-12-18T05:00" because we ask for
    timezone=Asia/Kolkata. We store them as UTC ISO so every table uses one time convention.
    """
    f = forecast["hourly"]
    pm_by_hour = {}
    if air and "hourly" in air:
        pm_by_hour = dict(zip(air["hourly"]["time"], air["hourly"].get("pm2_5", [])))

    expires_at = int((fetched_at + timedelta(hours=keep_hours)).timestamp())
    rows = []
    for i, local_hour in enumerate(f["time"]):
        hour = datetime.fromisoformat(local_hour).replace(tzinfo=IST).astimezone(timezone.utc)
        vis = _at(f, "visibility", i)
        pm25 = pm_by_hour.get(local_hour)
        rows.append({
            "point_id": point_id,
            "hour": hour.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "local_hour": local_hour,
            "temp_c": _at(f, "temperature_2m", i),
            "visibility_m": vis,
            "humidity_pct": _at(f, "relative_humidity_2m", i),
            "wind_kmh": _at(f, "wind_speed_10m", i),
            "pm25": pm25,
            "fog_band": fog_band(vis),
            "aqi_band": aqi_band(pm25),
            "fetched_at": fetched_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires_at": expires_at,
        })
    return rows


def _at(hourly: dict, name: str, i: int):
    values = hourly.get(name)
    return values[i] if values and i < len(values) else None
