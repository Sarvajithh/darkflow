"""Replace live weather with a dense-fog winter night, or switch back to live.

  python -m scripts.fog_scenario on      # next 36 h: dense fog ~22:00-10:00 IST, cold wave, severe AQI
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


def scenario_row(point_id: str, hour_utc: datetime, now: datetime) -> dict:
    h = hour_utc.astimezone(IST).hour
    hours_from_5am = min(abs(h - 5), 24 - abs(h - 5))
    depth = math.exp(-(hours_from_5am ** 2) / (2 * 2.8 ** 2))  # 1.0 at 05:00, fades by ~11:00
    visibility = round(3500 - 3460 * depth)                    # ~40 m at the worst hour
    temp = round(9.0 - 5.5 * depth, 1)                         # 3.5 C before dawn
    pm25 = round(220 + 120 * depth)                            # severe overnight smog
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
    points = [p["store_id"] for p in db_table("stores").scan()["Items"]]
    set_config("weather_source", "scenario")
    with db_table("weather").batch_writer() as batch:
        for p in points:
            for i in range(HOURS):
                batch.put_item(Item=scenario_row(p, start + timedelta(hours=i), now))
    print(f"Fog scenario ON: {len(points)} points x {HOURS} h written. Live fetcher paused.")


def off() -> None:
    set_config("weather_source", "live")
    # Live fetcher reads config through a 5-minute cache; pass force so this run writes immediately.
    print("Weather source back to live:", invoke("WeatherFetcher", {"force_live": True}))


if __name__ == "__main__":
    {"on": on, "off": off}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
