"""Builds the starting inventory for each dark store. Pure function: same inputs and seed give the
same output, so a demo can be reset to exactly the same state."""

import json
import random
from datetime import datetime, timedelta

from core.geo import point_near
from core.timeutil import local_at, local_date, next_local_time, to_iso


def initial_inventory(stores: list[dict], skus: list[dict], profile: list[float],
                      now: datetime, seed: int = 42, lean: bool = False) -> tuple[list[dict], list[dict]]:
    """Returns (batches, stock).

    Each store gets two batches per SKU: an older one partway through its shelf life, and a
    fresher one. That mix is what FEFO and at-risk detection need to have something to do.
    lean=True stocks the way a dark store looks just before its next morning truck: thin shelves
    holding what the last two daily trucks brought (bought at 03:00 on each of the previous two
    mornings). Expiry follows from those purchase times, not from when this script runs, so
    yesterday's milk is past half its life by the morning rush whatever time you seed.
    """
    rng = random.Random(seed)
    now = now.replace(minute=0, second=0, microsecond=0)
    day_factor = sum(profile)  # one day's demand = base units/hour x this
    batches, stock = [], []
    next_truck_day = local_date(next_local_time(now, "06:00"))
    last_bought = local_at(next_truck_day, "03:00") - timedelta(days=1)

    for store in (s for s in stores if s["kind"] == "store"):
        for sku in skus:
            key = f"{store['store_id']}#{sku['sku_id']}"
            daily = sku["base_units_per_hour"] * day_factor
            shelf = sku["shelf_life_h"]
            if lean:
                # (tag, quantity as a share of a day's demand, expiry)
                plan = [
                    ("OLD", rng.uniform(0.1, 0.2), last_bought - timedelta(days=1) + timedelta(hours=shelf)),
                    ("NEW", rng.uniform(0.15, 0.3), last_bought + timedelta(hours=shelf)),
                ]
            else:
                plan = [
                    ("OLD", rng.uniform(0.3, 0.6), now + timedelta(hours=round(shelf * rng.uniform(0.2, 0.5)))),
                    ("NEW", rng.uniform(0.6, 1.0), now + timedelta(hours=round(shelf * rng.uniform(0.8, 1.0)))),
                ]
            total = 0
            for tag, qty_share, expiry in plan:
                if expiry <= now:
                    continue  # short-life stock from two days ago is already gone
                qty = max(1, round(daily * qty_share))
                batch_id = f"INIT-{tag}"
                batches.append({
                    "pk": key,
                    "sk": f"{to_iso(expiry)}#{batch_id}",
                    "store_id": store["store_id"],
                    "sku_id": sku["sku_id"],
                    "batch_id": batch_id,
                    "qty": qty,
                    "expiry": to_iso(expiry),
                    "received_at": to_iso(now),
                    "bin": f"{sku['zone'][0].upper()}-{rng.randint(1, 40):02d}",
                    "status": "active",
                })
                total += qty
            stock.append({"pk": key, "store_id": store["store_id"], "sku_id": sku["sku_id"],
                          "available": total, "reserved": 0})
    return batches, stock


def clear_day_orders(skus: list[dict], cfg: dict) -> list[float]:
    """A typical clear day's orders per local hour, from base demand and the hourly profile."""
    items = cfg["order_generator"]["items_mean"]
    return [sum(s["base_units_per_hour"] for s in skus) * p / items for p in cfg["hourly_profile"]]


def initial_riders(stores: list[dict], shifts: list[tuple[int, int]], seed: int = 42) -> list[dict]:
    """Riders parked within ~2.5 km of their store, one per shift (local hours). Build the shifts
    with rider_supply.clear_day_shifts: staffed for a clear day, so fog is what opens a gap."""
    rng = random.Random(seed + 1)
    riders = []
    for store in (s for s in stores if s["kind"] == "store"):
        short = store["store_id"].replace("DS-", "")
        for n, (start, end) in enumerate(shifts):
            lat, lon = point_near(rng, store["lat"], store["lon"], 2.5)
            riders.append({
                "rider_id": f"R-{short}-{n + 1:02d}",
                "store_id": store["store_id"],
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "status": "available",
                "shift_start": start,
                "shift_end": end,
            })
    return riders


def config_items(config: dict) -> list[dict]:
    """One Config-table item per top-level key, with the value stored as a JSON string.
    A string avoids DynamoDB's float-to-Decimal conversion for nested config; we only ever
    read whole values anyway."""
    return [{"key": k, "value_json": json.dumps(v)} for k, v in config.items() if not k.startswith("_")]
