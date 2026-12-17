"""Safe checkout: stock counts that stay right under rushes, retries, abandoned payments and drift.

  reserve  whole cart in ONE transaction: every line is held, or none is
  pay      held -> paid (only before the hold expires)
  release  held -> expired/cancelled, units go back on sale (the delayed SQS message calls this)
  count    a picker's shelf count corrects the books; missing units go to the ledger as shrinkage

API routes (HTTP API, IAM-signed requests):
  POST /checkout                {store_id, lines:[{sku_id, qty}], hold_seconds?}  + header Idempotency-Key
  GET  /checkout/{id}
  POST /checkout/{id}/pay
  POST /checkout/{id}/cancel
  POST /stock/count             {store_id, sku_id, batch_id, counted}
"""

import base64
import json
import os
import random
import time
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

from core.checkout import cart_value, clean_cart, count_correction, hold_seconds, hold_until
from core.inventory import batch_pk
from core.ledger import ledger_event
from core.timeutil import to_iso
from handlers.common import (client, ddb, get_item, load_config, load_skus, query_batches, table_name,
                             write_ledger)

sqs = boto3.client("sqs")
RETRYABLE = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"}


# ---------------------------------------------------------------- API entry point
def handler(event, context):
    now = datetime.now(timezone.utc)
    route = event.get("routeKey", "")
    cid = (event.get("pathParameters") or {}).get("id")
    try:
        body = parse_body(event)
        if route == "POST /checkout":
            headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
            result = reserve(body.get("store_id"), body.get("lines"), headers.get("idempotency-key"), now,
                             body.get("hold_seconds"))
        elif route == "GET /checkout/{id}":
            rec = get_item("checkouts", {"checkout_id": cid})
            result = {"ok": True, "status": 200, **rec} if rec else {"ok": False, "status": 404, "reason": "not_found"}
        elif route == "POST /checkout/{id}/pay":
            result = pay(cid, now)
        elif route == "POST /checkout/{id}/cancel":
            result = release(cid, now, "cancelled")
        elif route == "POST /stock/count":
            result = count(body, now)
        else:
            result = {"ok": False, "status": 404, "reason": f"no route {route}"}
    except ValueError as exc:
        result = {"ok": False, "status": 400, "reason": str(exc)}
    print(json.dumps({"route": route, "id": cid, "result": result}, default=str))
    return {"statusCode": result.pop("status", 200), "headers": {"content-type": "application/json"},
            "body": json.dumps(result, default=str)}


def parse_body(event) -> dict:
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError("body is not valid JSON")


# ---------------------------------------------------------------- reserve
def reserve(store_id, raw_lines, key, now, requested_hold=None) -> dict:
    cfg, skus = load_config(), load_skus()
    if not key or len(key) > 100:
        return {"ok": False, "status": 400, "reason": "Idempotency-Key header (1-100 chars) is required"}
    if not store_id:
        return {"ok": False, "status": 400, "reason": "store_id is required"}
    lines, errors = clean_cart(raw_lines, skus, cfg["checkout"]["max_lines"])
    if errors:
        return {"ok": False, "status": 400, "reason": "invalid_cart", "errors": errors}

    seconds = hold_seconds(requested_hold, cfg)
    record = {"checkout_id": key, "store_id": store_id, "lines": lines, "status": "held",
              "created_at": to_iso(now), "expires_at": hold_until(now, seconds),
              "value_rs": cart_value(lines, skus)}
    items = [{"Put": {
        "TableName": table_name("checkouts"),
        "Item": ddb(record),
        "ConditionExpression": "attribute_not_exists(checkout_id)",  # this key has never been used
    }}]
    for line in lines:
        items.append({"Update": {
            "TableName": table_name("stock"),
            "Key": ddb({"pk": batch_pk(store_id, line["sku_id"])}),
            "UpdateExpression": "SET available = available - :q, reserved = reserved + :q",
            "ConditionExpression": "available >= :q",  # never hold units we don't have
            "ExpressionAttributeValues": ddb({":q": line["qty"]}),
        }})

    codes = transact(items, cfg)
    if codes is None:
        send_release(key, seconds)
        return {"ok": True, "status": 201, "checkout_id": key, "expires_at": record["expires_at"],
                "lines": lines, "value_rs": record["value_rs"]}
    if codes == "busy":
        return {"ok": False, "status": 503, "reason": "busy, retry with the same Idempotency-Key"}
    if codes[0] == "ConditionalCheckFailed":
        return replay(key, store_id, lines)
    sold_out = [lines[i - 1]["sku_id"] for i, c in enumerate(codes) if i > 0 and c == "ConditionalCheckFailed"]
    return {"ok": False, "status": 409, "reason": "sold_out", "sold_out": sold_out}


