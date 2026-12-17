"""Truck planner: for each store's morning truck, cost out early / regular / wait departures,
then give the limited early (night-shift) slots to the trucks that gain most from them."""

import math
import random
from datetime import datetime, timedelta
from statistics import fmean, quantiles

from core.orders import poisson
from core.timeutil import IST, floor_local_hour, from_iso, to_iso

BAND_ORDER = ["none", "shallow", "moderate", "dense", "very_dense"]


def fog_band_at(weather_by_point: dict, point_id: str, t: datetime) -> str:
    row = weather_by_point.get(point_id, {}).get(to_iso(floor_local_hour(t)), {})
    band = row.get("fog_band", "none")
    return band if band in BAND_ORDER else "none"


def drive(base_min: float, points: list[str], depart: datetime, weather_by_point: dict,
          slowdown: dict, road_rush: dict) -> dict:
    """Drive the route stretch by stretch. Each stretch uses the fog at its own midpoint AT THE TIME
    the truck gets there, so a truck that leaves early can outrun fog that builds behind it."""
    n = max(1, len(points))
    t, dense_min, very_dense_min, worst = depart, 0.0, 0.0, "none"
    for p in points or [None]:
        band = fog_band_at(weather_by_point, p, t) if p else "none"
        factor = slowdown.get(band, 1.0)
        if t.astimezone(IST).hour in road_rush["hours"]:
            factor *= road_rush["factor"]
        minutes = base_min / n * factor
        if band in ("dense", "very_dense"):
            dense_min += minutes
        if band == "very_dense":
            very_dense_min += minutes
        if BAND_ORDER.index(band) > BAND_ORDER.index(worst):
            worst = band
        t += timedelta(minutes=minutes)
    return {"minutes": round((t - depart).total_seconds() / 60, 1), "arrive": t, "worst_band": worst,
            "dense_min": round(dense_min, 1), "very_dense_min": round(very_dense_min, 1)}


def fresh_shortfall(per_sku: dict, hours: int) -> list[float]:
    """For each hour of the morning rush, the share of fresh demand the shelf can't serve if the
    truck hasn't been unloaded yet. per_sku[sku] = {"leftover": FRESH-ENOUGH units at rush start,
    "hourly": demand per hour from rush start}. Older stock doesn't count: customers pass it over."""
    out = []
    for h in range(hours):
        need = short = 0.0
        for s in per_sku.values():
            demand = s["hourly"][h] if h < len(s["hourly"]) else 0.0
            sold_before = sum(s["hourly"][:h])
            short += min(demand, max(0.0, sold_before + demand - s["leftover"]))
            need += demand
        out.append(short / need if need else 0.0)
    return out


def simulate_mornings(orders_per_hour: list[float], ro: dict, seed: int) -> list:
    """Simulated morning rushes. Each customer order is (arrival within its hour 0-1, a random
    number for 'does this customer give up', order value). Every departure option is replayed
    against the SAME mornings, so differences between options come from the truck, not from luck."""
    rng = random.Random(seed)
    # A lognormal is skewed like real baskets: mostly small, a few large. This mu makes its mean aov_rs.
    mu = math.log(ro["aov_rs"]) - ro["aov_sigma"] ** 2 / 2
    return [[[(rng.random(), rng.random(), rng.lognormvariate(mu, ro["aov_sigma"]))
              for _ in range(poisson(rng, lam))]
             for lam in orders_per_hour]
            for _ in range(ro["simulations"])]


def lost_order_costs(mornings: list, late_hours: float, shortfall: list[float], ro: dict) -> list[float]:
    """Rs lost in each simulated morning if the fresh shelf is short until `late_hours` into the rush.
    A customer who needs fresh items and finds them missing gives up with some probability; a lost
    order costs its margin plus a goodwill penalty (they may not come back)."""
    out = []
    for morning in mornings:
        lost = 0.0
        for h, orders in enumerate(morning):
            exposed = min(1.0, late_hours - h)  # how much of this hour passes before unloading ends
            if exposed <= 0:
                break
            give_up = ro["fresh_dependent_share"] * ro["abandon_if_fresh_missing"] * shortfall[h]
            for arrival, roll, value in orders:
                if arrival < exposed and roll < give_up:
                    lost += value * ro["margin_rate"] + ro["lost_order_penalty_rs"]
        out.append(lost)
    return out


def p10_p90(samples: list[float]) -> tuple[float, float]:
    if len(samples) < 2:
        v = samples[0] if samples else 0.0
        return v, v
    cuts = quantiles(samples, n=10)
    return cuts[0], cuts[-1]


def rejection(transit_min: float, arrive: datetime, procured: datetime, lines: dict, skus: dict,
              t: dict) -> dict:
    """What gets refused at the store's dock.
    - Cold-chain risk: every hour beyond the safe transit time rejects a share of the whole load.
    - Shelf-life rule: a line with less than the minimum share of its life left is refused outright.
    """
    over = max(0.0, transit_min / 60 - t["cold_chain_safe_hours"])
    share = min(t["reject_cap"], over * t["reject_share_per_hour_over"])
    hours_since = (arrive - procured).total_seconds() / 3600
    value, refused = 0.0, []
    for sku_id, line in lines.items():
        sku = skus[sku_id]
        line_value = line["qty"] * sku["cost"]
        if (sku["shelf_life_h"] - hours_since) / sku["shelf_life_h"] < t["min_shelf_share_at_inward"]:
            value += line_value
            refused.append(sku_id)
        else:
            value += line_value * share
    return {"share": round(share, 3), "refused_lines": refused, "value_rs": round(value, 2)}


