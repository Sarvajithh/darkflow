"""Winter backtest: last winter's real airport fog, turned into the day views the twin-day
simulator plays (core.day), plus the stores, the work chunks and the summary. No network or AWS here.

What Darkflow is allowed to know, and when:
  plan     (22:00 the night before)  last night's fog hour by hour, made worse where the 22:00
                                     airport report shows fog coming (calm, nearly saturated air)
  riders   (22:00 the night before)  the same, but only fog actually seen: a wasted rider booking
                                     costs ~10x a wasted early truck, so riders need more certainty
  recheck  (03:00)                   the hours seen so far; after that, the fog seen at 03:00 is
                                     assumed to last until mid-morning, or the forecast, whichever is worse
  actual                             what the airport measured, hour by hour
Temperature and PM2.5 come from forecasts in the first two views and the airport's own reading in
the last. Every store in a city sees its airport's fog: airports sit on open ground and often read
foggier than the city centre, which is one reason the summary carries a conservative line.
"""

import copy
import csv
import io
import math
import random
import zlib
from datetime import date, datetime, timedelta, timezone

from core.geo import fallback_minutes, point_near
from core.timeutil import IST, floor_local_hour, local_at, to_iso
from core.weather import aqi_band, fog_band

BANDS = ("none", "shallow", "moderate", "dense", "very_dense")  # clearest to thickest
FOGGY = ("dense", "very_dense")
PIECES = ("shelf_planner", "night_trucks", "rider_dispatch", "safe_checkout")
MILE_M, KNOT_MS = 1609.34, 0.5144


def worse(a: str, b: str) -> str:
    return a if BANDS.index(a) >= BANDS.index(b) else b


def band_of(vis_m, cfg: dict) -> str:
    band = fog_band(vis_m, cfg["fog_bands"])
    return "none" if band == "unknown" else band


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):  # "M" (missing) and "T" (trace) in IEM files
        return None


# ---------------------------------------------------------------- reading the sources

def parse_asos(text: str) -> dict:
    """IEM ASOS CSV (UTC, a report every 30 min) -> {UTC ISO of the IST hour: {"vis_m", "temp_c",
    "dewpt_c", "wind_ms"}}. Visibility is the worst report in the hour (a truck meets the worst of
    it); the others are the latest report."""
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        if not row.get("valid"):
            continue
        when = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        h = out.setdefault(to_iso(floor_local_hour(when)), {})
        vis = _num(row.get("vsby"))
        if vis is not None:
            h["vis_m"] = min(h.get("vis_m", math.inf), vis * MILE_M)
        for src, dst in (("tmpf", "temp_c"), ("dwpf", "dewpt_c")):
            v = _num(row.get(src))
            if v is not None:
                h[dst] = round((v - 32) * 5 / 9, 2)
        knots = _num(row.get("sknt"))
        if knots is not None:
            h["wind_ms"] = round(knots * KNOT_MS, 2)
    return out


def parse_open_meteo(forecast: dict, air: dict | None) -> dict:
    """Open-Meteo hourly responses (asked for in IST) -> {UTC ISO hour: {"vis_m", "temp_c", "pm25"}}."""
    f = forecast.get("hourly", {})
    a = (air or {}).get("hourly", {})
    pm = dict(zip(a.get("time", []), a.get("pm2_5", [])))
    vis, temp = f.get("visibility") or [], f.get("temperature_2m") or []
    out = {}
    for i, local in enumerate(f.get("time", [])):
        out[to_iso(datetime.fromisoformat(local).replace(tzinfo=IST))] = {
            "vis_m": vis[i] if i < len(vis) else None,
            "temp_c": temp[i] if i < len(temp) else None,
            "pm25": pm.get(local)}
    return out


def fill_gaps(obs: dict, keys: list[str], max_gap: int) -> tuple[dict, set]:
    """Hours with no visibility report borrow the nearest report up to max_gap hours away.
    Returns the filled rows and the hours that stayed empty."""
    have = [i for i, k in enumerate(keys) if (obs.get(k) or {}).get("vis_m") is not None]
    filled, missing = {}, set()
    for i, k in enumerate(keys):
        if (obs.get(k) or {}).get("vis_m") is not None:
            filled[k] = obs[k]
            continue
        near = [j for j in have if abs(j - i) <= max_gap]
        if not near:
            missing.add(k)
            continue
        donor = obs[keys[min(near, key=lambda j: abs(j - i))]]
        filled[k] = {**donor, **(obs.get(k) or {}), "vis_m": donor["vis_m"]}
    return filled, missing


