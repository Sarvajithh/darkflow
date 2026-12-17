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


def plan_hours(hours: list[dict], riders: list[dict], r: dict) -> list[dict]:
    """hours: [{"hour", "local_hour", "orders", "fog_band", "temp_c"}] for one store.

    Required riders = orders / trips one rider can do per hour. Fog makes each trip longer, so the
    same orders need more riders exactly when fewer riders log in.
    """
    out = []
    for h in hours:
        trip_min = r["trip_minutes_base"] * r["fog_rider_slowdown"].get(h.get("fog_band") or "unknown", 1.0)
        trips_per_rider = 60 / trip_min
        required = math.ceil(h["orders"] / trips_per_rider) if h["orders"] > 0 else 0
        scheduled = sum(1 for rd in riders if on_shift(rd, h["local_hour"]))
        expected = scheduled * login_factor(h["local_hour"], h.get("fog_band"), h.get("temp_c"), r)
        gap = round(required - expected, 1)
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
            "incentive": gap > 0,  # offer a bonus for this slot a day ahead, not surge pricing on the spot
        })
    return out
