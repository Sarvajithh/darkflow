"""Two orders, one rider: when it's allowed, and in which drop order."""

from datetime import datetime, timedelta

from core.timeutil import from_iso


def candidate(order: dict, other: dict, r: dict) -> bool:
    """Cheap checks before spending a route-matrix call."""
    if other["order_id"] == order["order_id"] or other["store_id"] != order["store_id"]:
        return False
    if other["corridor"] != order["corridor"]:
        return False
    if order["items"] > r["batch_max_items"] or other["items"] > r["batch_max_items"]:
        return False
    gap = abs((from_iso(other["created_at"]) - from_iso(order["created_at"])).total_seconds()) / 60
    return gap <= r["batch_window_min"]


def evaluate(a: dict, b: dict, pickup_at: datetime, legs: dict, fog: float, r: dict) -> dict | None:
    """legs[(x, y)] = minutes from x to y, for x in {"store", a_id, b_id}. With two drops, trying
    both orders is exact, so no optimiser is needed.

    Returns the better sequence if BOTH customers still get their order by their promised time
    (the SLA guard), and frozen items aren't out too long. Otherwise None: deliver separately.
    """
    hop = r["hop_min"] * fog
    best = None
    for first, second in ((a, b), (b, a)):
        t1 = legs[("store", first["order_id"])]
        t2 = t1 + legs[(first["order_id"], second["order_id"])] + hop
        times = {first["order_id"]: pickup_at + timedelta(minutes=t1),
                 second["order_id"]: pickup_at + timedelta(minutes=t2)}
        if any(times[o["order_id"]] > from_iso(o["promised_at"]) for o in (a, b)):
            continue
        has_frozen = "frozen" in a.get("zones", []) or "frozen" in b.get("zones", [])
        if has_frozen and t2 > r["frozen_max_trip_min"]:
            continue
        if best is None or t2 < best["trip_min"]:
            best = {"sequence": [first["order_id"], second["order_id"]], "deliver_at": times, "trip_min": t2}
    return best
