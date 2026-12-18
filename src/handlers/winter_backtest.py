"""Winter backtest on AWS: one Lambda, four steps, run by the darkflow-winter-backtest workflow.

  prepare    the cities to fetch and the work items (city x ~10 stores sharing a hub x assumption set)
  fetch      one city's airport reports (IEM ASOS archive), archived forecast and PM2.5 (Open-Meteo)
             -> backtest/inputs/<start>_<end>/<station>.json. Kept between runs: fetched once.
  run        one work item: replay the winter for its stores -> backtest/runs/<run_id>/chunks/...
  summarise  every chunk of the run -> backtest/runs/<run_id>/summary.json, backtest/latest.json,
             and the dashboard's files under data/ in the site bucket (served by CloudFront)

The decisions and the money all come from core (core.backtest, core.day); this file only moves data.
"""

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

import boto3
from botocore.exceptions import ClientError

from core import backtest as bt
from core.day import simulate_city
from core.weather import AIR_URL
from handlers.common import load_config, load_skus

s3 = boto3.client("s3")
IEM_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
ARCHIVED_FORECAST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"


def handler(event, context):
    steps = {"prepare": prepare, "fetch": fetch, "run": run, "summarise": summarise}
    result = steps[event["step"]](event, load_config())
    print(json.dumps(result)[:1000])
    return result


def prepare(event: dict, cfg: dict) -> dict:
    options = event.get("options") or {}  # the workflow's whole input; {} from the console is fine
    run_id = options.get("run_id") or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    refetch = bool(options.get("refetch"))
    return {
        "run_id": run_id,
        "cities": [{"city": c["city"], "refetch": refetch} for c in cfg["backtest"]["cities"]],
        "items": [{"run_id": run_id, **item} for item in bt.work_items(cfg)],
    }


def fetch(event: dict, cfg: dict) -> dict:
    city = city_cfg(cfg, event["city"])
    key = inputs_key(cfg, city)
    if not event.get("refetch") and exists(key):
        return {"city": city["city"], "key": key, "cached": True}
    first, last = fetch_window(cfg)
    asos = get_text(IEM_URL, {
        "station": city["station"], "data": ["vsby", "tmpf", "dwpf", "sknt"],
        "year1": first.year, "month1": first.month, "day1": first.day,
        "year2": last.year, "month2": last.month, "day2": last.day,
        "tz": "Etc/UTC", "format": "onlycomma", "latlon": "no", "missing": "M", "trace": "T",
        "report_type": [3, 4]})  # routine and special reports
    # Catch a dead station only. Nights with gaps are fine here: build_days skips and counts them.
    if asos.count("\n") < 6 * (last - first).days:
        raise RuntimeError(f"Only {asos.count(chr(10))} airport reports for {city['station']}")
    where = {"latitude": city["lat"], "longitude": city["lon"], "timezone": "Asia/Kolkata",
             "start_date": first.isoformat(), "end_date": last.isoformat()}
    forecast = json.loads(get_text(ARCHIVED_FORECAST_URL, {**where, "hourly": "visibility,temperature_2m"}))
    try:
        air = json.loads(get_text(AIR_URL, {**where, "hourly": "pm2_5"}))
    except Exception as exc:  # smog only nudges demand; the backtest can run without it
        print(f"PM2.5 unavailable for {city['city']}: {exc}")
        air = None
    put_json(key, {"city": city["city"], "station": city["station"], "asos_csv": asos,
                   "forecast": forecast, "air": air})
    return {"city": city["city"], "key": key, "cached": False, "reports": asos.count("\n")}


def run(event: dict, cfg: dict) -> dict:
    city = city_cfg(cfg, event["city"])
    inputs = get_json(inputs_key(cfg, city))
    variant_cfg = bt.with_variant(cfg, cfg["backtest"]["variants"][event["variant"]])
    # Built per variant: the sweep variants change how the 22:00 rule reads the weather.
    days, nights = bt.build_days(inputs["asos_csv"], inputs["forecast"], inputs["air"], variant_cfg)
    stores = bt.chunk_stores(city, event["index"], cfg)
    results = simulate_city(stores, days, load_skus(), variant_cfg, seed=1,
                            warmup_days=cfg["backtest"]["warmup_days"])
    records = [bt.record(r, city["city"], nights[r["date"]], variant_cfg) for r in results]
    start = cfg["backtest"]["start"]
    key = f"backtest/runs/{event['run_id']}/chunks/{event['variant']}/{city['station']}-{event['index']}.json"
    put_json(key, {"city": city["city"], "variant": event["variant"], "index": event["index"],
                   "stores": stores, "records": records,
                   "nights": {d: n for d, n in nights.items() if d >= start}})
    if event["variant"] == "base":  # hour-by-hour detail, kept apart so the summary step stays light
        by_id = {s["store_id"]: s for s in stores}
        put_json(key.replace("/chunks/base/", "/replays/"),
                 {f"{r['store_id']}|{r['date']}": bt.replay(r, by_id[r["store_id"]], cfg) for r in results})
    return {"key": key, "store_days": len(records)}


