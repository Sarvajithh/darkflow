"""Invoke a deployed Darkflow Lambda by a short name and print its result.

  python -m scripts.invoke planner
  python -m scripts.invoke ops '{"action":"scan_check","store_id":"DS-SAKET","sku_id":"MILK-TONED-500","batch_id":"INIT-NEW"}'

Short names match part of the CDK function name (e.g. "planner" -> ...ReplenishmentPlanner...).
"""

import json
import sys

import boto3

ALIASES = {
    "weather": "WeatherFetcher",
    "planner": "ReplenishmentPlanner",
    "ops": "InventoryOps",
    "scanner": "AtRiskScanner",
    "markdown": "MarkdownAction",
    "generator": "OrderGenerator",
    "flow": "OrderFlow",
    "riderplan": "RiderPlanner",
    "trucks": "TruckPlanner",
    "truckrun": "TruckRun",
}


def find_function(lam, needle: str) -> str:
    for page in lam.get_paginator("list_functions").paginate():
        for fn in page["Functions"]:
            if needle in fn["FunctionName"] and fn["FunctionName"].startswith("Darkflow"):
                return fn["FunctionName"]
    sys.exit(f"No deployed function matching {needle!r}")


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    lam = boto3.client("lambda")
    name = find_function(lam, ALIASES.get(sys.argv[1], sys.argv[1]))
    payload = sys.argv[2] if len(sys.argv) > 2 else "{}"
    resp = lam.invoke(FunctionName=name, Payload=payload.encode())
    body = json.loads(resp["Payload"].read() or "null")
    if resp.get("FunctionError"):
        print(f"ERROR in {name}:")
    print(json.dumps(body, indent=2))


if __name__ == "__main__":
    main()
