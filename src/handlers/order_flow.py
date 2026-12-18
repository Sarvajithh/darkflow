"""The steps of one order's Step Functions workflow:

  plan -> (wait until call_at) -> call -> (wait until pickup_at) -> pickup -> (wait) -> deliver

Every step is safe to run twice (Step Functions retries on Lambda errors): each one checks the
order's status first and returns the earlier result if it already ran.
"""

import json
from datetime import datetime, timedelta, timezone

from botocore.exceptions import ClientError

from core.batching import candidate, evaluate
from core.dispatch import choose_rider, fog_factor, promise_minutes, ranked_candidates, should_prioritise
from core.geo import haversine_km
from core.ledger import ledger_event
from core.packing import items_ahead, pack_minutes
from core.rider_supply import on_shift
from core.timeutil import IST, from_iso, to_iso
from handlers.common import (current_weather, get_item, load_config, load_stores, scan_all, set_fields,
                             store_orders_since, write_ledger)
from handlers.inventory_ops import pick
from handlers.location import minutes_matrix

UNPACKED = ("queued", "planned", "rider_called")


class NoRiderAvailable(Exception):
    """Raised by `call`. The state machine retries on this error name every minute."""


def handler(event, context):
    steps = {"plan": plan, "call": call, "pickup": pickup, "deliver": deliver}
    now = datetime.now(timezone.utc)
    result = steps[event["step"]](event["order_id"], now)
    print(json.dumps({"step": event["step"], **result}, default=str))
    return result


# ---------------------------------------------------------------- step 1: plan
def plan(order_id: str, now: datetime) -> dict:
    """Estimate pack-ready, pick and soft-reserve a rider, decide when to call them, set the promise."""
    order = get_item("orders", {"order_id": order_id})
    if order["status"] != "queued":
        return {"order_id": order_id, "call_at": order["call_at"]}
    r = load_config()["riders"]
    store = store_of(order)
    weather = current_weather(store["store_id"], now)
    fog = fog_factor(weather.get("fog_band"), r)

    queue = [o for o in store_orders_since(store["store_id"], now - timedelta(hours=2))
             if o["status"] in UNPACKED and (not o.get("pack_ready_at") or from_iso(o["pack_ready_at"]) > now)]
    pack = pack_minutes(order["items"], len(order["zones"]), items_ahead(order, queue), r)

    store_pt, drop_pt = (store["lat"], store["lon"]), (order["drop_lat"], order["drop_lon"])
    riders = available_riders(store["store_id"], now)
    # Only the nearest few go into the travel-time matrix: it's priced per cell, and a rider
    # 3 km away by straight line won't beat one 300 m away by road.
    riders = sorted(riders, key=lambda x: haversine_km(x["lat"], x["lon"], *store_pt))[:r["dispatch_candidates"]]
    m, source = minutes_matrix([(x["lat"], x["lon"]) for x in riders] + [store_pt],
                               [store_pt, drop_pt], fog, r["fallback_speed_kmh"])
    etas = {x["rider_id"]: m[i][0] for i, x in enumerate(riders)}
    leg = m[-1][1]

    choice = choose_rider(etas, pack, r)
    rider_id, eta, delay = "", r["no_rider_eta_min"], 0.0
    if choice:
        for rid in ranked_candidates(etas, choice["rider_id"]):
            if reserve(rid, order_id):
                rider_id, eta = rid, etas[rid]
                delay = choice["call_delay_min"] if rid == choice["rider_id"] else 0.0
                break

    call_at = now + timedelta(minutes=delay)
    set_fields("orders", {"order_id": order_id}, {
        "status": "planned",
        "pack_min": round(pack, 2),
        "pack_ready_at": to_iso(now + timedelta(minutes=pack)),
        "rider_id": rider_id,
        "eta_store_min": round(eta, 2),
        "leg_min": round(leg, 2),
        "call_at": to_iso(call_at),
        "promised_at": to_iso(now + timedelta(minutes=promise_minutes(pack, eta, leg, r["promise_buffer_min"]))),
        "fog_band": weather.get("fog_band", "unknown"),
        "travel_source": source,
        "dispatch_reason": choice["reason"] if choice and rider_id else "no_rider_yet",
        "priority": 1 if should_prioritise(eta, pack) else order.get("priority", 0),
    })
    return {"order_id": order_id, "call_at": to_iso(call_at)}


