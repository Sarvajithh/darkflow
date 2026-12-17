"""Simulated customers. Every 5 minutes (when enabled), or on demand with {"burst": N}:
create orders that follow the demand forecast, reserve their stock, start one workflow each."""

import json
import os
import random
from datetime import datetime, timezone

import boto3

from core.forecast import hourly_mean
from core.orders import new_order, poisson
from handlers.common import current_weather, load_config, load_skus, load_stores, table, to_dynamo
from handlers.inventory_ops import checkout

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
    created = []

    for store in stores:
        weather = current_weather(store["store_id"], now)
        weights = {sid: hourly_mean(sku, now, weather, cfg) for sid, sku in skus.items()}
        units_per_hour = sum(weights.values())
        n = int(burst) if burst else poisson(rng, units_per_hour / gen["items_mean"] * TICK_MINUTES / 60)

        for _ in range(n):
            order = new_order(store, now, rng, weights, skus, gen)
            # Reserve stock line by line; drop lines the store can't cover (a real app would say "sold out").
            order["lines"] = [l for l in order["lines"]
                              if checkout({"store_id": store["store_id"], "sku_id": l["sku_id"], "qty": l["qty"]}, now)["ok"]]
            if not order["lines"]:
                continue
            order["items"] = sum(l["qty"] for l in order["lines"])
            order["zones"] = sorted({l["zone"] for l in order["lines"]})
            table("orders").put_item(Item=to_dynamo(order))
            sfn.start_execution(stateMachineArn=os.environ["ORDER_FLOW_ARN"], name=order["order_id"],
                                input=json.dumps({"order_id": order["order_id"]}))
            created.append(order["order_id"])

    result = {"created": len(created), "orders": created}
    print(json.dumps(result))
    return result
