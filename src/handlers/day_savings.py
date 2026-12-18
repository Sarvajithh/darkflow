"""What did Darkflow save? Plays the twin day (core.day) and writes the answer to S3.

  {"mode": "live"}   the real stores for tomorrow morning's plan date (the one the night plan just
                     ran for), each with its own fog from the weather table, and the truck
                     departures the live night plan actually chose.

Writes savings/live/<plan_date>.json to the results bucket: rupees per piece (shelf planner, night
trucks, rider dispatch, safe checkout), per store and in total. The dashboard reads that file.
"""

import json
import os
from datetime import datetime, timedelta, timezone

import boto3

from core.day import simulate_city
from core.geo import fallback_minutes
from core.timeutil import from_iso, local_at, local_date, next_local_time, to_iso
from core.trucks import local_hm
from handlers.common import get_item, load_config, load_skus, scan_all, weather_by_hour

s3 = boto3.client("s3")
# A full week first: it settles the shelves and gives the no-software store a week of sales to
# order from, the way a real store would have.
WARMUP_DAYS = 7


def handler(event, context):
    event = event or {}
    now = datetime.now(timezone.utc)
    cfg, skus = load_config(), load_skus()
    plan_date = event.get("plan_date") or local_date(next_local_time(now, cfg["ordering"]["default_arrival_local"]))
    stores, days, departures = live_inputs(plan_date, cfg)
    results = simulate_city(stores, days, skus, cfg, seed=1, warmup_days=WARMUP_DAYS, departures=departures)

    body = summarise(results, plan_date, cfg)
    key = f"savings/live/{plan_date}.json"
    s3.put_object(Bucket=os.environ["RESULTS_BUCKET"], Key=key, Body=json.dumps(body).encode(),
                  ContentType="application/json")
    # The dashboard's "tonight" strip, in the site bucket that CloudFront serves.
    s3.put_object(Bucket=os.environ["SITE_BUCKET"], Key="data/live.json",
                  Body=json.dumps({k: v for k, v in body.items() if k != "stores"} | {
                      "stores": {sid: {k: st[k] for k in ("cash_saved", "orders_kept", "truck", "dense_fog_hours")}
                                 for sid, st in body["stores"].items()}}).encode(),
                  ContentType="application/json")
    out = {"key": key, "plan_date": plan_date, "cash_saved": body["cash_saved"]["total"],
           "orders_kept": body["orders_kept"]["total"], "sanity": body["sanity"]}
    print(json.dumps(out))
    return out


def live_inputs(plan_date: str, cfg: dict):
    places = scan_all("stores")
    hub = next(p for p in places if p["kind"] == "hub")
    stores = []
    for p in places:
        if p["kind"] != "store":
            continue
        route = p.get("route_base_min") or fallback_minutes(hub["lat"], hub["lon"], p["lat"], p["lon"],
                                                          cfg["trucks"]["fallback_speed_kmh"])
        stores.append({"store_id": p["store_id"], "lat": float(p["lat"]), "lon": float(p["lon"]),
                       "route_min": float(route), "receiving_open": p.get("receiving_open", "04:00"),
                       # same road the live truck planner samples (scripts.routes), hub->store fallback
                       "route_points": p.get("route_points") or [hub["store_id"], p["store_id"]]})

    # The priced day: each store's own fog, and the fog along its truck route. The live system
    # planned on this same weather table, so plan, re-check and actual are one view.
    start, end = local_at(plan_date, "00:00"), local_at(plan_date, "23:00")
    per_store = {}
    for s in stores:
        w = weather_by_hour(s["store_id"], start, end)
        roadw = {pid: weather_by_hour(pid, start, end) for pid in s["route_points"]}
        per_store[s["store_id"]] = {"plan": w, "recheck": w, "actual": w, "road": roadw}

    # Warm-up week: the same cold, no fog. A real store would have sold through last week's cold
    # spell, so its 7-day average already includes it; fog is tonight's surprise.
    first = datetime.fromisoformat(plan_date) - timedelta(days=WARMUP_DAYS)
    days = []
    for i in range(WARMUP_DAYS):
        date = (first + timedelta(days=i)).date().isoformat()
        back = timedelta(days=WARMUP_DAYS - i)
        calm = {sid: {v: clear_copy(w[v], back) for v in ("plan", "recheck", "actual")}
                for sid, w in per_store.items()}
        days.append({"date": date, "plan": {}, "recheck": {}, "actual": {}, "stores": calm})
    days.append({"date": plan_date, "plan": {}, "recheck": {}, "actual": {}, "stores": per_store})

    chosen = {}
    for s in stores:
        truck = get_item("trucks", {"truck_id": f"T-{s['store_id']}", "plan_date": plan_date}) or {}
        option = (truck.get("chosen") or {}).get("option")
        if option:
            depart = truck["chosen"]["depart_at"]
            chosen[s["store_id"]] = {"name": option, "depart_local": local_hm(depart)}
    return stores, days, ({plan_date: chosen} if chosen else None)


def clear_copy(rows: dict, back: timedelta) -> dict:
    """The same hours `back` earlier, with the fog cleared (temperature and air quality kept)."""
    return {to_iso(from_iso(k) - back): {**v, "fog_band": "none"} for k, v in rows.items()}


def summarise(results: list[dict], plan_date: str, cfg: dict) -> dict:
    pieces = ["shelf_planner", "night_trucks", "rider_dispatch", "safe_checkout"]
    ro = cfg["trucks"]["rush_orders"]
    stores = {}
    for r in results:
        full = r["worlds"]["full"]
        sales = full["orders"] * ro["aov_rs"]
        stores[r["store_id"]] = {
            "cash_saved": r["savings"],
            "orders_kept": r["orders_kept"],
            "goodwill": r["goodwill"],
            "truck": full["truck"],
            "dense_fog_hours": r["dense_fog_hours"],
            "orders": full["orders"],
            "sales_rs": round(sales, 2),
            "costs": {w: {k: v for k, v in r["worlds"][w].items() if k.endswith("_rs") or k == "lost_units"}
                      for w in r["worlds"]},
            "riders": r["riders"],
        }

    def add(field: str) -> dict:
        out = {p: round(sum(s[field][p] for s in stores.values()), 2) for p in pieces}
        out["total"] = round(sum(out[p] for p in pieces), 2)
        return out

    cash = add("cash_saved")
    sales = sum(s["sales_rs"] for s in stores.values())
    margin = sales * ro["margin_rate"]
    # A believable saving is a few percent of sales and a modest share of what the stores earn.
    sanity = {"cash_share_of_sales": round(cash["total"] / sales, 4) if sales else 0.0,
              "cash_share_of_gross_margin": round(cash["total"] / margin, 4) if margin else 0.0}
    sanity["believable"] = sanity["cash_share_of_gross_margin"] <= 0.25
    return {
        "plan_date": plan_date,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "method": "Same customers and fog, played as a store without Darkflow, with the shelf planner, "
                  "and with the shelf planner + night truck planner; riders and checkout priced on the "
                  "last store's orders with and without Darkflow. Headline is cash only; goodwill "
                  "penalties and fog-driving risk are reported apart.",
        "assumptions": {"phantom_order_share": cfg["twin_day"]["phantom_order_share"],
                        "freshness_hit": cfg["trucks"]["freshness_hit"],
                        "rider_incentive_rs_per_hour": cfg["riders"]["incentive_rs_per_hour"]},
        "cash_saved": cash,
        "orders_kept": add("orders_kept"),
        "goodwill": add("goodwill"),
        "sales_rs": round(sales, 2),
        "sanity": sanity,
        "stores": stores,
    }