# ---------------------------------------------------------------- what Darkflow knew

def fog_coming(report: dict | None, cfg: dict) -> str:
    """The fog one airport report points to: fog already seen, or the classic radiation-fog setup
    (air within a couple of degrees of its dew point, almost no wind) that thickens overnight."""
    if not report:
        return "none"
    rule = cfg["backtest"]["booking_rule"]
    seen = band_of(report.get("vis_m"), cfg)
    t, d = report.get("temp_c"), report.get("dewpt_c")
    calm = (report.get("wind_ms") or 0.0) <= rule["calm_wind_ms"]
    coming = rule["likely_band"] if t is not None and d is not None and t - d <= rule["dew_spread_c"] and calm else "none"
    return worse(seen, coming)


def hour_keys(day: str) -> list[str]:
    start = local_at(day, "00:00")
    return [to_iso(start + timedelta(hours=i)) for i in range(24)]


def day_views(day: str, obs: dict, fc: dict, cfg: dict) -> tuple[dict, dict]:
    """The three weather views of one day (see the module docstring) and what each one called."""
    bt = cfg["backtest"]
    until = bt["booking_rule"]["until_local"]
    yesterday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    last_night, today = hour_keys(yesterday), hour_keys(day)
    at_22 = fog_coming(obs.get(last_night[21]), cfg)  # the hour ending 22:00
    seen_22 = band_of((obs.get(last_night[21]) or {}).get("vis_m"), cfg)
    at_03 = fog_coming(obs.get(today[2]), cfg)        # the hour ending 03:00
    views = {"plan": {}, "riders": {}, "recheck": {}, "actual": {}}
    calls = {"persistence": [], "plan": [], "recheck": [], "actual": []}
    for i, k in enumerate(today):
        o, f = obs.get(k) or {}, fc.get(k) or {}
        aqi = aqi_band(f.get("pm25"), cfg["aqi_bands"])
        forecast_temp = f.get("temp_c") if f.get("temp_c") is not None else o.get("temp_c")
        seen_temp = o.get("temp_c") if o.get("temp_c") is not None else f.get("temp_c")
        # Known at 22:00 yesterday: up to that hour; later hours repeat the 21:00 report.
        persisted = band_of((obs.get(last_night[min(i, 21)]) or {}).get("vis_m"), cfg)
        planned = worse(persisted, at_22) if i <= until else persisted
        actual = band_of(o.get("vis_m"), cfg)
        rechecked = actual if i < 3 else worse(at_03 if i <= until else "none", band_of(f.get("vis_m"), cfg))
        views["plan"][k] = {"fog_band": planned, "temp_c": forecast_temp, "aqi_band": aqi}
        views["riders"][k] = {"fog_band": worse(persisted, seen_22) if i <= until else persisted,
                              "temp_c": forecast_temp, "aqi_band": aqi}
        views["recheck"][k] = {"fog_band": rechecked, "temp_c": forecast_temp, "aqi_band": aqi}
        views["actual"][k] = {"fog_band": actual, "temp_c": seen_temp, "aqi_band": aqi}
        for name, band in (("persistence", persisted), ("plan", planned), ("recheck", rechecked), ("actual", actual)):
            calls[name].append(band)
    lo, hi = bt["fog_window_local"]
    fog_night = {name: any(b in FOGGY for b in bands[lo:hi + 1]) for name, bands in calls.items()}
    return views, fog_night


def build_days(asos_text: str, forecast: dict, air: dict | None, cfg: dict) -> tuple[list[dict], dict]:
    """The warm-up week and the winter, in order, as core.day expects them; and per night what
    persistence, the 22:00 plan, the 03:00 recheck and the airport called."""
    bt = cfg["backtest"]
    first = date.fromisoformat(bt["start"]) - timedelta(days=bt["warmup_days"])
    last = date.fromisoformat(bt["end"])
    dates = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
    keys = hour_keys((first - timedelta(days=1)).isoformat()) + [k for d in dates for k in hour_keys(d)]
    obs, missing = fill_gaps(parse_asos(asos_text), keys, bt["max_gap_hours"])
    fc = parse_open_meteo(forecast, air)
    days, nights = [], {}
    for d in dates:
        views, fog_night = day_views(d, obs, fc, cfg)
        days.append({"date": d, **views})
        nights[d] = {**fog_night,
                     "low_data": sum(1 for k in hour_keys(d) if k in missing) > bt["low_data_missing_hours"]}
    return days, nights


