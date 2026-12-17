"""Night truck planner: when should each store's morning truck leave the hub?

Two steps, both run by the night-plan workflow:
  plan    (16:00 IST)  cost every departure option per truck and book the night-shift (early) slots.
  recheck (03:00 IST)  same costs with the freshest fog forecast; lock departures and log the saving
                       against the baseline (everyone leaves at the regular time).

{"demo": true} makes the workflow skip the wait until 03:00 and run the trucks within minutes; the
plan itself still uses the real morning times.
"""

import json
import zlib
from datetime import datetime, timedelta, timezone

from core import trucks as tk
from core.forecast import forecast, total_p50
from core.geo import fallback_minutes
from core.inventory import batch_pk
from core.ledger import ledger_event
from core.ordering import projected_sellable
from core.timeutil import floor_local_hour, local_at, local_date, next_local_time, to_iso
from handlers.common import (get_item, load_config, load_skus, query_batches, scan_all, set_fields,
                             weather_by_hour, write_ledger)


def handler(event, context):
    event = event or {}
    options = event.get("options") or {}  # the workflow passes its whole input here
    step = event.get("step", "plan")
    demo = bool(event.get("demo") or options.get("demo"))
    now = datetime.now(timezone.utc)
    cfg, skus = load_config(), load_skus()
    t = cfg["trucks"]
    plan_date = event.get("plan_date") or local_date(next_local_time(now, cfg["ordering"]["default_arrival_local"]))

    places = scan_all("stores")
    hub = next(p for p in places if p["kind"] == "hub")
    stores = [p for p in places if p["kind"] == "store"]

    trucks, options_by_truck, ctx = {}, {}, {}
    for store in stores:
        key = {"truck_id": f"T-{store['store_id']}", "plan_date": plan_date}
        truck = get_item("trucks", key)
        if not truck:
            continue  # the replenishment planner hasn't planned a load for this store yet
        trucks[key["truck_id"]] = truck
        costs, base_min, points = cost_options(store, hub, truck, plan_date, cfg, skus, now)
        options_by_truck[key["truck_id"]] = costs
        ctx[key["truck_id"]] = (store, key, base_min, points)

    # At 03:00 the night shift is already set: only trucks booked early at 16:00 can still go early.
    allowed = None
    if step == "recheck":
        allowed = {tid for tid, tr in trucks.items() if tr.get("booked_option") == "early"}
    chosen = tk.assign(options_by_truck, t["early_dock_slots"], allowed)

    summary, ledger, runs = {}, [], []
    for tid, choice in chosen.items():
        store, key, base_min, points = ctx[tid]
        baseline = options_by_truck[tid][t["baseline_option"]]
        saved = round(baseline["total_rs"] - choice["total_rs"], 2)
        lo, hi = tk.saving_range(baseline, choice)
        why = tk.reason(store["name"], choice, options_by_truck[tid], t["baseline_option"])
        fields = {
            "status": "locked" if step == "recheck" else "planned",
            "options": {k: tk.without_samples(v) for k, v in options_by_truck[tid].items()},
            "chosen": tk.without_samples(choice),
            "baseline": tk.without_samples(baseline),
            "saved_rs": saved,
            "saved_p10_rs": round(lo, 2),
            "saved_p90_rs": round(hi, 2),
            "reason": why,
            "depart_at": choice["depart_at"],
            "arrive_at": choice["arrive_at"],
            "procured_at": to_iso(local_at(plan_date, t["procured_local"])),
            "route_min_clear": round(base_min, 1),
            "route_points": points,
            f"{step}_at": to_iso(now),
        }
        if step == "plan":
            fields["booked_option"] = choice["option"]
        set_fields("trucks", key, fields)
        summary[store["store_id"]] = {"option": choice["option"], "depart": tk.local_hm(choice["depart_at"]),
                                      "arrive": tk.local_hm(choice["arrive_at"]), "saved_rs": saved,
                                      "saved_range_rs": [round(lo), round(hi)]}

        if step == "recheck":
            e = ledger_event("truck_saving", store["store_id"], "-", 0, saved, now,
                             option=choice["option"], baseline_rs=baseline["total_rs"],
                             chosen_rs=choice["total_rs"],
                             lost_sales_avoided_rs=round(baseline["lost_sales_rs"] - choice["lost_sales_rs"], 2),
                             rejection_avoided_rs=round(baseline["rejection_rs"] - choice["rejection_rs"], 2),
                             safety_avoided_rs=round(baseline["safety_rs"] - choice["safety_rs"], 2),
                             overhead_rs=choice["overhead_rs"], saved_p10_rs=round(lo, 2),
                             saved_p90_rs=round(hi, 2), reason=why, plan_date=plan_date)
            # A fixed id makes a re-run overwrite this truck's saving instead of counting it twice.
            e["event_id"] = f"truck#{plan_date}#{store['store_id']}"
            ledger.append(e)
            runs.append({"truck_id": tid, "plan_date": plan_date, "depart_at": choice["depart_at"],
                         "arrive_at": choice["arrive_at"]})
    write_ledger(ledger)

    result = {"step": step, "plan_date": plan_date, "demo": demo,
              "total_saved_rs": round(sum(s["saved_rs"] for s in summary.values()), 2), "stores": summary}
    if step == "plan":
        recheck = local_at(plan_date, "03:00")
        result["recheck_at"] = to_iso(now + timedelta(minutes=1) if demo or recheck < now else recheck)
    else:
        result["trucks"] = schedule_runs(runs, now, demo)
    print(json.dumps(result))
    return result


