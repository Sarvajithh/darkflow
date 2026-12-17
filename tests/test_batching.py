from datetime import datetime, timedelta, timezone

from core.batching import candidate, evaluate
from core.timeutil import to_iso
from helpers import CONFIG

R = CONFIG["riders"]
NOW = datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc)


def order(oid, minutes_after=0, corridor="N", items=3, promise_in=20, zones=("chilled",)):
    return {"order_id": oid, "store_id": "DS-SAKET", "corridor": corridor, "items": items,
            "created_at": to_iso(NOW + timedelta(minutes=minutes_after)),
            "promised_at": to_iso(NOW + timedelta(minutes=promise_in)), "zones": list(zones)}


def legs(a, b, sa, sb, ab, ba):
    return {("store", a): sa, ("store", b): sb, (a, b): ab, (b, a): ba}


def test_candidate_rules():
    a = order("A")
    assert candidate(a, order("B", 2), R)
    assert not candidate(a, order("B", 2, corridor="S"), R)   # other side of the store
    assert not candidate(a, order("B", 9), R)                 # outside the 4-minute window
    assert not candidate(a, order("B", 1, items=12), R)       # too big to carry together
    assert not candidate(a, a, R)


def test_picks_the_shorter_drop_order():
    a, b = order("A"), order("B", 1)
    best = evaluate(a, b, NOW, legs("A", "B", sa=6, sb=4, ab=3, ba=3), fog=1.0, r=R)
    assert best["sequence"] == ["B", "A"]                     # 4 + 3 + 1.5 hop < 6 + 3 + 1.5
    assert best["deliver_at"]["B"] == NOW + timedelta(minutes=4)


def test_sla_guard_rejects_batch_that_breaks_a_promise():
    a, b = order("A", promise_in=8), order("B", 1, promise_in=8)
    assert evaluate(a, b, NOW, legs("A", "B", 5, 5, 4, 4), fog=1.0, r=R) is None


def test_frozen_items_cap_trip_length():
    a, b = order("A", zones=("frozen",), promise_in=40), order("B", 1, promise_in=40)
    assert evaluate(a, b, NOW, legs("A", "B", 6, 6, 6, 6), fog=1.0, r=R) is None   # 13.5 min > 12
    assert evaluate(a, b, NOW, legs("A", "B", 4, 4, 3, 3), fog=1.0, r=R) is not None
