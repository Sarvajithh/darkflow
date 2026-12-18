"""Twin day: the same store-days played as three stores, with the same customers and the same fog.

  none   a store without software: orders up to a week's average sales + 10%, pickers often grab
         the newest batch, no markdowns, every truck leaves at the regular time.
  shelf  + the shelf planner: forecast ordering, FEFO picking, markdowns. Trucks still regular.
  full   + the night truck planner's departure times.

Riders and checkout don't change what is on the shelf, so they are priced on the `full` store's
orders twice: with and without the rider plan and batching, with and without holds.

Each piece's saving is the step from one store to the next, so nothing is counted twice. Every
decision on the Darkflow side calls the same core functions the live system uses.

Weather: {"fog_band", "temp_c", "aqi_band"} rows keyed by UTC ISO hour, like the live system.
Each day carries three views of it: what the planner saw at 22:00 the night before ("plan"), at
03:00 ("recheck"), and what really happened ("actual"). Decisions use the first two; outcomes use
the last. An optional "riders" view is a stricter 22:00 view for rider bookings (see core.backtest).
"""

import math
import random
import zlib
from datetime import timedelta
from statistics import fmean

from core import trucks as tk
from core.atrisk import assess, markdown_pct
from core.forecast import hourly_mean
from core.orders import poisson
from core.ordering import order_quantity, projected_sellable
from core.rider_supply import clear_day_shifts, late_order_rs, login_factor, on_shift, plan_hours
from core.seeding import clear_day_orders
from core.timeutil import IST, local_at, to_iso

WORLDS = ("none", "shelf", "full")
# Cash: rupees that really leave or never reach the till (margin lost, stock thrown away, discounts,
# refunds, overhead). Goodwill penalties and fog-driving risk steer DECISIONS, but they are not cash,
# so they are reported separately and never in the headline.
CASH_BUCKETS = ("stockout_rs", "waste_rs", "discount_rs", "stale_rs", "refunds_rs", "reject_rs", "overhead_rs")
OTHER_BUCKETS = ("goodwill_rs", "safety_rs", "lost_units")


# ---------------------------------------------------------------- small helpers

def hours_of(day: str, start: int = 0, n: int = 24) -> list:
    return [local_at(day, "00:00") + timedelta(hours=start + i) for i in range(n)]


def mean_units(sku: dict, hour, weather: dict, cfg: dict) -> float:
    return hourly_mean(sku, hour, weather.get(to_iso(hour)), cfg)


def batch(sku_id: str, qty: int, expiry, tag: str) -> dict:
    """Same shape as a live inventory batch, so the live FEFO and at-risk code can read it."""
    iso = to_iso(expiry)
    return {"sk": f"{iso}#{tag}", "batch_id": tag, "bin": "-", "qty": qty, "expiry": iso, "sku_id": sku_id}


def take(batches: list[dict], qty: int, newest_first: bool) -> int:
    """Remove up to qty units, oldest expiry first (FEFO) or newest first. Returns units short."""
    for b in sorted(batches, key=lambda x: x["sk"], reverse=newest_first):
        if qty == 0:
            break
        n = min(qty, b["qty"])
        b["qty"] -= n
        qty -= n
    return qty


def thin(n: int, share: float, u: float) -> int:
    """How many of n customers a `share` effect removes, rounded with a shared random number so
    every store loses the same customers."""
    return min(n, int(n * share + u))


# ---------------------------------------------------------------- ordering

def darkflow_order(sku: dict, batches: list[dict], day: str, weather: dict, cfg: dict) -> int:
    o = cfg["ordering"]
    arrival = local_at(day, o["default_arrival_local"])
    before = sum(mean_units(sku, h, weather, cfg) for h in hours_of(day, 0, arrival.astimezone(IST).hour))
    coverage = sum(mean_units(sku, arrival + timedelta(hours=i), weather, cfg) for i in range(o["coverage_hours"]))
    sellable = projected_sellable(batches, arrival, before, o["sellable_buffer_hours"])
    return order_quantity(sku, coverage, sellable, o["stockout_penalty"],
                          o["coverage_hours"] + o["sellable_buffer_hours"])["qty"]


