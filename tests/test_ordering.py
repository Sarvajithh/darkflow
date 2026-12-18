import math
from datetime import datetime, timedelta, timezone

from core.ordering import critical_ratio, order_quantity, projected_sellable
from core.timeutil import to_iso
from helpers import SKUS

MILK, HALWA = SKUS["MILK-TONED-500"], SKUS["HALWA-250"]
ARRIVAL = datetime(2026, 12, 19, 0, 30, tzinfo=timezone.utc)  # 06:00 IST


def batch(qty, hours_after_arrival):
    return {"qty": qty, "expiry": to_iso(ARRIVAL + timedelta(hours=hours_after_arrival))}


def test_critical_ratio_with_and_without_penalty():
    assert round(critical_ratio(MILK, 0), 3) == round(4 / 30, 3)   # margin-only: absurdly lean
    assert round(critical_ratio(MILK, 20), 2) == 0.48
    assert round(critical_ratio(HALWA, 20), 2) == 0.4


def test_sellable_ignores_stock_that_dies_soon_after_arrival():
    batches = [batch(30, 5), batch(50, 40)]  # 30 expire 5 h after arrival: not good for tomorrow
    assert projected_sellable(batches, ARRIVAL, demand_before_arrival=0, buffer_hours=12) == 50


def test_demand_before_arrival_eats_old_stock_first():
    batches = [batch(30, 5), batch(50, 40)]
    assert projected_sellable(batches, ARRIVAL, 20, 12) == 50   # all 20 come from the old batch
    assert projected_sellable(batches, ARRIVAL, 45, 12) == 35   # old batch gone, 15 from the good one


def test_order_tops_up_to_target():
    line = order_quantity(MILK, coverage_mean=300, sellable=100, stockout_penalty=20)
    assert line["qty"] == math.ceil(line["target"] - 100)  # round the gap up
    assert 290 < line["target"] < 300  # ratio 0.48 -> just under the mean
    assert order_quantity(MILK, 300, 1000, 20)["qty"] == 0  # overstocked: order nothing


def test_long_life_stock_risks_less_when_left_over():
    # Milk (48 h) left over mostly sells next cycle, so the planner stocks deeper than the strict rule.
    assert critical_ratio(MILK, 20, at_risk_hours=36) > critical_ratio(MILK, 20)
    assert round(critical_ratio(MILK, 20, at_risk_hours=36), 2) == round(24 / (24 + 26 * 36 / 48), 2)
    # Stock that can't outlive the cycle keeps the strict rule.
    assert critical_ratio(MILK, 20, at_risk_hours=48) == critical_ratio(MILK, 20)