def replay(key, store_id, lines) -> dict:
    """Same key again: answer with what happened the first time, never hold a second time."""
    rec = get_item("checkouts", {"checkout_id": key})
    if rec.get("store_id") != store_id or sorted_lines(rec.get("lines", [])) != sorted_lines(lines):
        return {"ok": False, "status": 422, "reason": "Idempotency-Key already used for a different cart"}
    ok = rec["status"] in ("held", "paid")
    return {"ok": ok, "status": 200 if ok else 409, "replayed": True, "checkout_id": key,
            "checkout_status": rec["status"], "expires_at": rec["expires_at"], "lines": rec["lines"],
            "value_rs": rec.get("value_rs")}


def sorted_lines(lines):
    return sorted((l["sku_id"], int(l["qty"])) for l in lines)


def send_release(key: str, seconds: int) -> None:
    """The release timer. If this send fails the units stay held; the 15-minute sweep catches it."""
    try:
        sqs.send_message(QueueUrl=os.environ["RELEASE_QUEUE_URL"], MessageBody=json.dumps({"checkout_id": key}),
                         DelaySeconds=min(seconds, 900))
    except Exception as exc:  # noqa: BLE001 - logged; the sweep is the safety net
        print(json.dumps({"release_timer_failed": key, "error": str(exc)}))


# ---------------------------------------------------------------- pay
def pay(key, now) -> dict:
    """Payment is simulated: no money moves. What matters is that it can't race the release."""
    try:
        client.update_item(
            TableName=table_name("checkouts"),
            Key=ddb({"checkout_id": key}),
            UpdateExpression="SET #st = :paid, paid_at = :now",
            ConditionExpression="#st = :held AND expires_at > :now",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues=ddb({":paid": "paid", ":held": "held", ":now": to_iso(now)}),
        )
        return {"ok": True, "status": 200, "checkout_id": key, "checkout_status": "paid"}
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    rec = get_item("checkouts", {"checkout_id": key})
    if not rec:
        return {"ok": False, "status": 404, "reason": "not_found"}
    if rec["status"] == "paid":
        return {"ok": True, "status": 200, "checkout_id": key, "checkout_status": "paid", "replayed": True}
    reason = "hold_expired" if rec["status"] in ("held", "expired") else rec["status"]
    return {"ok": False, "status": 409, "reason": reason}


# ---------------------------------------------------------------- release
def release(key, now, why: str) -> dict:
    """held -> expired/cancelled and the units go back on sale, in one transaction.
    Safe to call twice and safe against a payment arriving at the same moment: whichever writes
    first wins, because both require status = held."""
    cfg = load_config()
    rec = get_item("checkouts", {"checkout_id": key})
    if not rec:
        return {"ok": False, "status": 404, "reason": "not_found"}
    if rec["status"] != "held":
        return {"ok": True, "status": 200, "checkout_id": key, "checkout_status": rec["status"], "released": False}
    items = [{"Update": {
        "TableName": table_name("checkouts"),
        "Key": ddb({"checkout_id": key}),
        "UpdateExpression": "SET #st = :new, released_at = :now",
        "ConditionExpression": "#st = :held",
        "ExpressionAttributeNames": {"#st": "status"},
        "ExpressionAttributeValues": ddb({":new": why, ":held": "held", ":now": to_iso(now)}),
    }}]
    for line in rec["lines"]:
        items.append({"Update": {
            "TableName": table_name("stock"),
            "Key": ddb({"pk": batch_pk(rec["store_id"], line["sku_id"])}),
            "UpdateExpression": "SET available = available + :q, reserved = reserved - :q",
            "ConditionExpression": "reserved >= :q",
            "ExpressionAttributeValues": ddb({":q": line["qty"]}),
        }})
    codes = transact(items, cfg)
    if codes == "busy":
        raise RuntimeError(f"release of {key} kept conflicting")  # SQS will redeliver
    if codes is not None:
        if codes[0] == "ConditionalCheckFailed":  # paid or released a moment ago
            latest = get_item("checkouts", {"checkout_id": key})
            return {"ok": True, "status": 200, "checkout_id": key, "checkout_status": latest.get("status"),
                    "released": False}
        # The reserved counter is lower than this hold: the books were already wrong. Say so loudly.
        print(json.dumps({"release_mismatch": key, "codes": codes}))
        return {"ok": False, "status": 409, "reason": "stock_mismatch"}
    units = sum(int(l["qty"]) for l in rec["lines"])
    write_ledger([ledger_event("hold_released", rec["store_id"], "-", units, 0, now, checkout_id=key, why=why)])
    return {"ok": True, "status": 200, "checkout_id": key, "checkout_status": why, "released": True,
            "units": units}


