from datetime import datetime, timezone

from core.weather import aqi_band, fog_band, hourly_rows


def test_fog_bands_follow_visibility():
    assert fog_band(30) == "very_dense"
    assert fog_band(150) == "dense"
    assert fog_band(400) == "moderate"
    assert fog_band(900) == "shallow"
    assert fog_band(5000) == "none"
    assert fog_band(None) == "unknown"


def test_aqi_bands_follow_pm25():
    assert aqi_band(25) == "good"
    assert aqi_band(100) == "poor"
    assert aqi_band(300) == "severe"
    assert aqi_band(None) == "unknown"


def test_hourly_rows_joins_on_hour_and_converts_ist_to_utc():
    forecast = {"hourly": {
        "time": ["2026-12-18T05:00", "2026-12-18T06:00"],
        "temperature_2m": [6.1, 6.5],
        "visibility": [120.0, 800.0],
        "relative_humidity_2m": [98, 95],
        "wind_speed_10m": [3.2, 4.0],
    }}
    air = {"hourly": {"time": ["2026-12-18T06:00"], "pm2_5": [280.0]}}
    fetched = datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)

    rows = hourly_rows("DS-SAKET", forecast, air, fetched_at=fetched)

    assert [r["hour"] for r in rows] == ["2026-12-17T23:30:00Z", "2026-12-18T00:30:00Z"]
    assert rows[0]["fog_band"] == "dense"
    assert rows[0]["pm25"] is None and rows[0]["aqi_band"] == "unknown"  # no AQI for 05:00
    assert rows[1]["aqi_band"] == "severe"
    assert rows[0]["expires_at"] == int(fetched.timestamp()) + 72 * 3600


def test_missing_visibility_does_not_crash():
    forecast = {"hourly": {"time": ["2026-12-18T05:00"], "temperature_2m": [6.0]}}
    rows = hourly_rows("HUB", forecast, None, fetched_at=datetime.now(timezone.utc))
    assert rows[0]["visibility_m"] is None and rows[0]["fog_band"] == "unknown"