def baseline_order(history: list[float], batches: list[dict], td: dict) -> int:
    """Order up to the last week's average daily sales plus a safety share, minus what's on hand.
    No forecast: fog surges, cold waves and festivals are only seen after they've happened."""
    target = fmean(history[-td["baseline_history_days"]:]) * (1 + td["baseline_safety_share"])
    # round first: 100 x 1.1 is 110.00000000000001 in floating point, which ceil turns into 111
    return max(0, math.ceil(round(target - sum(b["qty"] for b in batches), 6)))


# ---------------------------------------------------------------- trucks

def truck_inputs(batches_by_sku: dict, lines: dict, day: str, weather: dict, skus: dict, cfg: dict):
    """What the night truck planner needs: fresh-enough leftovers at the rush, and orders per hour."""
    t, ro = cfg["trucks"], cfg["trucks"]["rush_orders"]
    rush = local_at(day, t["rush_start_local"])
    fresh = {}
    for sku_id in lines:
        sku = skus[sku_id]
        if sku["category"] not in ro["fresh_categories"]:
            continue
        before = sum(mean_units(sku, h, weather, cfg) for h in hours_of(day, 0, rush.astimezone(IST).hour))
        fresh[sku_id] = {
            "leftover": projected_sellable(batches_by_sku[sku_id], rush, before,
                                           ro["fresh_min_share"] * sku["shelf_life_h"]),
            "hourly": [mean_units(sku, rush + timedelta(hours=i), weather, cfg) for i in range(t["lost_sales_hours"])],
        }
    day_hours = t["freshness_hit"]["day_hours"]
    items = cfg["order_generator"]["items_mean"]
    day_orders = [sum(mean_units(s, rush + timedelta(hours=i), weather, cfg) for s in skus.values()) / items
                  for i in range(day_hours)]
    return fresh, day_orders


def road(store: dict, sday: dict, view: str) -> tuple[list[str], dict]:
    """The fog a truck drives through: the store's own route points when we have them (live stores,
    same as the live planner), otherwise one 'road' with the city's fog (backtest)."""
    if sday.get("road"):
        return store["route_points"], sday["road"]
    return ["road"], {"road": sday[view]}


def truck_outcome(option: dict, store: dict, day: str, points: list[str], weather: dict, lines: dict,
                  skus: dict, cfg: dict) -> dict:
    """What really happens to a truck leaving at the option's time, on the fog that really came."""
    t = cfg["trucks"]
    depart = local_at(day, option["depart_local"])
    d = tk.drive(store["route_min"], points, depart, weather, cfg["fog_travel_slowdown"], t["road_rush"])
    opens = local_at(day, store.get("receiving_open", "04:00"))
    ready = max(d["arrive"], opens) + timedelta(minutes=t["unload_minutes"])
    procured = local_at(day, t["procured_local"])
    regular = local_at(day, next(o["depart_local"] for o in t["options"] if o["name"] == t["baseline_option"]))
    rej = tk.rejection(d["minutes"], d["arrive"], procured, lines, skus, t)
    over = tk.hours_over_safe(d["minutes"], depart, regular, t)
    return {
        "option": option["name"], "depart": tk.local_hm(to_iso(depart)), "arrive": tk.local_hm(to_iso(d["arrive"])),
        "ready": ready, "procured": procured, "reject_share": rej["share"], "refused": rej["refused_lines"],
        "drop": tk.sales_drop(over, t["freshness_hit"]),
        "overhead_rs": t["early_overhead_rs"] if option["name"] == "early" else 0.0,
        "safety_rs": d["very_dense_min"] / 60 * t["very_dense_penalty_rs_per_hour"],
    }


def choose_departures(stores: list[dict], states: dict, orders: dict, day: dict, skus: dict, cfg: dict,
                      seed: int) -> dict:
    """The night truck planner for one hub: book early slots on the 22:00 view, re-check at 03:00
    (only booked trucks may still go early), exactly like the live workflow."""
    t, td = cfg["trucks"], cfg["twin_day"]
    slots = max(1, round(len(stores) * t["early_dock_slots"] / 5))  # Delhi: 2 early slots per 5 stores
    def options_for(view: str) -> dict:
        out = {}
        for s in stores:
            sid = s["store_id"]
            lines = {k: {"qty": q} for k, q in orders[sid].items() if q > 0}
            sday = store_day(day, sid)
            points, road_weather = road(s, sday, view)
            fresh, day_orders = truck_inputs(states[sid]["full"]["batches"], lines, day["date"], sday[view], skus, cfg)
            out[sid] = tk.plan_options(s["route_min"], points, road_weather, day["date"], lines, skus,
                                       fresh, day_orders, cfg, seed=zlib.crc32(f"{seed}{sid}{day['date']}".encode()),
                                       receiving_open=s.get("receiving_open", "04:00"),
                                       simulations=td["truck_simulations"])
        return out

    booked = tk.assign(options_for("plan"), slots)
    final = tk.assign(options_for("recheck"), slots, {sid for sid, c in booked.items() if c["option"] == "early"})
    # Turn the chosen cost row back into a departure time option.
    return {sid: {"name": c["option"], "depart_local": tk.local_hm(c["depart_at"])} for sid, c in final.items()}