def cost_options(store, hub, truck, plan_date, cfg, skus, now):
    """Cheapest cost of each option name (early / regular / wait) for one truck."""
    t = cfg["trucks"]
    sid = store["store_id"]
    base_min = store.get("route_base_min") or fallback_minutes(
        hub["lat"], hub["lon"], store["lat"], store["lon"], t["fallback_speed_kmh"])
    # Without a fetched route (scripts.routes) we only know the fog at both ends of the road.
    points = store.get("route_points") or [hub["store_id"], sid]

    window_start = local_at(plan_date, "02:00")
    weather = {p: weather_by_hour(p, window_start, local_at(plan_date, "13:00")) for p in points}
    procured = local_at(plan_date, t["procured_local"])
    rush = local_at(plan_date, t["rush_start_local"])
    receiving_open = local_at(plan_date, store.get("receiving_open", "04:00"))
    ro, hours = t["rush_orders"], t["lost_sales_hours"]
    fresh, orders_per_hour = rush_exposure(sid, truck.get("lines", {}), skus, cfg, now, rush)
    shortfall = tk.fresh_shortfall(fresh, hours)
    # Same seed for a store and date, so a re-run (or the 03:00 re-check) replays the same mornings.
    mornings = tk.simulate_mornings(orders_per_hour, ro, seed=zlib.crc32(f"{sid}{plan_date}".encode()))

    costs = []
    for opt in t["options"]:
        depart = local_at(plan_date, opt["depart_local"])
        d = tk.drive(base_min, points, depart, weather, cfg["fog_travel_slowdown"], t["road_rush"])
        # A truck that arrives before the store opens for receiving waits at the gate.
        ready = max(d["arrive"], receiving_open) + timedelta(minutes=t["unload_minutes"])
        late_hours = max(0.0, (ready - rush).total_seconds() / 3600)
        lost = tk.lost_order_costs(mornings, late_hours, shortfall, ro)
        rej = tk.rejection(d["minutes"], d["arrive"], procured, truck.get("lines", {}), skus, t)
        costs.append(tk.option_cost(opt["name"], depart, d, lost, rej, t))
    return tk.best_per_option(costs), base_min, points


def rush_exposure(sid, lines, skus, cfg, now, rush):
    """What the morning rush looks like if no truck came:
    - per fresh SKU on the truck: units still FRESH ENOUGH at rush start (at least fresh_min_share
      of their shelf life left; older stock eats demand first, FEFO), and hourly demand after;
    - expected customer orders per rush hour, across all products."""
    t, ro = cfg["trucks"], cfg["trucks"]["rush_orders"]
    weather = weather_by_hour(sid, floor_local_hour(now), rush + timedelta(hours=t["lost_sales_hours"]))
    hours_before = max(0, int((rush - floor_local_hour(now)).total_seconds() // 3600))
    fresh = {}
    for sku_id in lines:
        sku = skus[sku_id]
        if sku["category"] not in ro["fresh_categories"]:
            continue
        batches = query_batches(batch_pk(sid, sku_id))
        before = total_p50(forecast(sku, now, hours_before, weather, cfg))
        fresh[sku_id] = {
            "leftover": projected_sellable(batches, rush, before, ro["fresh_min_share"] * sku["shelf_life_h"]),
            "hourly": [h["p50"] for h in forecast(sku, rush, t["lost_sales_hours"], weather, cfg)],
        }
    units = [0.0] * t["lost_sales_hours"]
    for sku in skus.values():
        for i, h in enumerate(forecast(sku, rush, t["lost_sales_hours"], weather, cfg)):
            units[i] += h["p50"]
    items_per_order = cfg["order_generator"]["items_mean"]
    return fresh, [u / items_per_order for u in units]


def schedule_runs(runs: list[dict], now: datetime, demo: bool) -> list[dict]:
    """Times the workflow waits for. Real plan times normally; in demo, a minute apart, in the same
    order the real trucks leave, so the whole night plays out in a few minutes."""
    runs = sorted(runs, key=lambda r: r["depart_at"])
    for i, r in enumerate(runs):
        if demo:
            go = now + timedelta(minutes=1 + i)
            r["go_at"], r["arrive_by"] = to_iso(go), to_iso(go + timedelta(minutes=2))
        else:
            r["go_at"], r["arrive_by"] = r["depart_at"], r["arrive_at"]
    return runs
