"""Tomorrow's rider gap per store and hour: who will actually show up vs who we'll need."""

import math


def login_factor(local_hour: int, fog_band: str | None, temp_c: float | None, r: dict) -> float:
    login = r["login"]
    f = login["base"] * login["fog"].get(fog_band or "none", 1.0)
    if temp_c is not None and temp_c <= login["cold_wave_c"]:
        f *= login["cold_wave_factor"]
    if local_hour in login["early_hours"]:
        f *= login["early_factor"]
    return f


def on_shift(rider: dict, local_hour: int) -> bool:
    return rider["shift_start"] <= local_hour < rider["shift_end"]


def late_order_rs(r: dict, ro: dict) -> float:
    """Expected cost of one order that runs late: some customers cancel (lost margin + penalty),
    the rest get an apology coupon."""
    lost = ro["aov_rs"] * ro["margin_rate"] + ro["lost_order_penalty_rs"]
    return r["late_cancel_share"] * lost + (1 - r["late_cancel_share"]) * r["late_coupon_rs"]


def book_riders(gap: float, orders_per_rider: float, late_rs: float, r: dict) -> int:
    """Extra riders to book a day ahead for one hour: only whole riders the gap really needs, and
    only if the late orders one rider prevents are worth more than the fog incentive."""
    if orders_per_rider * late_rs < r["incentive_rs_per_hour"]:
        return 0
    return max(0, math.floor(gap))


def clear_day_shifts(orders_by_hour: list[float], r: dict) -> list[tuple[int, int]]:
    """Staff a store for a normal clear day: each hour gets enough riders, after the usual
    no-shows, for its typical orders. Fixed-length shifts start when the need rises, so the
    roster looks like a real one (staggered shifts), not one rider per hour."""
    trips = 60 / r["trip_minutes_base"]
    need = [math.ceil(o / trips / login_factor(h, "none", None, r)) for h, o in enumerate(orders_by_hour)]
    covered, shifts = [0] * 24, []
    for h in range(24):
        while covered[h] < need[h]:
            end = min(24, h + r["shift_hours"])
            shifts.append((h, end))
            for k in range(h, end):
                covered[k] += 1
    return shifts


def plan_hours(hours: list[dict], riders: list[dict], r: dict, late_rs: float) -> list[dict]:
    """hours: [{"hour", "local_hour", "orders", "fog_band", "temp_c"}] for one store.

    Required riders = orders / trips one rider can do per hour. Fog makes each trip longer, so the
    same orders need more riders exactly when fewer riders log in. `book` is how many extra riders
    are worth an incentive for that hour (see book_riders).
    """
    out = []
    for h in hours:
        trip_min = r["trip_minutes_base"] * r["fog_rider_slowdown"].get(h.get("fog_band") or "unknown", 1.0)
        trips_per_rider = 60 / trip_min
        required = math.ceil(h["orders"] / trips_per_rider) if h["orders"] > 0 else 0
        scheduled = sum(1 for rd in riders if on_shift(rd, h["local_hour"]))
        expected = scheduled * login_factor(h["local_hour"], h.get("fog_band"), h.get("temp_c"), r)
        gap = round(required - expected, 1)
        # `required` is rounded up for display; pay incentives on the unrounded need, or every
        # hour shows a phantom part-rider gap.
        book = book_riders(h["orders"] / trips_per_rider - expected, trips_per_rider, late_rs, r)
        out.append({
            "hour": h["hour"],
            "local_hour": h["local_hour"],
            "orders": round(h["orders"], 1),
            "trip_min": round(trip_min, 1),
            "required": required,
            "scheduled": scheduled,
            "expected": round(expected, 1),
            "gap": gap,
            "fog_band": h.get("fog_band") or "unknown",
            "book": book,
            "incentive": book > 0,  # a bonus for this slot offered a day ahead, not surge pricing on the spot
        })
    return out