# ---------------------------------------------------------------- riders and checkout

def rider_costs(orders_by_hour: list[float], day: dict, roster: list[dict], skus: dict, cfg: dict,
                darkflow: bool) -> dict:
    """Hour by hour: how many orders the riders who actually show up can carry, and what the
    overflow costs. Darkflow books extra riders the night before where its 22:00 plan shows a gap,
    and puts two nearby orders on one trip at busy hours."""
    r, td, ro = cfg["riders"], cfg["twin_day"], cfg["trucks"]["rush_orders"]
    hours = hours_of(day["date"])
    items = cfg["order_generator"]["items_mean"]
    extra = [0] * 24
    if darkflow:
        view = day.get("riders") or day["plan"]
        plan = plan_hours([{
            "hour": to_iso(h), "local_hour": i,
            "orders": sum(mean_units(s, h, view, cfg) for s in skus.values()) / items,
            "fog_band": (view.get(to_iso(h)) or {}).get("fog_band"),
            "temp_c": (view.get(to_iso(h)) or {}).get("temp_c"),
        } for i, h in enumerate(hours)], roster, r, late_order_rs(r, ro))
        extra = [p["book"] for p in plan]
    backlog = late = cancelled = 0.0
    hourly = []
    for i, h in enumerate(hours):
        w = day["actual"].get(to_iso(h)) or {}
        band = w.get("fog_band") or "none"
        scheduled = sum(1 for rd in roster if on_shift(rd, i))
        riders = scheduled * login_factor(i, band, w.get("temp_c"), r) + extra[i]
        trips = riders * 60 / (r["trip_minutes_base"] * r["fog_rider_slowdown"].get(band, 1.0))
        demand = backlog + orders_by_hour[i]
        share = td["batch_share_peak"] * min(1.0, demand / td["batch_share_full_at_orders"]) if darkflow else 0.0
        capacity = trips / (1 - share / 2)  # a shared trip carries two orders
        overflow = max(0.0, demand - capacity)
        new_late = max(0.0, overflow - backlog)  # orders already late last hour aren't charged twice
        late += new_late
        cancelled += new_late * r["late_cancel_share"]
        backlog = overflow - new_late * r["late_cancel_share"]
        hourly.append({"riders": round(riders, 1), "late": round(new_late, 2), "shared": round(share, 2)})
    cash = (cancelled * ro["aov_rs"] * ro["margin_rate"] + (late - cancelled) * r["late_coupon_rs"]
            + sum(extra) * r["incentive_rs_per_hour"])
    return {"late_orders": round(late, 1), "cancelled": round(cancelled, 1), "extra_rider_hours": sum(extra),
            "cash_rs": round(cash, 2), "goodwill_rs": round(cancelled * ro["lost_order_penalty_rs"], 2),
            "hourly": hourly}


def clear_day_roster(skus: dict, cfg: dict) -> list[dict]:
    """The same staggered clear-day shifts the live store is seeded with (see clear_day_shifts)."""
    shifts = clear_day_shifts(clear_day_orders(list(skus.values()), cfg), cfg["riders"])
    return [{"shift_start": a, "shift_end": b} for a, b in shifts]


def checkout_cost(orders: float, cfg: dict, holds: bool) -> dict:
    """Without holds (and shelf counts), a share of orders is sold stock that isn't there: the
    customer pays, gets cancelled, is refunded, and may not come back."""
    td, ro = cfg["twin_day"], cfg["trucks"]["rush_orders"]
    oversold = 0.0 if holds else orders * td["phantom_order_share"]
    return {"oversold": round(oversold, 1),
            "cash_rs": round(oversold * (ro["aov_rs"] * ro["margin_rate"] + td["refund_processing_rs"]), 2),
            "goodwill_rs": round(oversold * td["oversell_penalty_rs"], 2)}


