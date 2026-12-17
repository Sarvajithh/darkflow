from datetime import datetime, timedelta, timezone

from core.inventory import check_scan, expired_batches, new_batch, plan_picks
from helpers import SKUS

NOW = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
MILK = SKUS["MILK-TONED-500"]


def make(batch_id, qty, hours_left):
    return new_batch("DS-SAKET", MILK, qty, NOW, batch_id, NOW + timedelta(hours=hours_left))


def test_new_batch_keys_and_bin():
    b = make("B1", 10, 30)
    assert b["pk"] == "DS-SAKET#MILK-TONED-500"
    assert b["sk"].endswith("#B1") and b["sk"].startswith(b["expiry"])
    assert b["bin"].startswith("C-")  # chilled zone
    assert make("B1", 5, 30)["bin"] == b["bin"]  # same batch id -> same bin


def test_picks_oldest_first_and_spans_batches():
    batches = [make("NEW", 20, 40), make("OLD", 5, 8)]
    picks, short = plan_picks(batches, 12, NOW)
    assert [(p["batch_id"], p["take"]) for p in picks] == [("OLD", 5), ("NEW", 7)]
    assert short == 0


def test_expired_stock_is_never_picked():
    batches = [make("DEAD", 10, -1), make("OK", 3, 10)]
    picks, short = plan_picks(batches, 5, NOW)
    assert [p["batch_id"] for p in picks] == ["OK"] and short == 2
    assert [b["batch_id"] for b in expired_batches(batches, NOW)] == ["DEAD"]


def test_scan_check_warns_about_older_batch():
    batches = [make("NEW", 20, 40), make("OLD", 5, 9)]
    warn = check_scan(batches, "NEW", NOW)
    assert warn["reason"] == "older_batch_first" and warn["pick_instead"]["batch_id"] == "OLD"
    assert "9 h" in warn["message"]
    assert check_scan(batches, "OLD", NOW) == {"ok": True}


def test_scan_check_blocks_expired_and_unknown():
    batches = [make("DEAD", 4, -2), make("OK", 3, 10)]
    assert check_scan(batches, "DEAD", NOW)["reason"] == "expired"
    assert check_scan(batches, "NOPE", NOW)["reason"] == "unknown_batch"
