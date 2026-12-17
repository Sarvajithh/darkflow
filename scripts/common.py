"""Helpers shared by local scripts."""

import json
import sys
import threading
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


_api = {}
_api_lock = threading.Lock()  # the load test calls from many threads; look the API up only once


def api_call(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    """Call the Darkflow API with a SigV4-signed request, using your AWS profile's credentials.
    The API refuses unsigned requests, so this is how scripts (and later the dashboard) get in."""
    import urllib.error
    import urllib.request

    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest

    with _api_lock:
        if not _api:
            session = boto3.Session()
            apis = session.client("apigatewayv2").get_apis()["Items"]
            match = [a for a in apis if a["Name"] == "darkflow-api"]
            if not match:
                sys.exit("darkflow-api not deployed")
            _api.update(url=match[0]["ApiEndpoint"], region=session.region_name,
                        creds=session.get_credentials().get_frozen_credentials())  # frozen: thread-safe
    url = _api["url"] + path
    data = json.dumps(body) if body is not None else None
    req = AWSRequest(method=method, url=url, data=data,
                     headers={"content-type": "application/json", **(headers or {})})
    SigV4Auth(_api["creds"], "execute-api", _api["region"]).add_auth(req)
    raw = urllib.request.Request(url, data=data.encode() if data else None, headers=dict(req.headers), method=method)
    try:
        with urllib.request.urlopen(raw, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        text = exc.read()
        try:
            return exc.code, json.loads(text or b"{}")
        except json.JSONDecodeError:
            return exc.code, {"raw": text.decode(errors="replace")[:200]}


def invoke(needle: str, payload: dict | None = None) -> dict:
    lam = boto3.client("lambda")
    resp = lam.invoke(FunctionName=find_function(needle), Payload=json.dumps(payload or {}).encode())
    return json.loads(resp["Payload"].read() or "null")