# ---------------------------------------------------------------- stores and chunks

def make_stores(city: dict, cfg: dict) -> list[dict]:
    """Stores scattered over the city, each fed from one hub on its edge. Same seed, same stores."""
    rng = random.Random(zlib.crc32(city["city"].encode()))
    if "hub_lat" in city:
        hub = (city["hub_lat"], city["hub_lon"])
    else:
        hub = (city["lat"] + city["hub_km"] / 111.0, city["lon"])  # due north of the centre
    code = city["city"][:3].upper()
    stores = []
    for n in range(city["stores"]):
        lat, lon = point_near(rng, city["lat"], city["lon"], city["radius_km"])
        stores.append({"store_id": f"{code}-{n + 1:02d}", "city": city["city"], "lat": round(lat, 5),
                       "lon": round(lon, 5), "receiving_open": "04:00",
                       "route_min": round(fallback_minutes(*hub, lat, lon, cfg["trucks"]["fallback_speed_kmh"]), 1)})
    return stores


def chunk_count(city: dict, cfg: dict) -> int:
    return math.ceil(city["stores"] / cfg["backtest"]["stores_per_hub"])


def chunk_stores(city: dict, index: int, cfg: dict) -> list[dict]:
    """Every n-th store, so a city's chunks come out the same size (15 stores -> 8 + 7)."""
    return make_stores(city, cfg)[index::chunk_count(city, cfg)]


def work_items(cfg: dict) -> list[dict]:
    """One item per (city, chunk of about 10 stores sharing a hub, assumption set)."""
    bt = cfg["backtest"]
    return [{"city": c["city"], "index": i, "variant": v}
            for v in bt["variants"] for c in bt["cities"] for i in range(chunk_count(c, cfg))]


def with_variant(cfg: dict, overrides: dict) -> dict:
    """A copy of the config with dotted-path overrides, e.g. {"twin_day.phantom_order_share": 0}."""
    out = copy.deepcopy(cfg)
    for path, value in overrides.items():
        *parents, leaf = path.split(".")
        node = out
        for p in parents:
            node = node[p]
        node[leaf] = value
    return out


def record(result: dict, city: str, night: dict, cfg: dict) -> dict:
    """One store-day, cut down to what the summary and the dashboard need."""
    full, shelf = result["worlds"]["full"], result["worlds"]["shelf"]
    return {
        "date": result["date"], "store_id": result["store_id"], "city": city,
        "savings": result["savings"], "orders_kept": result["orders_kept"],
        "goodwill": result["goodwill"]["total"],
        "sales_rs": round(full["orders"] * cfg["trucks"]["rush_orders"]["aov_rs"], 2),
        "dense_fog_hours": result["dense_fog_hours"],
        "truck": full["truck"]["option"], "truck_drop": full["truck"]["drop"],
        "regular_drop": shelf["truck"]["drop"], "regular_reject": shelf["truck"]["reject_share"],
        "low_data": night["low_data"],
    }


# ---------------------------------------------------------------- the summary

def totals(recs: list[dict], cfg: dict) -> dict:
    cash = {p: round(sum(r["savings"][p] for r in recs), 2) for p in PIECES}
    cash["total"] = round(sum(cash[p] for p in PIECES), 2)
    kept = {p: round(sum(r["orders_kept"][p] for r in recs), 1) for p in PIECES}
    kept["total"] = round(sum(kept[p] for p in PIECES), 1)
    sales = sum(r["sales_rs"] for r in recs)
    margin = sales * cfg["trucks"]["rush_orders"]["margin_rate"]
    return {
        "store_days": len(recs), "stores": len({r["store_id"] for r in recs}),
        "cash_saved": cash, "orders_kept": kept,
        "goodwill": round(sum(r["goodwill"] for r in recs), 2),
        "cash_per_store_day": round(cash["total"] / len(recs), 2) if recs else 0.0,
        "sales_rs": round(sales, 2),
        "cash_share_of_sales": round(cash["total"] / sales, 4) if sales else 0.0,
        "cash_share_of_gross_margin": round(cash["total"] / margin, 4) if margin else 0.0,
        "fog_store_days": sum(1 for r in recs if r["dense_fog_hours"] > 0),
    }