# ---------------------------------------------------------------- the day itself

def new_state(store: dict, skus: dict, cfg: dict, first_day: str) -> dict:
    """Day-zero shelves: about half a typical day of stock bought the previous morning."""
    procured = local_at(first_day, cfg["trucks"]["procured_local"]) - timedelta(days=1)
    typical = {k: sum(s["base_units_per_hour"] * p for p in cfg["hourly_profile"]) for k, s in skus.items()}
    return {
        "batches": {k: [batch(k, round(typical[k] * 0.5), procured + timedelta(hours=s["shelf_life_h"]), "D0")]
                    for k, s in skus.items()},
        "history": {k: [typical[k]] * cfg["twin_day"]["baseline_history_days"] for k in skus},
        "markdowns": {},
    }


def play_day(world: str, st: dict, store: dict, day: dict, order: dict, truck: dict, draws: dict,
             skus: dict, cfg: dict) -> dict:
    """One store, one world, 24 hours. Mutates the store's state; returns money and orders."""
    td, t, ro = cfg["twin_day"], cfg["trucks"], cfg["trucks"]["rush_orders"]
    darkflow = world != "none"
    items = cfg["order_generator"]["items_mean"]
    out = {k: 0.0 for k in CASH_BUCKETS + OTHER_BUCKETS}
    out["overhead_rs"], out["safety_rs"] = truck["overhead_rs"], truck["safety_rs"]
    penalty = cfg["ordering"]["stockout_penalty"]
    orders_by_hour, sold_today = [], {k: 0 for k in skus}
    hourly = []  # for the dashboard's replay: what each hour looked like
    delivered = False
    for i, h in enumerate(hours_of(day["date"])):
        if not delivered and h + timedelta(hours=1) > truck["ready"]:
            delivered = True
            for sku_id, qty in order.items():
                sku = skus[sku_id]
                keep = 0 if sku_id in truck["refused"] else round(qty * (1 - truck["reject_share"]))
                out["reject_rs"] += (qty - keep) * sku["cost"]
                if keep:
                    st["batches"][sku_id].append(batch(sku_id, keep, truck["procured"] + timedelta(hours=sku["shelf_life_h"]),
                                                       f"T{day['date']}"))
        units_hour = short_hour = stale_hour = 0
        for sku_id, sku in skus.items():
            n, u = draws[i][sku_id]
            fresh = sku["category"] in ro["fresh_categories"]
            if delivered and fresh and truck["drop"] > 0:
                gone = thin(n, truck["drop"], u)
                out["stale_rs"] += gone * (sku["price"] - sku["cost"])
                out["goodwill_rs"] += gone * penalty
                out["lost_units"] += gone
                stale_hour += gone
                n -= gone
            batches = st["batches"][sku_id]
            md = st["markdowns"].get(sku_id) if darkflow else None
            if md:
                marked = [b for b in batches if b["batch_id"] in md["batches"] and b["qty"] > 0]
                extra = thin(n, td["markdown_lift_per_10pct"] * md["pct"] / 10, u) if marked else 0
                # Discounted units come off the marked (oldest) batches first; FEFO does that anyway.
                discounted = min(n + extra, sum(b["qty"] for b in marked))
                out["discount_rs"] += discounted * sku["price"] * md["pct"] / 100
                take(batches, extra, newest_first=False)
            if darkflow:
                short = take(batches, n, newest_first=False)
            else:
                newest = round(n * td["baseline_newest_pick_share"])
                short = take(batches, newest, newest_first=True)
                short = take(batches, n - newest + short, newest_first=False)
            out["stockout_rs"] += short * (sku["price"] - sku["cost"])
            out["goodwill_rs"] += short * penalty
            out["lost_units"] += short
            short_hour += short
            sold_today[sku_id] += n - short
            units_hour += n - short
            # Anything that expires during this hour is thrown away at cost.
            end = to_iso(h + timedelta(hours=1))
            for b in batches:
                if b["qty"] > 0 and b["expiry"] <= end:
                    out["waste_rs"] += b["qty"] * sku["cost"]
                    b["qty"] = 0
            st["batches"][sku_id] = [b for b in batches if b["qty"] > 0]
        orders_h = units_hour / items
        orders_by_hour.append(orders_h)
        hourly.append({"orders": round(orders_h, 2), "short": round(short_hour / items, 2),
                       "stale": round(stale_hour / items, 2)})
        if delivered and truck["drop"] > 0:
            out["refunds_rs"] += (orders_h * ro["fresh_dependent_share"] * t["freshness_hit"]["refund_rate"]
                                  * ro["aov_rs"] * t["freshness_hit"]["refund_share_of_basket"])
        if darkflow and i in td["scan_local_hours"]:
            scan_markdowns(st, h, day, skus, cfg)
    for k, v in sold_today.items():
        st["history"][k].append(v)
    out = {k: round(v, 2) for k, v in out.items()}
    out["cash_rs"] = round(sum(out[k] for k in CASH_BUCKETS), 2)
    out["orders"] = round(sum(orders_by_hour), 1)
    out["_orders_by_hour"] = orders_by_hour
    out["_hourly"] = hourly
    return out


