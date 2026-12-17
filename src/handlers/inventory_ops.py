"""Store-floor operations: inward, checkout, pick, scan_check.

One Lambda with an "action" field, rather than four Lambdas: they share all their code and
permissions, and an API route per action can point at the same function later.

Stock model:
  checkout:  available -> reserved   (customer has paid; units are promised)
  pick:      reserved  -> gone        (units physically leave, taken from the oldest batches)
  inward:    new batch + available up
"""

import json
import uuid
from datetime import datetime, timezone

from botocore.exceptions import ClientError

from core.inventory import batch_pk, check_scan, new_batch, plan_picks
from core.timeutil import from_iso
from handlers.common import client, ddb, load_skus, query_batches, table, table_name


def handler(event, context):
    action = event.get("action")
    now = datetime.now(timezone.utc)
    actions = {"inward": inward, "checkout": checkout, "pick": pick, "scan_check": scan_check}
    if action not in actions:
        return {"ok": False, "reason": f"unknown action {action!r}", "actions": list(actions)}
    result = actions[action](event, now)
    print(json.dumps({"action": action, "result": result}, default=str))
    return result


def inward(event, now):
    """{"action":"inward","store_id":..,"sku_id":..,"qty":..,"batch_id"?,"expiry"?}"""
    sku = load_skus()[event["sku_id"]]
    expiry = from_iso(event["expiry"]) if event.get("expiry") else None
    batch = new_batch(event["store_id"], sku, int(event["qty"]), now,
                      event.get("batch_id") or f"B-{uuid.uuid4().hex[:8]}", expiry)
    # One transaction: the batch and the stock counter change together or not at all.
    try:
        client.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": table_name("batches"),
                "Item": ddb(batch),
                "ConditionExpression": "attribute_not_exists(pk)",  # same batch never inwarded twice
            }},
            {"Update": {
                "TableName": table_name("stock"),
                "Key": ddb({"pk": batch["pk"]}),
                "UpdateExpression": "SET store_id = :s, sku_id = :k, reserved = if_not_exists(reserved, :zero) "
                                    "ADD available :q",
                "ExpressionAttributeValues": ddb({":s": batch["store_id"], ":k": batch["sku_id"],
                                                  ":zero": 0, ":q": batch["qty"]}),
            }},
        ])
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
            return {"ok": False, "reason": "duplicate_batch", "batch_id": batch["batch_id"]}
        raise
    return {"ok": True, "batch": batch}


def checkout(event, now):
    """{"action":"checkout","store_id":..,"sku_id":..,"qty":..}. Minimal version; P2 adds
    idempotency keys, multi-item carts and reservation expiry."""
    qty = int(event["qty"])
    try:
        table("stock").update_item(
            Key={"pk": batch_pk(event["store_id"], event["sku_id"])},
            UpdateExpression="SET available = available - :q, reserved = reserved + :q",
            ConditionExpression="available >= :q",  # never sell stock we don't have
            ExpressionAttributeValues={":q": qty},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return {"ok": False, "reason": "insufficient_stock"}
        raise
    return {"ok": True, "reserved": qty}


def pick(event, now):
    """{"action":"pick","store_id":..,"lines":[{"sku_id":..,"qty":..}]} -> pick list per line."""
    results = []
    for line in event["lines"]:
        pk = batch_pk(event["store_id"], line["sku_id"])
        qty = int(line["qty"])
        picks, short = plan_picks(query_batches(pk), qty, now)
        if short:
            # The count says we have it but no sellable batch does: phantom stock. P2 handles it.
            results.append({"sku_id": line["sku_id"], "ok": False, "reason": "short", "short": short})
            continue
        items = [{"Update": {
            "TableName": table_name("batches"),
            "Key": ddb({"pk": pk, "sk": p["sk"]}),
            "UpdateExpression": "SET qty = qty - :t",
            "ConditionExpression": "qty >= :t",
            "ExpressionAttributeValues": ddb({":t": p["take"]}),
        }} for p in picks]
        items.append({"Update": {
            "TableName": table_name("stock"),
            "Key": ddb({"pk": pk}),
            "UpdateExpression": "SET reserved = reserved - :q",
            "ConditionExpression": "reserved >= :q",
            "ExpressionAttributeValues": ddb({":q": qty}),
        }})
        try:
            client.transact_write_items(TransactItems=items)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                results.append({"sku_id": line["sku_id"], "ok": False, "reason": "conflict_or_not_reserved"})
                continue
            raise
        results.append({"sku_id": line["sku_id"], "ok": True, "picks": picks})
    return {"ok": all(r["ok"] for r in results), "lines": results}


def scan_check(event, now):
    """{"action":"scan_check","store_id":..,"sku_id":..,"batch_id":..}"""
    batches = query_batches(batch_pk(event["store_id"], event["sku_id"]))
    return check_scan(batches, event["batch_id"], now)
