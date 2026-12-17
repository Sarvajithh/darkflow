from datetime import datetime, timedelta, timezone

from core.atrisk import assess, markdown_pct, projected_unsold, threshold_hours
from core.inventory import new_batch
from helpers import CONFIG, SKUS

NOW = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
MILK, SPINACH, PANEER = SKUS["MILK-TONED-500"], SKUS["SPINACH-250"], SKUS["PANEER-200"]


def make(batch_id, qty, hours_left, sku=MILK):
    return new_batch("DS-SAKET", sku, qty, NOW, batch_id, NOW + timedelta(hours=hours_left))


def test_threshold_scales_with_shelf_life():
    assert threshold_hours(SPINACH, CONFIG) == 36 * 0.33   # short life -> ~12 h window
    assert threshold_hours(PANEER, CONFIG) == 24           # long life -> capped at 24 h


def test_fefo_walk_gives_old_batch_first_claim_on_demand():
    demand = [2.0] * 48                       # 2 units/hour
    batches = [make("OLD", 10, 4), make("NEW", 10, 40)]
    rows = {r["batch_id"]: r for r in projected_unsold(batches, demand, NOW, NOW)}
    assert rows["OLD"]["expected_sold"] == 8.0 and rows["OLD"]["unsold"] == 2.0  # only 4 h of demand
    assert rows["NEW"]["unsold"] == 0.0


def test_assess_flags_only_batches_inside_window():
    demand = [1.0] * 48
    batches = [make("OLD", 20, 6), make("NEW", 30, 40)]
    risk = assess(MILK, batches, demand, NOW, NOW, CONFIG)
    assert risk["units_at_risk"] == 20 and risk["projected_unsold"] == 14.0
    assert [b["batch_id"] for b in risk["batches"]] == ["OLD"]
    assert risk["value_at_risk_rs"] == 14.0 * MILK["cost"]


def test_no_risk_when_demand_clears_it():
    assert assess(MILK, [make("OLD", 5, 6)], [2.0] * 48, NOW, NOW, CONFIG) is None


def test_markdown_ladder():
    ladder = CONFIG["markdown_ladder"]
    assert markdown_pct(2, 10, ladder) == 15
    assert markdown_pct(4, 10, ladder) == 25
    assert markdown_pct(9, 10, ladder) == 40
