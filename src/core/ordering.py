"""How many units each store should receive on the next truck."""

import math
from datetime import datetime, timedelta
from statistics import NormalDist

from core.forecast import period_quantile
from core.timeutil import from_iso


def critical_ratio(sku: dict, stockout_penalty: float, at_risk_hours: float | None = None) -> float:
    """Newsvendor rule: stock up to the demand quantile Cu / (Cu + Co).
    Cu (cost of one unit short) = lost margin + penalty for the unhappy customer.
    Co (cost of one unit too many) = what a leftover unit risks. Short-life stock that misses this
    cycle is thrown away (full cost); longer-life stock mostly sells in the next cycle, so only the
    share of its life this cycle uses up is at risk. at_risk_hours = coverage + sellable buffer;
    None treats every leftover as waste (the strict single-period rule)."""
    cu = sku["price"] - sku["cost"] + stockout_penalty
    risk = 1.0 if at_risk_hours is None else min(1.0, at_risk_hours / sku["shelf_life_h"])
    co = sku["cost"] * risk
    return cu / (cu + co)


def projected_sellable(batches: list[dict], arrival: datetime, demand_before_arrival: float,
                       buffer_hours: float) -> float:
    """Units still on hand AND good for the coming period when the truck arrives.

    "Good" = expires more than buffer_hours after arrival. Demand before arrival eats the oldest
    units first (FEFO), so it only reduces good units once older ones run out.
    """
    cutoff = arrival + timedelta(hours=buffer_hours)
    good = sum(b["qty"] for b in batches if from_iso(b["expiry"]) > cutoff)
    older = sum(b["qty"] for b in batches if from_iso(b["expiry"]) <= cutoff)
    eaten_from_good = max(0.0, demand_before_arrival - older)
    return max(0.0, good - eaten_from_good)


def order_quantity(sku: dict, coverage_mean: float, sellable: float, stockout_penalty: float,
                   at_risk_hours: float | None = None) -> dict:
    cr = critical_ratio(sku, stockout_penalty, at_risk_hours)
    z = NormalDist().inv_cdf(cr)
    target = period_quantile(coverage_mean, z)
    qty = max(0, math.ceil(target - sellable))
    return {
        "qty": qty,
        "target": round(target, 1),
        "coverage_mean": round(coverage_mean, 1),
        "sellable": round(sellable, 1),
        "critical_ratio": round(cr, 3),
    }
