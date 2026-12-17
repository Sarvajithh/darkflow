"""Which rider, and when to call them, so they reach the store as the order is packed."""


def fog_factor(fog_band: str | None, r: dict) -> float:
    return r["fog_rider_slowdown"].get(fog_band or "unknown", 1.0)


def choose_rider(etas: dict[str, float], pack_min: float, r: dict) -> dict | None:
    """etas: rider_id -> minutes to reach the store.

    Normal supply: pick the rider who can arrive by pack-ready with the LONGEST trip, and delay
    the call so they arrive just in time. Nearby riders stay free for orders that need someone fast.
    Tight supply: call the fastest rider now; waiting risks having nobody at all.
    """
    if not etas:
        return None
    if len(etas) <= r["tight_supply_available"]:
        rid = min(etas, key=etas.get)
        return {"rider_id": rid, "eta_min": etas[rid], "call_delay_min": 0.0, "reason": "tight_supply"}
    in_time = {rid: eta for rid, eta in etas.items() if eta <= pack_min}
    if in_time:
        rid = max(in_time, key=in_time.get)
        return {"rider_id": rid, "eta_min": etas[rid], "call_delay_min": round(pack_min - etas[rid], 2),
                "reason": "just_in_time"}
    rid = min(etas, key=etas.get)  # nobody can make it by pack-ready: fastest, called now
    return {"rider_id": rid, "eta_min": etas[rid], "call_delay_min": 0.0, "reason": "fastest_available"}


def ranked_candidates(etas: dict[str, float], first: str | None) -> list[str]:
    """Order to try reserving riders in: the chosen one, then fastest first. Reservation can lose a
    race to another order, so the caller walks this list."""
    rest = sorted((rid for rid in etas if rid != first), key=etas.get)
    return ([first] if first else []) + rest


def promise_minutes(pack_min: float, eta_min: float, leg_min: float, buffer_min: float) -> float:
    """Customer-facing ETA. Uses fog-adjusted travel times, so foggy nights get honest, longer
    promises instead of riders being pushed to drive faster."""
    return max(pack_min, eta_min) + leg_min + buffer_min


def should_prioritise(eta_min: float, pack_min: float) -> bool:
    """Rider will arrive before packing finishes: move this order up the picking queue."""
    return eta_min < pack_min
