"""Finds stock that will expire unsold, and picks a markdown for it."""

from datetime import datetime

from core.inventory import sellable_batches
from core.timeutil import from_iso


def threshold_hours(sku: dict, cfg: dict) -> float:
    """Short-life items get a shorter window: 24 h is most of spinach's life but little of paneer's."""
    r = cfg["at_risk"]
    return min(r["max_hours"], sku["shelf_life_h"] * r["shelf_share"])


def _demand_until(hourly_p50: list[float], hours: float) -> float:
    """Forecast demand from the start of the forecast up to `hours` later, counting part-hours."""
    full = int(hours)
    total = sum(hourly_p50[:full])
    if full < len(hourly_p50):
        total += hourly_p50[full] * (hours - full)
    return total


def projected_unsold(batches: list[dict], hourly_p50: list[float], start: datetime,
                     now: datetime) -> list[dict]:
    """Walks batches oldest-first, the way FEFO picking sells them. Each batch can only sell what
    demand there is before it expires, minus what older batches already took."""
    out, consumed = [], 0.0
    for b in sellable_batches(batches, now):
        hours = (from_iso(b["expiry"]) - start).total_seconds() / 3600
        capacity = max(0.0, _demand_until(hourly_p50, hours) - consumed)
        sold = min(b["qty"], capacity)
        consumed += sold
        out.append({
            "batch_id": b["batch_id"],
            "bin": b["bin"],
            "qty": b["qty"],
            "expiry": b["expiry"],
            "hours_left": round((from_iso(b["expiry"]) - now).total_seconds() / 3600, 1),
            "expected_sold": round(sold, 1),
            "unsold": round(b["qty"] - sold, 1),
        })
    return out


def assess(sku: dict, batches: list[dict], hourly_p50: list[float], start: datetime,
           now: datetime, cfg: dict) -> dict | None:
    """Returns an at-risk summary for batches inside the risk window, or None if they will sell."""
    window = threshold_hours(sku, cfg)
    risky = [b for b in projected_unsold(batches, hourly_p50, start, now) if b["hours_left"] <= window]
    unsold = sum(b["unsold"] for b in risky)
    if unsold < 1:  # less than one unit: noise, not risk
        return None
    units = sum(b["qty"] for b in risky)
    return {
        "sku_id": sku["sku_id"],
        "units_at_risk": units,
        "projected_unsold": round(unsold, 1),
        "value_at_risk_rs": round(unsold * sku["cost"], 2),
        "until": min(b["expiry"] for b in risky),
        "batches": risky,
    }


def markdown_pct(projected_unsold: float, units_at_risk: float, ladder: list[dict]) -> int:
    """Deeper discount when a bigger share of the at-risk units is expected to go unsold."""
    share = projected_unsold / units_at_risk if units_at_risk else 0.0
    for step in ladder:
        if share <= step["max_unsold_share"]:
            return step["pct"]
    return ladder[-1]["pct"]