def option_cost(name: str, depart: datetime, d: dict, lost_samples: list[float], rej: dict, t: dict) -> dict:
    """Decisions use the average over simulated mornings; the samples are kept (in "_samples",
    never stored) so the saving can be reported as a range."""
    lost = fmean(lost_samples) if lost_samples else 0.0
    lo, hi = p10_p90(lost_samples)
    safety = d["very_dense_min"] / 60 * t["very_dense_penalty_rs_per_hour"]
    overhead = t["early_overhead_rs"] if name == "early" else 0.0
    total = lost + rej["value_rs"] + safety + overhead
    return {
        "_samples": [x + rej["value_rs"] + safety + overhead for x in lost_samples],
        "lost_sales_p10": round(lo, 2),
        "lost_sales_p90": round(hi, 2),
        "option": name,
        "depart_at": to_iso(depart),
        "arrive_at": to_iso(d["arrive"]),
        "transit_min": d["minutes"],
        "worst_fog": d["worst_band"],
        "dense_fog_min": d["dense_min"],
        "lost_sales_rs": round(lost, 2),
        "rejection_rs": rej["value_rs"],
        "reject_share": rej["share"],
        "refused_lines": rej["refused_lines"],
        "safety_rs": round(safety, 2),
        "overhead_rs": overhead,
        "total_rs": round(total, 2),
    }


def best_per_option(costs: list[dict]) -> dict:
    """Several 'wait' departure times are tried; keep the cheapest of each option name."""
    best = {}
    for c in costs:
        if c["option"] not in best or c["total_rs"] < best[c["option"]]["total_rs"]:
            best[c["option"]] = c
    return best


def assign(options_by_truck: dict, slots: int, allowed_early: set | None = None) -> dict:
    """options_by_truck[truck] = {"early": cost, "regular": cost, "wait": cost}.
    Early slots go to the trucks that save the most by going early, up to `slots`, and only if it
    actually saves money. allowed_early limits who may go early (at the 03:00 re-check, only trucks
    whose night shift was already booked)."""
    gain = {}
    for truck, opts in options_by_truck.items():
        others = min(v["total_rs"] for k, v in opts.items() if k != "early")
        if "early" in opts and (allowed_early is None or truck in allowed_early):
            gain[truck] = others - opts["early"]["total_rs"]
    early = [tr for tr in sorted(gain, key=gain.get, reverse=True) if gain[tr] > 0][:slots]
    chosen = {}
    for truck, opts in options_by_truck.items():
        if truck in early:
            chosen[truck] = opts["early"]
        else:
            chosen[truck] = min((v for k, v in opts.items() if k != "early"), key=lambda c: c["total_rs"])
    return chosen


def saving_range(baseline: dict, chosen: dict) -> tuple[float, float]:
    """10th-90th percentile of the saving, compared morning by morning (same simulated customers)."""
    diffs = [b - c for b, c in zip(baseline.get("_samples", []), chosen.get("_samples", []))]
    return p10_p90(diffs) if diffs else (0.0, 0.0)


def without_samples(cost: dict) -> dict:
    return {k: v for k, v in cost.items() if k != "_samples"}


def fog_words(band: str) -> str:
    return "clear road" if band == "none" else f"{band.replace('_', ' ')} fog"


def reason(store_name: str, chosen: dict, options: dict, baseline_option: str = "regular") -> str:
    """One sentence an ops manager can read: what was decided and why, in rupees."""
    baseline = options[baseline_option]
    saved = baseline["total_rs"] - chosen["total_rs"]
    if chosen["option"] == "early":
        return (f"{store_name}: {fog_words(baseline['worst_fog'])} on the regular run "
                f"({baseline['transit_min']:.0f} min, arrives {local_hm(baseline['arrive_at'])}). Leaving at "
                f"{local_hm(chosen['depart_at'])} arrives {local_hm(chosen['arrive_at'])}; "
                f"saves Rs {saved:,.0f} after Rs {chosen['overhead_rs']:.0f} night-shift overhead.")
    if chosen["option"] == "wait":
        return (f"{store_name}: {fog_words(baseline['worst_fog'])} makes the regular run too slow; wait and "
                f"leave at {local_hm(chosen['depart_at'])}, arriving {local_hm(chosen['arrive_at'])}. "
                f"Saves Rs {saved:,.0f}.")
    early = options.get("early")
    if early and early["total_rs"] < chosen["total_rs"]:
        return (f"{store_name}: leaving early would save Rs {chosen['total_rs'] - early['total_rs']:,.0f}, "
                f"but the night-shift dock slots went to trucks that save more. Regular "
                f"{local_hm(chosen['depart_at'])} departure ({fog_words(chosen['worst_fog'])}, "
                f"arrives {local_hm(chosen['arrive_at'])}).")
    return (f"{store_name}: regular {local_hm(chosen['depart_at'])} departure is fine "
            f"({fog_words(chosen['worst_fog'])}, {chosen['transit_min']:.0f} min, "
            f"arrives {local_hm(chosen['arrive_at'])}).")


def local_hm(iso: str) -> str:
    return from_iso(iso).astimezone(IST).strftime("%H:%M")
