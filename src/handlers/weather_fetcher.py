"""Hourly: fetch fog, temperature and PM2.5 forecasts for the hub and every store, then write
them to the Weather table."""

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal

import boto3

from core.weather import AIR_URL, FORECAST_URL, air_params, forecast_params, hourly_rows

dynamodb = boto3.resource("dynamodb")  # created once per container, reused across invocations
stores_table = dynamodb.Table(os.environ["STORES_TABLE"])
weather_table = dynamodb.Table(os.environ["WEATHER_TABLE"])
config_table = dynamodb.Table(os.environ["CONFIG_TABLE"])


def handler(event, context):
    # Read fresh (no cache): when a fog scenario is on, live data must not overwrite it.
    source = config_table.get_item(Key={"key": "weather_source"}).get("Item")
    if source and json.loads(source["value_json"]) == "scenario" and not (event or {}).get("force_live"):
        print(json.dumps({"skipped": "fog scenario active"}))
        return {"skipped": "fog scenario active"}

    points = stores_table.scan()["Items"]
    now = datetime.now(timezone.utc)
    written, failed = 0, []

    for p in points:
        lat, lon = float(p["lat"]), float(p["lon"])
        try:
            forecast = get_json(FORECAST_URL, forecast_params(lat, lon))
        except Exception as exc:  # one bad point must not stop the others
            failed.append({"point": p["store_id"], "error": str(exc)})
            continue
        try:
            air = get_json(AIR_URL, air_params(lat, lon))
        except Exception as exc:  # AQI is optional; keep the fog data
            air = None
            failed.append({"point": p["store_id"], "error": f"air: {exc}"})

        rows = hourly_rows(p["store_id"], forecast, air, fetched_at=now)
        with weather_table.batch_writer() as batch:
            for row in rows:
                batch.put_item(Item={k: to_dynamo(v) for k, v in row.items() if v is not None})
        written += len(rows)

    result = {"points": len(points), "rows_written": written, "failures": failed}
    print(json.dumps(result))  # lands in CloudWatch Logs
    return result


def get_json(url: str, params: dict) -> dict:
    full = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(full, headers={"User-Agent": "darkflow-weather/0.1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def to_dynamo(value):
    return Decimal(str(value)) if isinstance(value, float) else value
