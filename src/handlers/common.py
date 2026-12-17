"""Shared AWS helpers for handlers: table access, Decimal conversion, cached config.
Business logic does not belong here; it lives in core/."""

import json
import os
import time
from datetime import datetime
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer

from core.timeutil import to_iso

dynamodb = boto3.resource("dynamodb")
client = boto3.client("dynamodb")  # transactions need the low-level client
_serializer = TypeSerializer()


def table(name: str):
    """table("batches") -> the table named in env var BATCHES_TABLE."""
    return dynamodb.Table(os.environ[f"{name.upper()}_TABLE"])


def table_name(name: str) -> str:
    return os.environ[f"{name.upper()}_TABLE"]


# ---------------------------------------------------------------- number conversion
def to_dynamo(value):
    """Python floats -> Decimal (boto3 rejects floats), recursively."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [to_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items()}
    return value


def from_dynamo(value):
    """Decimal -> int or float, recursively, so core/ only ever sees plain Python numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    return value


def ddb(value: dict) -> dict:
    """Plain dict -> low-level DynamoDB format ({"S": ...}, {"N": ...}) for client calls."""
    return {k: _serializer.serialize(to_dynamo(v)) for k, v in value.items()}


# ---------------------------------------------------------------- cached reference data
_cache: dict = {}
CACHE_SECONDS = 300  # a warm Lambda re-reads config at most every 5 minutes


def _cached(key: str, loader):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = loader()
    _cache[key] = (time.time(), value)
    return value


def scan_all(name: str) -> list[dict]:
    t, items, kwargs = table(name), [], {}
    while True:
        page = t.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return from_dynamo(items)
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def load_config() -> dict:
    return _cached("config", lambda: {i["key"]: json.loads(i["value_json"]) for i in scan_all("config")})


def load_skus() -> dict:
    return _cached("skus", lambda: {s["sku_id"]: s for s in scan_all("skus")})


def load_stores() -> list[dict]:
    return _cached("stores", lambda: [s for s in scan_all("stores") if s["kind"] == "store"])


# ---------------------------------------------------------------- queries
def query_batches(pk: str) -> list[dict]:
    """All batches for one store+SKU, oldest expiry first (DynamoDB sorts by the sk string)."""
    t, items, kwargs = table("batches"), [], {"KeyConditionExpression": Key("pk").eq(pk)}
    while True:
        page = t.query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return from_dynamo(items)
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def weather_by_hour(point_id: str, start: datetime, end: datetime) -> dict:
    resp = table("weather").query(
        KeyConditionExpression=Key("point_id").eq(point_id) & Key("hour").between(to_iso(start), to_iso(end)))
    return {r["hour"]: r for r in from_dynamo(resp["Items"])}


def write_ledger(events: list[dict]) -> None:
    if not events:
        return
    with table("ledger").batch_writer() as batch:
        for e in events:
            batch.put_item(Item=to_dynamo(e))
