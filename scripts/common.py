"""Helpers shared by local scripts."""

import json
import sys
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # reuse core/ exactly as the Lambdas do

from infra.names import TABLES  # noqa: E402


def db_table(key: str):
    return boto3.resource("dynamodb").Table(TABLES[key])


def get_config(key: str):
    item = db_table("config").get_item(Key={"key": key}).get("Item")
    return json.loads(item["value_json"]) if item else None


def set_config(key: str, value) -> None:
    """Lambdas cache config for up to 5 minutes, so changes can take that long to be noticed."""
    db_table("config").put_item(Item={"key": key, "value_json": json.dumps(value)})


def find_function(needle: str) -> str:
    lam = boto3.client("lambda")
    for page in lam.get_paginator("list_functions").paginate():
        for fn in page["Functions"]:
            if needle in fn["FunctionName"] and fn["FunctionName"].startswith("Darkflow"):
                return fn["FunctionName"]
    sys.exit(f"No deployed function matching {needle!r}")


def invoke(needle: str, payload: dict | None = None) -> dict:
    lam = boto3.client("lambda")
    resp = lam.invoke(FunctionName=find_function(needle), Payload=json.dumps(payload or {}).encode())
    return json.loads(resp["Payload"].read() or "null")