# ---------------------------------------------------------------- step 2: call the rider
def call(order_id: str, now: datetime) -> dict:
    """Send the rider, and try to give them a second order on the same corridor."""
    order = get_item("orders", {"order_id": order_id})
    if order.get("batched_with") or order["status"] != "planned":
        return timeline(order)
    r = load_config()["riders"]
    store = store_of(order)
    store_pt, drop_pt = (store["lat"], store["lon"]), (order["drop_lat"], order["drop_lon"])

    rider_id, acquired_now = order.get("rider_id"), False
    if not rider_id:  # nobody was free at plan time: grab the nearest free rider now
        for x in sorted(available_riders(store["store_id"], now),
                        key=lambda x: haversine_km(x["lat"], x["lon"], *store_pt)):
            if reserve(x["rider_id"], order_id):
                rider_id, acquired_now = x["rider_id"], True
                break
        else:
            raise NoRiderAvailable(f"no free rider at {store['store_id']}")

    # Claim this order's call. Fails only if another order batched us in the meantime.
    try:
        set_fields("orders", {"order_id": order_id}, {"call_done": True, "rider_id": rider_id},
                   condition="attribute_not_exists(batched_with) AND attribute_not_exists(call_done)")
    except ClientError as exc:
        if not conditional_failed(exc):
            raise
        if acquired_now:
            release(rider_id, order_id)
        return timeline(get_item("orders", {"order_id": order_id}))

    rider = get_item("riders", {"rider_id": rider_id})
    fog = fog_factor(order.get("fog_band"), r)
    since = from_iso(order["created_at"]) - timedelta(minutes=r["batch_window_min"])
    partners = [o for o in store_orders_since(store["store_id"], since)
                if o["status"] == "planned" and not o.get("call_done") and not o.get("batched_with")
                and candidate(order, o, r)][:3]

    # One matrix call: rider->store, store->drops, and drop<->drop for every candidate.
    others = [(o["drop_lat"], o["drop_lon"]) for o in partners]
    m, _ = minutes_matrix([(rider["lat"], rider["lon"]), store_pt, drop_pt] + others,
                          [store_pt, drop_pt] + others, fog, r["fallback_speed_kmh"])
    arrival = now + timedelta(minutes=m[0][0])
    pack_ready = from_iso(order["pack_ready_at"])

    chosen = None
    for k, c in enumerate(partners):
        legs = {("store", order_id): m[1][1], ("store", c["order_id"]): m[1][2 + k],
                (order_id, c["order_id"]): m[2][2 + k], (c["order_id"], order_id): m[3 + k][1]}
        pickup_at = max(arrival, pack_ready, from_iso(c["pack_ready_at"]))
        result = evaluate(order, c, pickup_at, legs, fog, r)
        if result and claim_partner(c, order_id, rider_id, pickup_at, result):
            chosen = (c, result, pickup_at)
            break

    if chosen:
        c, result, pickup_at = chosen
        if c.get("rider_id") and c["rider_id"] != rider_id:
            release(c["rider_id"], c["order_id"])  # their reserved rider is free again
        deliver_at, last, partner_id = result["deliver_at"][order_id], result["sequence"][-1], c["order_id"]
    else:
        pickup_at = max(arrival, pack_ready)
        deliver_at, last, partner_id = pickup_at + timedelta(minutes=m[1][1]), order_id, ""

    set_fields("orders", {"order_id": order_id}, {
        "status": "rider_called",
        "rider_arrival_at": to_iso(arrival),
        "pickup_at": to_iso(pickup_at),
        "delivered_at_planned": to_iso(deliver_at),
        "releases_rider": last == order_id,
        "batched_partner": partner_id,
    })
    set_fields("riders", {"rider_id": rider_id}, {
        "status": "en_route", "orders": [order_id] + ([partner_id] if partner_id else []),
        "arrival_at": to_iso(arrival)})
    return {"order_id": order_id, "pickup_at": to_iso(pickup_at), "delivered_at": to_iso(deliver_at)}


def claim_partner(c: dict, order_id: str, rider_id: str, pickup_at: datetime, result: dict) -> bool:
    """Attach order c to our rider, only if c hasn't called its own rider or been batched elsewhere.
    The condition makes two orders racing to batch each other safe: exactly one wins."""
    try:
        set_fields("orders", {"order_id": c["order_id"]}, {
            "batched_with": order_id,
            "rider_id": rider_id,
            "status": "rider_called",
            "pickup_at": to_iso(pickup_at),
            "delivered_at_planned": to_iso(result["deliver_at"][c["order_id"]]),
            "releases_rider": result["sequence"][-1] == c["order_id"],
        }, condition="attribute_not_exists(batched_with) AND attribute_not_exists(call_done) AND #st = :planned",
            condition_names={"#st": "status"}, condition_values={":planned": "planned"})
        return True
    except ClientError as exc:
        if conditional_failed(exc):
            return False
        raise


