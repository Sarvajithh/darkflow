import json
from datetime import datetime, timezone
from pathlib import Path

from core.seeding import config_items, initial_inventory

DATA = Path(__file__).resolve().parent.parent / "data"
STORES = json.loads((DATA / "stores.json").read_text())
SKUS = json.loads((DATA / "skus.json").read_text())
CONFIG = json.loads((DATA / "config.json").read_text())
NOW = datetime(2026, 12, 18, 9, 30, tzinfo=timezone.utc)


def build(seed=42):
    return initial_inventory(STORES, SKUS, CONFIG["hourly_profile"], now=NOW, seed=seed)


def test_same_seed_same_inventory():
    assert build(7) == build(7)
    assert build(7) != build(8)


def test_two_batches_per_store_sku_and_stock_matches():
    batches, stock = build()
    n_stores = sum(1 for s in STORES if s["kind"] == "store")
    assert len(stock) == n_stores * len(SKUS)
    assert len(batches) == 2 * len(stock)
    by_key = {}
    for b in batches:
        by_key[b["pk"]] = by_key.get(b["pk"], 0) + b["qty"]
    assert all(by_key[s["pk"]] == s["available"] for s in stock)


def test_hub_gets_no_inventory():
    batches, _ = build()
    assert not any(b["store_id"].startswith("HUB") for b in batches)


def test_sort_key_orders_oldest_expiry_first():
    batches, _ = build()
    for pk in {b["pk"] for b in batches}:
        rows = sorted((b for b in batches if b["pk"] == pk), key=lambda b: b["sk"])
        assert rows[0]["batch_id"] == "INIT-OLD"  # string order of sk == expiry order


def test_config_items_skip_notes():
    keys = {i["key"] for i in config_items(CONFIG)}
    assert "_note" not in keys and "festivals" in keys


def test_lean_shelves_follow_the_truck_cycle_not_the_seed_time():
    """Whenever you seed, yesterday's milk is under half its life by the next 07:00 rush."""
    from core.timeutil import from_iso, local_at
    for now in (datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc),   # 21:30 IST
                datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc)):  # 04:30 IST
        batches, _ = initial_inventory(STORES, SKUS, CONFIG["hourly_profile"], now=now, lean=True)
        rush = local_at("2026-12-18", "07:00")
        milk = [b for b in batches if b["pk"] == "DS-SAKET#MILK-TONED-500"]
        assert milk and all((from_iso(b["expiry"]) - rush).total_seconds() / 3600 < 0.5 * 48 for b in milk)
        assert not any(from_iso(b["expiry"]) <= now for b in batches)  # nothing already expired
