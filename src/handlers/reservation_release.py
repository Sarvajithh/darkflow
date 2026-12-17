"""Gives unpaid holds back to the shelf.

  From SQS: each checkout sends itself a message delayed by its hold time. When it arrives, the
            hold is released unless the customer paid meanwhile.
  Sweep:    every 15 minutes, release any hold past its expiry that the message somehow missed
            (e.g. the send failed). Belt and braces: units must never stay locked forever.
"""

import json
from datetime import datetime, timezone

from boto3.dynamodb.conditions import Attr

from core.timeutil import to_iso
from handlers.checkout import release
from handlers.common import table


def handler(event, context):
    now = datetime.now(timezone.utc)
    event = event or {}
    if "Records" in event:
        failures = []
        for record in event["Records"]:
            try:
                release(json.loads(record["body"])["checkout_id"], now, "expired")
            except Exception as exc:  # noqa: BLE001 - only this message is retried, not the batch
                print(json.dumps({"release_failed": record["messageId"], "error": str(exc)}))
                failures.append({"itemIdentifier": record["messageId"]})
        return {"batchItemFailures": failures}
    return sweep(now)


def sweep(now) -> dict:
    t, kwargs, released = table("checkouts"), {}, []
    kwargs["FilterExpression"] = Attr("status").eq("held") & Attr("expires_at").lt(to_iso(now))
    while True:
        page = t.scan(**kwargs)
        for item in page["Items"]:
            if release(item["checkout_id"], now, "expired").get("released"):
                released.append(item["checkout_id"])
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    result = {"swept": len(released), "checkouts": released}
    print(json.dumps(result))
    return result