# ---------------------------------------------------------------- step 3: pickup
def pickup(order_id: str, now: datetime) -> dict:
    """Rider is at the store and the order is packed: FEFO-pick the units and hand over."""
    order = get_item("orders", {"order_id": order_id})
    if order["status"] in ("picked_up", "delivered"):
        return {"order_id": order_id, "delivered_at": order["delivered_at_planned"]}
    cost = load_config()["riders"]["cost_per_min"]
    res = pick({"store_id": order["store_id"],
                "lines": [{"sku_id": l["sku_id"], "qty": l["qty"]} for l in order["lines"]]}, now)
    set_fields("orders", {"order_id": order_id},
               {"status": "picked_up", "picked_at": to_iso(now), "pick_ok": res["ok"]})

    pack_wait = max(0.0, (from_iso(order["pickup_at"]) - from_iso(order["pack_ready_at"])).total_seconds() / 60)
    events = [ledger_event("pack_wait", order["store_id"], "", pack_wait, 0, now, order_id=order_id)]
    if not order.get("batched_with"):  # count each rider's wait once per trip
        idle = max(0.0, (from_iso(order["pickup_at"]) - from_iso(order["rider_arrival_at"])).total_seconds() / 60)
        events.append(ledger_event("rider_idle", order["store_id"], "", idle, idle * cost, now,
                                   order_id=order_id, rider_id=order["rider_id"]))
    write_ledger(events)
    return {"order_id": order_id, "delivered_at": order["delivered_at_planned"]}


# ---------------------------------------------------------------- step 4: deliver
def deliver(order_id: str, now: datetime) -> dict:
    order = get_item("orders", {"order_id": order_id})
    if order["status"] == "delivered":
        return {"order_id": order_id, "delivered": True}
    r = load_config()["riders"]
    total_min = (now - from_iso(order["created_at"])).total_seconds() / 60
    on_promise = now <= from_iso(order["promised_at"]) + timedelta(minutes=1)
    within_sla = total_min <= r["sla_min"]
    set_fields("orders", {"order_id": order_id}, {
        "status": "delivered", "delivered_at": to_iso(now), "delivery_min": round(total_min, 2),
        "on_promise": on_promise, "within_sla": within_sla})
    events = [ledger_event("delivery", order["store_id"], "", 1, 0, now, order_id=order_id,
                           minutes=round(total_min, 2), on_promise=on_promise, within_sla=within_sla,
                           batched=bool(order.get("batched_with") or order.get("batched_partner")),
                           fog_band=order.get("fog_band", "unknown"))]

    if order.get("releases_rider"):  # last drop of the trip: the rider is free again
        primary = get_item("orders", {"order_id": order["batched_with"]}) if order.get("batched_with") else order
        engaged = (now - from_iso(primary["call_at"])).total_seconds() / 60 + order["leg_min"]  # + ride back
        set_fields("riders", {"rider_id": order["rider_id"]}, {
            "status": "available", "lat": order["drop_lat"], "lon": order["drop_lon"],
            "orders": [], "reserved_for": ""})
        events.append(ledger_event("rider_cost", order["store_id"], "", engaged, engaged * r["cost_per_min"],
                                   now, order_id=primary["order_id"], rider_id=order["rider_id"]))
    write_ledger(events)
    return {"order_id": order_id, "delivered": True, "minutes": round(total_min, 1), "on_promise": on_promise}


# ---------------------------------------------------------------- helpers
def timeline(order: dict) -> dict:
    return {"order_id": order["order_id"], "pickup_at": order["pickup_at"],
            "delivered_at": order["delivered_at_planned"]}


def store_of(order: dict) -> dict:
    return next(s for s in load_stores() if s["store_id"] == order["store_id"])


def available_riders(store_id: str, now: datetime) -> list[dict]:
    """Free riders on shift right now. Fresh scan, not cached: rider status changes every minute.
    A scan is fine at a few hundred riders; a real fleet would query a store-and-status index."""
    hour = now.astimezone(IST).hour
    return [x for x in scan_all("riders")
            if x["store_id"] == store_id and x["status"] == "available" and on_shift(x, hour)]


def reserve(rider_id: str, order_id: str) -> bool:
    """Soft reservation: succeeds only if the rider is still available. Two orders can never
    hold the same rider."""
    try:
        set_fields("riders", {"rider_id": rider_id}, {"status": "reserved", "reserved_for": order_id},
                   condition="#st = :available", condition_names={"#st": "status"},
                   condition_values={":available": "available"})
        return True
    except ClientError as exc:
        if conditional_failed(exc):
            return False
        raise


def release(rider_id: str, order_id: str) -> None:
    try:
        set_fields("riders", {"rider_id": rider_id}, {"status": "available", "reserved_for": ""},
                   condition="#st = :reserved AND reserved_for = :o", condition_names={"#st": "status"},
                   condition_values={":reserved": "reserved", ":o": order_id})
    except ClientError as exc:
        if not conditional_failed(exc):
            raise


def conditional_failed(exc: ClientError) -> bool:
    return exc.response["Error"]["Code"] == "ConditionalCheckFailedException"
