"""Hourly: write off expired stock, then flag stock that won't sell before it expires."""

import json
import os
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

from core.atrisk import assess
from core.forecast import forecast
from core.inventory import batch_pk, expired_batches
from core.ledger import ledger_event
from core.timeutil import floor_local_hour
from handlers.common import (client, ddb, load_config, load_skus, load_stores, query_batches,
                             table_name, weather_by_hour, write_ledger)

events_client = boto3.client("events")


def handler(event, context):
    now = datetime.now(timezone.utc)
    cfg, skus, stores = load_config(), load_skus(), load_stores()
    lookahead = cfg["at_risk"]["lookahead_hours"]
    start = floor_local_hour(now)
    ledger, at_risk, written_off = [], [], 0

    for store in stores:
        sid = store["store_id"]
        weather = weather_by_hour(sid, start, start + timedelta(hours=lookahead))
        for sku in skus.values():
            pk = batch_pk(sid, sku["sku_id"])
            batches = query_batches(pk)

            for b in expired_batches(batches, now):
                if write_off(pk, b):
                    written_off += 1
                    ledger.append(ledger_event("spoilage", sid, sku["sku_id"], b["qty"],
                                               b["qty"] * sku["cost"], now, batch_id=b["batch_id"]))

            fc = forecast(sku, now, lookahead, weather, cfg)
            risk = assess(sku, batches, [h["p50"] for h in fc], start, now, cfg)
            if risk:
                at_risk.append({**risk, "store_id": sid})

    write_ledger(ledger)
    publish(at_risk)
    result = {"written_off_batches": written_off, "at_risk": len(at_risk),
              "at_risk_skus": [f"{r['store_id']}#{r['sku_id']}" for r in at_risk]}
    print(json.dumps(result))
    return result


def write_off(pk: str, batch: dict) -> bool:
    """Delete the expired batch and remove its units from the counter, atomically.
    The condition makes it safe if two scans overlap: only one of them succeeds."""
    try:
        client.transact_write_items(TransactItems=[
            {"Delete": {
                "TableName": table_name("batches"),
                "Key": ddb({"pk": pk, "sk": batch["sk"]}),
                "ConditionExpression": "attribute_exists(pk) AND qty = :q",
                "ExpressionAttributeValues": ddb({":q": batch["qty"]}),
            }},
            {"Update": {
                "TableName": table_name("stock"),
                "Key": ddb({"pk": pk}),
                # Simplification: assumes expired units were not already reserved by a checkout.
                "UpdateExpression": "ADD available :neg",
                "ExpressionAttributeValues": ddb({":neg": -batch["qty"]}),
            }},
        ])
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
            return False
        raise


def publish(at_risk: list[dict]) -> None:
    """One batch.at_risk event per store+SKU on our bus. PutEvents takes at most 10 entries per call."""
    entries = [{
        "Source": "darkflow.shelf",
        "DetailType": "batch.at_risk",
        "Detail": json.dumps(r),
        "EventBusName": os.environ["BUS_NAME"],
    } for r in at_risk]
    for i in range(0, len(entries), 10):
        resp = events_client.put_events(Entries=entries[i:i + 10])
        if resp.get("FailedEntryCount"):
            print(json.dumps({"put_events_failed": resp["FailedEntryCount"]}))
