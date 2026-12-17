"""Simulated customers. Every 5 minutes (when enabled), or on demand with {"burst": N}:
create orders that follow the demand forecast, check out through safe checkout (a few abandon at
payment), and start one delivery workflow per paid order."""

import json
import os
import random
from datetime import datetime, timezone

import boto3

from core.forecast import hourly_mean
from core.orders import new_order, poisson
from handlers.common import current_weather, load_config, load_skus, load_stores, table, to_dynamo
from handlers.checkout import pay, reserve

sfn = boto3.client("stepfunctions")
TICK_MINUTES = 5


def handler(event, context):
    event = event or {}
    cfg, skus, stores = load_config(), load_skus(), load_stores()
    gen = cfg["order_generator"]
    burst = event.get("burst")
    if not burst and not gen["enabled"]:
        return {"skipped": "generator off"}

    now = datetime.now(timezone.utc)
    rng = random.Random()  # live traffic: deliberately not seeded
    if event.get("store_id"):
        stores = [s for s in stores if s["store_id"] == event["store_id"]]
    created, abandoned = [], []

    for store in stores:
        weather = current_weather(store["store_id"], now)
        weights = {sid: hourly_mean(sku, now, weather, cfg) for sid, sku in skus.items()}
        units_per_hour = sum(weights.values())
        n = int(burst) if burst else poisson(rng, units_per_hour / gen["items_mean"] * TICK_MINUTES / 60)

        for _ in range(n):
            order = new_order(store, now, rng, weights, skus, gen)
            held = hold_cart(store["store_id"], order, now)
            if not held:
                continue
            if rng.random() < gen["abandon_rate"]:
                abandoned.append(held)  # never pays: the delayed release puts the units back
                continue
            if not pay(held, now)["ok"]:
                continue
            order["checkout_id"] = held
            order["items"] = sum(l["qty"] for l in order["lines"])
            order["zones"] = sorted({l["zone"] for l in order["lines"]})
            table("orders").put_item(Item=to_dynamo(order))
            sfn.start_execution(stateMachineArn=os.environ["ORDER_FLOW_ARN"], name=order["order_id"],
                                input=json.dumps({"order_id": order["order_id"]}))
            created.append(order["order_id"])

    result = {"created": len(created), "orders": created, "abandoned_checkouts": len(abandoned)}
    print(json.dumps(result))
    return result


def hold_cart(store_id: str, order: dict, now) -> str | None:
    """Like a real customer: if something is sold out, remove it and check out again (new attempt,
    new key). Returns the checkout id, or None if nothing in the cart is available."""
    lines = [{"sku_id": l["sku_id"], "qty": l["qty"]} for l in order["lines"]]
    for attempt in range(2):
        key = f"{order['order_id']}-c{attempt}"
        r = reserve(store_id, lines, key, now)
        if r["ok"]:
            kept = {l["sku_id"] for l in lines}
            order["lines"] = [l for l in order["lines"] if l["sku_id"] in kept]
            return key
        if r.get("reason") != "sold_out":
            return None
        lines = [l for l in lines if l["sku_id"] not in r["sold_out"]]
        if not lines:
            return None
    return None
