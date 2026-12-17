"""Replace live weather with a dense-fog winter night, or switch back to live.

  python -m scripts.fog_scenario on      # next 36 h: fog from ~03:00, worst ~06:00, clear by ~10:00 IST
  python -m scripts.fog_scenario off     # back to live Open-Meteo data

The scenario is written into the same Weather table the live fetcher uses, tagged source=scenario,
so every act reads it the same way. While it's on, the hourly fetcher skips writing.
The curve's shape (fog building late evening, worst just before dawn, clearing mid-morning) follows
how Delhi's winter radiation fog typically behaves; the exact numbers are illustrative.
"""

import math
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from scripts.common import db_table, invoke, set_config

from core.timeutil import IST, floor_local_hour, to_iso  # noqa: E402
from core.weather import aqi_band, fog_band  # noqa: E402

HOURS = 36


PEAK_HOUR = 6  # Delhi's winter fog is usually thickest around dawn


def scenario_row(point_id: str, lat: float, hour_utc: datetime, now: datetime) -> dict:
    h = hour_utc.astimezone(IST).hour
    hours_from_peak = min(abs(h - PEAK_HOUR), 24 - abs(h - PEAK_HOUR))
    depth = math.exp(-(hours_from_peak ** 2) / (2 * 2.5 ** 2))  # 1.0 at 06:00, gone by ~10:00
    # Open farmland along NH44 near the hub fogs over worse than the city, which stays a little
    # warmer (urban heat island). So depth scales from 100% at the hub down to 75% in the south.
    north = min(1.0, max(0.0, (lat - 28.45) / (28.88 - 28.45)))
    depth *= 0.75 + 0.25 * north
    # Visibility on a log scale: from 5 km (clear) down to ~40 m (depth 1). Fog bands are
    # thresholds on a log-like scale too, so this gives a realistic spread of bands across hours.
    visibility = round(10 ** (3.7 - 2.1 * depth))
    temp = round(9.0 - 5.5 * depth, 1)                          # ~3.5 C at dawn
    pm25 = round(220 + 120 * depth)                             # severe overnight smog
    return {
        "point_id": point_id,
        "hour": to_iso(hour_utc),
        "local_hour": hour_utc.astimezone(IST).strftime("%Y-%m-%dT%H:%M"),
        "temp_c": Decimal(str(temp)),
        "visibility_m": Decimal(visibility),
        "pm25": Decimal(pm25),
        "fog_band": fog_band(visibility),
        "aqi_band": aqi_band(pm25),
        "source": "scenario",
        "fetched_at": to_iso(now),
        "expires_at": int((now + timedelta(hours=72)).timestamp()),
    }


def on() -> None:
    now = datetime.now(timezone.utc)
    start = floor_local_hour(now)
    points = [(p["store_id"], float(p["lat"])) for p in db_table("stores").scan()["Items"]]
    set_config("weather_source", "scenario")
    with db_table("weather").batch_writer() as batch:
        for point_id, lat in points:
            for i in range(HOURS):
                batch.put_item(Item=scenario_row(point_id, lat, start + timedelta(hours=i), now))
    print(f"Fog scenario ON: {len(points)} points x {HOURS} h written. Live fetcher paused.")


def off() -> None:
    set_config("weather_source", "live")
    # Live fetcher reads config through a 5-minute cache; pass force so this run writes immediately.
    print("Weather source back to live:", invoke("WeatherFetcher", {"force_live": True}))


if __name__ == "__main__":
    {"on": on, "off": off}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