def summarise(event: dict, cfg: dict) -> dict:
    prefix = f"backtest/runs/{event['run_id']}/chunks/"
    keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix)
            for o in page.get("Contents", [])]
    chunks = [get_json(k) for k in keys]
    summary = {"run_id": event["run_id"], **bt.summarise(chunks, cfg), "stores": bt.store_totals(chunks)}
    key = f"backtest/runs/{event['run_id']}/summary.json"
    put_json(key, summary)
    put_json("backtest/latest.json", summary)
    publish(event["run_id"], summary, chunks, cfg)
    return {"key": key, "chunks": len(chunks), "headline": summary["headline"]}


def publish(run_id: str, summary: dict, chunks: list[dict], cfg: dict) -> None:
    """The dashboard's files, in the site bucket. Raw runs and inputs stay in the private results bucket."""
    site = os.environ["SITE_BUCKET"]
    put_json("data/backtest.json", {k: v for k, v in summary.items() if k != "stores"}, site)
    put_json("data/winter-map.json", bt.winter_map(chunks, cfg), site)
    base = [r for c in chunks if c["variant"] == "base" for r in c["records"]]
    picks = bt.pick_replays(base)
    station = {c["city"]: c["station"] for c in cfg["backtest"]["cities"]}
    cache = {}
    for p in picks:
        chunk = next(c for c in chunks if c["variant"] == "base" and any(s["store_id"] == p["store_id"] for s in c["stores"]))
        rkey = f"backtest/runs/{run_id}/replays/{station[chunk['city']]}-{chunk['index']}.json"
        if rkey not in cache:
            cache[rkey] = get_json(rkey)
        p["file"] = f"replays/{p['store_id']}_{p['date']}.json"
        put_json(f"data/{p['file']}", cache[rkey][f"{p['store_id']}|{p['date']}"], site)
    put_json("data/replays/index.json", picks, site)


# ---------------------------------------------------------------- plumbing

def city_cfg(cfg: dict, name: str) -> dict:
    return next(c for c in cfg["backtest"]["cities"] if c["city"] == name)


def fetch_window(cfg: dict) -> tuple[date, date]:
    """The winter, the warm-up week, the night before it (for 22:00), and a day of slack at each end."""
    bt_cfg = cfg["backtest"]
    first = date.fromisoformat(bt_cfg["start"]) - timedelta(days=bt_cfg["warmup_days"] + 2)
    return first, date.fromisoformat(bt_cfg["end"]) + timedelta(days=1)


def inputs_key(cfg: dict, city: dict) -> str:
    return f"backtest/inputs/{cfg['backtest']['start']}_{cfg['backtest']['end']}/{city['station']}.json"


def get_text(url: str, params: dict, attempts: int = 3) -> str:
    """The archives drop long downloads now and then; try a few times before failing the step
    (the workflow then retries the whole step too)."""
    full = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
    for n in range(attempts):
        try:
            req = urllib.request.Request(full, headers={"User-Agent": "darkflow-backtest/0.1"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read().decode()
        except Exception:
            if n == attempts - 1:
                raise
            time.sleep(10 * (n + 1))


def bucket() -> str:
    return os.environ["RESULTS_BUCKET"]


def exists(key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket(), Key=key)
        return True
    except ClientError:
        return False


def get_json(key: str):
    return json.loads(s3.get_object(Bucket=bucket(), Key=key)["Body"].read())


def put_json(key: str, body, to_bucket: str | None = None) -> None:
    s3.put_object(Bucket=to_bucket or bucket(), Key=key, Body=json.dumps(body).encode(),
                  ContentType="application/json")
