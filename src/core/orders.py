"""Simulated customer orders, shaped by the Act 2 demand forecast."""

import math
import random
import uuid
from datetime import datetime

from core.geo import corridor, point_near
from core.timeutil import to_iso


def poisson(rng: random.Random, lam: float) -> int:
    """Knuth's method; fine for the small rates we use (a few orders per 5 minutes)."""
    if lam <= 0:
        return 0
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def basket(rng: random.Random, weights: dict[str, float], items: int) -> dict[str, int]:
    """Draw items in proportion to forecast demand, so the basket mix follows the forecast too."""
    skus = list(weights)
    picks = rng.choices(skus, weights=[weights[s] for s in skus], k=items)
    out: dict[str, int] = {}
    for s in picks:
        out[s] = out.get(s, 0) + 1
    return out


def new_order(store: dict, now: datetime, rng: random.Random, weights: dict[str, float],
              skus: dict, gen: dict) -> dict:
    items = 1 + poisson(rng, gen["items_mean"] - 1)
    lines = [{"sku_id": s, "qty": q, "zone": skus[s]["zone"]} for s, q in basket(rng, weights, items).items()]
    lat, lon = point_near(rng, store["lat"], store["lon"], gen["drop_radius_km"])
    short = store["store_id"].replace("DS-", "")
    return {
        "order_id": f"O-{short}-{now:%m%d%H%M%S}-{uuid.uuid4().hex[:4]}",  # also the workflow execution name
        "store_id": store["store_id"],
        "created_at": to_iso(now),
        "lines": lines,
        "items": sum(l["qty"] for l in lines),
        "zones": sorted({l["zone"] for l in lines}),
        "drop_lat": round(lat, 6),
        "drop_lon": round(lon, 6),
        "corridor": corridor(store["lat"], store["lon"], lat, lon),
        "status": "queued",
        "priority": 0,
    }
