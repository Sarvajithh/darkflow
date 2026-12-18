"""Loads data/*.json into the deployed tables and generates the starting inventory.

Run from the repo root:  AWS_PROFILE=hack python -m scripts.seed
Safe to re-run: items are overwritten by key. Batches from a previous run with different expiry
times are NOT removed; use --wipe-batches for a clean reset.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # so we can reuse core/ exactly as the Lambdas do

from core.rider_supply import clear_day_shifts  # noqa: E402
from core.seeding import clear_day_orders, config_items, initial_inventory, initial_riders  # noqa: E402
from infra.names import TABLES  # noqa: E402


def to_dynamo(value):
    """boto3 rejects Python floats; DynamoDB numbers must be Decimal."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [to_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items()}
    return value


def put_all(table, items: list[dict]) -> None:
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=to_dynamo(item))
    print(f"  {table.name}: {len(items)} items")


def wipe(table, key_names: list[str]) -> None:
    scan = table.scan(ProjectionExpression=", ".join(key_names))
    with table.batch_writer() as batch:
        for item in scan["Items"]:
            batch.delete_item(Key={k: item[k] for k in key_names})
    print(f"  wiped {table.name}: {len(scan['Items'])} items")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--wipe-batches", action="store_true")
    parser.add_argument("--lean", action="store_true",
                        help="thin evening shelves, as before a morning truck (use with --wipe-batches)")
    all_parts = ["stores", "skus", "config", "inventory", "riders"]
    parser.add_argument("--only", nargs="+", choices=all_parts,
                        help="seed only these parts, e.g. --only config riders")
    args = parser.parse_args()
    parts = set(args.only or all_parts)

    stores = json.loads((ROOT / "data/stores.json").read_text())
    skus = json.loads((ROOT / "data/skus.json").read_text())
    config = json.loads((ROOT / "data/config.json").read_text())

    db = boto3.resource("dynamodb")
    t = {k: db.Table(name) for k, name in TABLES.items()}

    if args.wipe_batches:
        wipe(t["batches"], ["pk", "sk"])

    batches, stock = initial_inventory(stores, skus, config["hourly_profile"],
                                       now=datetime.now(timezone.utc), seed=args.seed, lean=args.lean)
    print("Seeding:")
    if "stores" in parts:
        put_all(t["stores"], stores)
    if "skus" in parts:
        put_all(t["skus"], skus)
    if "config" in parts:
        put_all(t["config"], config_items(config))
    if "inventory" in parts:
        put_all(t["batches"], batches)
        put_all(t["stock"], stock)
    if "riders" in parts:
        shifts = clear_day_shifts(clear_day_orders(skus, config), config["riders"])
        put_all(t["riders"], initial_riders(stores, shifts, seed=args.seed))


if __name__ == "__main__":
    main()