def calls_scored(nights: list[dict], name: str) -> dict:
    """How one way of calling the night (persistence, the 22:00 plan, the 03:00 recheck) did
    against the airport."""
    hit = sum(1 for n in nights if n[name] and n["actual"])
    miss = sum(1 for n in nights if not n[name] and n["actual"])
    false_alarm = sum(1 for n in nights if n[name] and not n["actual"])
    clear = sum(1 for n in nights if not n[name] and not n["actual"])
    return {"fog_called_and_came": hit, "fog_missed": miss, "false_alarms": false_alarm,
            "clear_called_clear": clear,
            "right_share": round((hit + clear) / len(nights), 3) if nights else 0.0}


def truck_calls(recs: list[dict]) -> dict:
    """Did the early trucks go on the right mornings? 'Needed' means the regular truck would have
    arrived stale or had lines refused that morning."""
    early = [r for r in recs if r["truck"] == "early"]
    needed = [r for r in early if r["regular_drop"] > 0 or r["regular_reject"] > 0]
    return {"early_runs": len(early), "early_needed": len(needed),
            "early_not_needed": len(early) - len(needed),
            "stale_mornings_missed": sum(1 for r in recs if r["truck"] != "early" and r["truck_drop"] > 0),
            "stale_mornings_without_darkflow": sum(1 for r in recs if r["regular_drop"] > 0)}


def summarise(chunks: list[dict], cfg: dict) -> dict:
    """chunks: [{"city", "variant", "records", "nights"}] as the chunk runs wrote them."""
    by_variant = {}
    for c in chunks:
        by_variant.setdefault(c["variant"], []).extend(c["records"])
    used = {v: [r for r in recs if not r["low_data"]] for v, recs in by_variant.items()}
    base = used.get("base") or next(iter(used.values()), [])

    nights = {}  # one per city-night, from any chunk of that city
    for c in chunks:
        for d, n in c["nights"].items():
            nights[(c["city"], d)] = n
    scored = [n for n in nights.values() if not n["low_data"]]

    cities = {}
    for city in sorted({r["city"] for r in base}):
        recs = [r for r in base if r["city"] == city]
        cities[city] = {**totals(recs, cfg),
                        "fog_nights": sum(1 for (c, _), n in nights.items() if c == city and n["actual"] and not n["low_data"])}
    months = {m: totals([r for r in base if r["date"][:7] == m], cfg) for m in sorted({r["date"][:7] for r in base})}

    per_night = {}
    for r in base:
        per_night.setdefault((r["city"], r["date"]), []).append(r["savings"]["total"])
    best = sorted(per_night.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)[:5]

    bt = cfg["backtest"]
    return {
        "period": {"start": bt["start"], "end": bt["end"]},
        "headline": {v: {"cash_saved": t["cash_saved"]["total"], "orders_kept": t["orders_kept"]["total"],
                         "cash_share_of_gross_margin": t["cash_share_of_gross_margin"]}
                     for v, t in ((v, totals(recs, cfg)) for v, recs in used.items())},
        "variants": {v: totals(recs, cfg) for v, recs in used.items()},
        "assumption_sets": bt["variants"],
        "cities": cities,
        "months": months,
        "night_calls": {name: calls_scored(scored, name) for name in ("persistence", "plan", "recheck")},
        "fog_nights": sum(1 for n in scored if n["actual"]),
        "city_nights": len(scored),
        "trucks": truck_calls(base),
        "best_nights": [{"city": c, "date": d, "cash_per_store": round(sum(v) / len(v), 2)} for (c, d), v in best],
        "skipped_store_days": sum(1 for r in by_variant.get("base", []) if r["low_data"]),
        "method": "Each store-day played three ways on the same customers and fog: no software, the shelf "
                  "planner, and the shelf planner + night truck planner; riders and checkout priced with and "
                  "without Darkflow. Darkflow books at 22:00 and rechecks at 03:00 using only what was "
                  "observed by then; outcomes use the fog the airport measured. Cash only in the headline.",
    }


def store_totals(chunks: list[dict]) -> list[dict]:
    """Each store's winter on the base assumptions, with its position, for the dashboard map."""
    out = []
    for c in chunks:
        if c["variant"] != "base":
            continue
        for s in c["stores"]:
            recs = [r for r in c["records"] if r["store_id"] == s["store_id"] and not r["low_data"]]
            out.append({**s, "cash_saved": round(sum(r["savings"]["total"] for r in recs), 2),
                        "orders_kept": round(sum(r["orders_kept"]["total"] for r in recs), 1),
                        "early_trucks": sum(1 for r in recs if r["truck"] == "early")})
    return sorted(out, key=lambda s: s["store_id"])
