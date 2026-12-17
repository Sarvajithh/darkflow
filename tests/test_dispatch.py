from core.dispatch import choose_rider, fog_factor, promise_minutes, ranked_candidates, should_prioritise
from core.packing import items_ahead, pack_minutes
from helpers import CONFIG

R = CONFIG["riders"]


def test_pack_time_grows_with_queue_items_and_zones():
    base = pack_minutes(items=3, zones=1, items_ahead=0, r=R)
    assert round(base, 2) == round((45 + 3 * 20) / 60, 2)
    assert abs(pack_minutes(3, 2, 0, R) - base - 40 / 60) < 1e-9            # one extra zone walk
    assert abs(pack_minutes(3, 1, 30, R) - base - 30 * 20 / 3 / 60) < 1e-9  # 30 queued items, 3 pickers


def test_items_ahead_respects_priority_then_time():
    me = {"order_id": "B", "created_at": "2026-12-18T05:00:00Z", "items": 2, "priority": 0}
    queue = [
        {"order_id": "A", "created_at": "2026-12-18T04:59:00Z", "items": 4, "priority": 0},  # earlier
        {"order_id": "C", "created_at": "2026-12-18T05:01:00Z", "items": 5, "priority": 1},  # later but urgent
        {"order_id": "D", "created_at": "2026-12-18T05:02:00Z", "items": 7, "priority": 0},  # behind me
        me,
    ]
    assert items_ahead(me, queue) == 9


def test_just_in_time_picks_the_longest_trip_that_still_makes_it():
    etas = {"near": 2.0, "mid": 5.0, "far": 9.0}
    c = choose_rider(etas, pack_min=6.0, r=R)
    assert c["rider_id"] == "mid" and c["call_delay_min"] == 1.0 and c["reason"] == "just_in_time"


def test_nobody_in_time_means_fastest_now():
    c = choose_rider({"a": 9.0, "b": 12.0, "c": 15.0}, pack_min=4.0, r=R)
    assert c["rider_id"] == "a" and c["call_delay_min"] == 0.0


def test_tight_supply_calls_fastest_immediately():
    c = choose_rider({"a": 2.0, "b": 5.0}, pack_min=6.0, r=R)
    assert c["reason"] == "tight_supply" and c["rider_id"] == "a" and c["call_delay_min"] == 0.0
    assert choose_rider({}, 5.0, R) is None


def test_ranked_candidates_tries_choice_first_then_fastest():
    assert ranked_candidates({"a": 3.0, "b": 1.0, "c": 2.0}, "a") == ["a", "b", "c"]


def test_fog_stretches_promise_and_flags_priority():
    assert fog_factor("dense", R) == 1.5 and fog_factor(None, R) == 1.0
    assert promise_minutes(pack_min=4, eta_min=6, leg_min=8, buffer_min=2) == 16
    assert should_prioritise(eta_min=3, pack_min=5) and not should_prioritise(6, 5)