# ---------------------------------------------------------------- shelf count
def count(body, now) -> dict:
    """{store_id, sku_id, batch_id, counted}: what the picker physically found in that batch's bin."""
    store_id, sku_id, batch_id = body.get("store_id"), body.get("sku_id"), body.get("batch_id")
    try:
        counted = int(body.get("counted"))
    except (TypeError, ValueError):
        raise ValueError("counted must be a whole number")
    if counted < 0:
        raise ValueError("counted can't be negative")
    pk = batch_pk(store_id, sku_id)
    cfg, skus = load_config(), load_skus()
    if sku_id not in skus:
        raise ValueError(f"unknown sku {sku_id!r}")

    for _ in range(cfg["checkout"]["conflict_retries"] + 1):
        batch = next((b for b in query_batches(pk) if b["batch_id"] == batch_id), None)
        if not batch:
            return {"ok": False, "status": 404, "reason": "batch_not_found"}
        stock = get_item("stock", {"pk": pk})
        fix = count_correction(int(batch["qty"]), counted, int(stock.get("available", 0)))
        if fix["diff"] == 0:
            return {"ok": True, "status": 200, "diff": 0}
        need = max(0, -fix["available_change"])
        items = [
            {"Update": {  # only if nobody picked from this batch since we read it
                "TableName": table_name("batches"),
                "Key": ddb({"pk": pk, "sk": batch["sk"]}),
                "UpdateExpression": "SET qty = :c, counted_at = :now",
                "ConditionExpression": "qty = :old",
                "ExpressionAttributeValues": ddb({":c": counted, ":old": int(batch["qty"]), ":now": to_iso(now)}),
            }},
            {"Update": {
                "TableName": table_name("stock"),
                "Key": ddb({"pk": pk}),
                "UpdateExpression": "SET available = available + :chg",
                "ConditionExpression": "available >= :need",
                "ExpressionAttributeValues": ddb({":chg": fix["available_change"], ":need": need}),
            }},
        ]
        codes = transact(items, cfg)
        if codes is None:
            break
        if codes == "busy" or "ConditionalCheckFailed" in codes:
            continue  # stock moved while we were counting: read again and redo the maths
    else:
        return {"ok": False, "status": 503, "reason": "stock kept changing, count again"}

    sku = skus[sku_id]
    if fix["diff"] < 0:
        e = ledger_event("shrinkage", store_id, sku_id, -fix["diff"], -fix["diff"] * sku["cost"], now,
                         batch_id=batch_id, reserved_at_risk=fix["reserved_at_risk"])
    else:
        e = ledger_event("count_surplus", store_id, sku_id, fix["diff"], 0, now, batch_id=batch_id)
    write_ledger([e])
    return {"ok": True, "status": 200, **fix}


# ---------------------------------------------------------------- shared
def transact(items: list[dict], cfg: dict):
    """Run a transaction. Returns None on success, "busy" if it kept colliding with other
    transactions, or the per-item cancellation codes (e.g. ["None", "ConditionalCheckFailed"]).

    Many buyers hitting the same stock item at once make DynamoDB cancel some transactions as
    conflicts. Those are safe to retry: nothing was written. Short random waits spread retries out."""
    for attempt in range(cfg["checkout"]["conflict_retries"] + 1):
        try:
            client.transact_write_items(TransactItems=items)
            return None
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = [r.get("Code", "None") for r in exc.response.get("CancellationReasons", [])]
            if codes and (not any(c in RETRYABLE for c in codes) or "ConditionalCheckFailed" in codes):
                return codes
            time.sleep(random.uniform(0, 0.05 * 2 ** attempt))
    return "busy"