def scan_markdowns(st: dict, now, day: dict, skus: dict, cfg: dict) -> None:
    """The at-risk scanner: forecast what each batch will sell before it expires, mark down the rest."""
    look = cfg["at_risk"]["lookahead_hours"]
    st["markdowns"] = {}
    for sku_id, sku in skus.items():
        p50 = [mean_units(sku, now + timedelta(hours=i), day["plan"], cfg) for i in range(look)]
        risk = assess(sku, st["batches"][sku_id], p50, now, now, cfg)
        if risk:
            st["markdowns"][sku_id] = {
                "pct": markdown_pct(risk["projected_unsold"], risk["units_at_risk"], cfg["markdown_ladder"]),
                "batches": {b["batch_id"] for b in risk["batches"]},
            }


def store_day(day: dict, store_id: str) -> dict:
    """A day's weather as one store sees it: the city-wide views, unless the day carries the
    store's own ({"stores": {store_id: {"plan", "recheck", "actual"}}}, used for the live stores)."""
    return {**day, **day.get("stores", {}).get(store_id, {})}


def simulate_city(stores: list[dict], days: list[dict], skus: dict, cfg: dict, seed: int = 1,
                  warmup_days: int = 2, departures: dict | None = None) -> list[dict]:
    """stores: [{"store_id", "route_min", "lat", "lon", "receiving_open"?}] sharing one hub.
    days: [{"date", "plan", "recheck", "actual"}] in order. Returns one result per store-day after
    the warm-up days (the first days only settle the shelves and the baseline's sales history).
    departures: {date: {store_id: {"name", "depart_local"}}} uses decisions already made (the live
    night plan) instead of making them again, so the rupees match what the live planner did."""
    states = {s["store_id"]: {w: new_state(s, skus, cfg, days[0]["date"]) for w in WORLDS} for s in stores}
    regular = next(o for o in cfg["trucks"]["options"] if o["name"] == cfg["trucks"]["baseline_option"])
    results = []
    for n, day in enumerate(days):
        orders = {}
        for s in stores:
            sid = s["store_id"]
            for w in WORLDS:
                st = states[sid][w]
                orders[(sid, w)] = {
                    k: (baseline_order(st["history"][k], st["batches"][k], cfg["twin_day"]) if w == "none"
                        else darkflow_order(sku, st["batches"][k], day["date"], store_day(day, sid)["plan"], cfg))
                    for k, sku in skus.items()}
        chosen = (departures or {}).get(day["date"]) or choose_departures(
            stores, states, {s["store_id"]: orders[(s["store_id"], "full")] for s in stores}, day, skus, cfg, seed)
        for s in stores:
            sid = s["store_id"]
            sday = store_day(day, sid)
            rng = random.Random(zlib.crc32(f"{seed}{sid}{day['date']}".encode()))
            draws = [{k: (poisson(rng, mean_units(sku, h, sday["actual"], cfg)), rng.random())
                      for k, sku in skus.items()} for h in hours_of(day["date"])]
            played = {}
            for w in WORLDS:
                lines = {k: {"qty": q} for k, q in orders[(sid, w)].items() if q > 0}
                truck = truck_outcome(chosen.get(sid, regular) if w == "full" else regular, s, day["date"],
                                      *road(s, sday, "actual"), lines, skus, cfg)
                played[w] = play_day(w, states[sid][w], s, sday, orders[(sid, w)], truck, draws, skus, cfg)
                played[w]["truck"] = {k: truck[k] for k in ("option", "depart", "arrive", "drop", "reject_share")}
                played[w]["truck"]["ready"] = tk.local_hm(to_iso(truck["ready"]))
            if n < warmup_days:
                continue
            by_hour = {w: played[w].pop("_orders_by_hour") for w in WORLDS}
            shelf_hours = {w: played[w].pop("_hourly") for w in WORLDS}
            roster = clear_day_roster(skus, cfg)
            # Riders and checkout only see the orders the shelf could fill in that world: an order that
            # never left the store can't be delivered late. Each step below changes one thing, so the
            # four pieces add up exactly to (no Darkflow at all) minus (all of Darkflow):
            #   none -> shelf -> full, all with today's riders and checkout; then Darkflow riders; then holds.
            # Serving more orders puts more load on today's riders, so the shelf and truck pieces carry
            # that small cost themselves.
            riders_base = {w: rider_costs(by_hour[w], sday, roster, skus, cfg, darkflow=False) for w in WORLDS}
            riders_dark = rider_costs(by_hour["full"], sday, roster, skus, cfg, darkflow=True)
            check_base = {w: checkout_cost(played[w]["orders"], cfg, holds=False) for w in WORLDS}
            check_dark = checkout_cost(played["full"]["orders"], cfg, holds=True)
            items = cfg["order_generator"]["items_mean"]

            def step(a: str, b: str, field: str) -> float:
                """What going from world a to world b saves, today's riders and checkout included."""
                if field == "orders":
                    lost = lambda w: (played[w]["lost_units"] / items + riders_base[w]["cancelled"]  # noqa: E731
                                      + check_base[w]["oversold"])
                    return round(lost(a) - lost(b), 1)
                key = "cash_rs" if field == "cash" else "goodwill_rs"
                total = lambda w: (played[w][key] + riders_base[w][key] + check_base[w][key]  # noqa: E731
                                   + (played[w]["safety_rs"] if field == "goodwill" else 0.0))
                return round(total(a) - total(b), 2)

            savings = {  # cash only: the headline
                "shelf_planner": step("none", "shelf", "cash"),
                "night_trucks": step("shelf", "full", "cash"),
                "rider_dispatch": round(riders_base["full"]["cash_rs"] - riders_dark["cash_rs"], 2),
                "safe_checkout": round(check_base["full"]["cash_rs"] - check_dark["cash_rs"], 2),
            }
            savings["total"] = round(sum(savings.values()), 2)
            orders_kept = {  # customers who got their order instead of walking away
                "shelf_planner": step("none", "shelf", "orders"),
                "night_trucks": step("shelf", "full", "orders"),
                "rider_dispatch": round(riders_base["full"]["cancelled"] - riders_dark["cancelled"], 1),
                "safe_checkout": round(check_base["full"]["oversold"] - check_dark["oversold"], 1),
            }
            orders_kept["total"] = round(sum(orders_kept.values()), 1)
            goodwill = {  # penalty value of those customers, plus fog-driving risk avoided: not cash
                "shelf_planner": step("none", "shelf", "goodwill"),
                "night_trucks": step("shelf", "full", "goodwill"),
                "rider_dispatch": round(riders_base["full"]["goodwill_rs"] - riders_dark["goodwill_rs"], 2),
                "safe_checkout": round(check_base["full"]["goodwill_rs"] - check_dark["goodwill_rs"], 2),
            }
            goodwill["total"] = round(sum(goodwill.values()), 2)
            results.append({
                "date": day["date"], "store_id": sid,
                "dense_fog_hours": sum(1 for h in hours_of(day["date"])
                                       if (sday["actual"].get(to_iso(h)) or {}).get("fog_band") in ("dense", "very_dense")),
                "worlds": played,
                # "baseline" is the real without-Darkflow day: today's riders on the orders that world filled.
                "riders": {"baseline": riders_base["none"], "darkflow": riders_dark,
                           "baseline_on_darkflow_orders": riders_base["full"]},
                "checkout": {"baseline": check_base["none"], "darkflow": check_dark},
                "savings": savings, "orders_kept": orders_kept, "goodwill": goodwill,
                "hourly": {"shelf": shelf_hours,
                           "fog": [(sday["actual"].get(to_iso(h)) or {}).get("fog_band") or "none"
                                   for h in hours_of(day["date"])]},
            })
    return results
