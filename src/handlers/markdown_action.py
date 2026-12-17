"""Triggered by batch.at_risk events: set a markdown on the store's SKU, and for larger lots
ask Bedrock for one line of bundle-offer copy."""

import json
import os
from datetime import datetime, timezone

import boto3

from core.atrisk import markdown_pct
from core.inventory import batch_pk
from core.ledger import ledger_event
from handlers.common import from_dynamo, load_config, load_skus, table, write_ledger

bedrock = boto3.client("bedrock-runtime")


def handler(event, context):
    risk = event["detail"]
    now = datetime.now(timezone.utc)
    cfg, skus = load_config(), load_skus()
    sku = skus[risk["sku_id"]]
    pk = batch_pk(risk["store_id"], risk["sku_id"])
    pct = markdown_pct(risk["projected_unsold"], risk["units_at_risk"], cfg["markdown_ladder"])

    current = from_dynamo(table("stock").get_item(Key={"pk": pk}).get("Item", {}))
    wants_offer = (cfg["offers"]["enabled"]
                   and risk["projected_unsold"] * sku["price"] >= cfg["offers"]["min_value_rs"])
    # The scanner re-flags every hour. Only act when the markdown is new, deeper or longer,
    # or when an offer is still missing (e.g. Bedrock failed last time).
    markdown_in_place = (current.get("markdown_pct", 0) >= pct
                         and current.get("markdown_until", "") >= risk["until"])
    if markdown_in_place:
        if not wants_offer or current.get("offer_text"):
            return {"skipped": "markdown already in place", "pk": pk}
        offer = bundle_copy(sku, current["markdown_pct"], list(skus.values()))
        if offer:  # offer-only retry: no new ledger event, the markdown itself is unchanged
            table("stock").update_item(Key={"pk": pk}, UpdateExpression="SET offer_text = :o",
                                       ExpressionAttributeValues={":o": offer})
        return {"pk": pk, "offer_retry": bool(offer), "offer_text": offer}

    offer = bundle_copy(sku, pct, list(skus.values())) if wants_offer else None

    update = "SET markdown_pct = :p, markdown_until = :u, markdown_reason = :r"
    values = {":p": pct, ":u": risk["until"],
              ":r": f"{risk['projected_unsold']} of {risk['units_at_risk']} units expected unsold"}
    if offer:
        update += ", offer_text = :o"
        values[":o"] = offer
    table("stock").update_item(Key={"pk": pk}, UpdateExpression=update, ExpressionAttributeValues=values)

    # Expected cost of the discount, so the dashboard can weigh it against spoilage avoided.
    write_ledger([ledger_event("markdown", risk["store_id"], risk["sku_id"], risk["projected_unsold"],
                               risk["projected_unsold"] * sku["price"] * pct / 100, now,
                               pct=pct, until=risk["until"], offer_text=offer or "")])
    result = {"pk": pk, "markdown_pct": pct, "until": risk["until"], "offer_text": offer}
    print(json.dumps(result))
    return result


def bundle_copy(sku: dict, pct: int, all_skus: list[dict]) -> str | None:
    """One short in-app banner line. Failure is fine: the markdown still applies without copy."""
    partners = ", ".join(s["name"] for s in all_skus if s["category"] != sku["category"])
    prompt = (
        f"Write one in-app banner line (max 14 words) for a quick-commerce app in Delhi in winter. "
        f"Offer: {pct}% off {sku['name']}, suggested as a bundle with ONE item from this list: {partners}. "
        f"Warm, simple English, no emojis, no hashtags, no quotes. Reply with the line only."
    )
    try:
        resp = bedrock.converse(
            modelId=os.environ["OFFER_MODEL_ID"],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 60, "temperature": 0.7},
        )
        return resp["output"]["message"]["content"][0]["text"].strip().strip('"')
    except Exception as exc:
        print(json.dumps({"bedrock_error": str(exc)}))
        return None
