"""Rush test for safe checkout, through the real API.

  python -m scripts.load_test run      # 300 customers race for 20 units; every request sent twice
  python -m scripts.load_test check    # 2 minutes later: unpaid holds should be back on sale

What `run` does, on a test store (DS-LOADTEST) so real stores are untouched:
  1. Sets the stock of one product to 20 units.
  2. 300 customers each try to buy 1-2 units at the same moment. Each customer's request is sent
     TWICE at once with the same Idempotency-Key, like an app retrying on a flaky network.
     Requests the API turns away as busy (503/429/500) are retried with the same key.
  3. 70% of the winners pay (also twice); the rest walk away. Their holds last 2 minutes.
Then it checks the books: units held = units the stock counter says are reserved, nothing oversold,
and nobody holds twice.
"""

import argparse
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from boto3.dynamodb.conditions import Attr

from scripts.common import api_call, db_table

STORE, SKU = "DS-LOADTEST", "MILK-TONED-500"
PK = f"{STORE}#{SKU}"


def send(method, path, body=None, key=None, tries=8):
    """One customer request, retried with the SAME key while the API says it's busy."""
    headers = {"Idempotency-Key": key} if key else None
    for attempt in range(tries):
        status, out = api_call(method, path, body, headers)
        if status not in (429, 500, 502, 503, 504):
            return status, out
        time.sleep(random.uniform(0, 0.2 * 2 ** attempt))
    return status, out


def run(args) -> None:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    db_table("stock").put_item(Item={"pk": PK, "store_id": STORE, "sku_id": SKU,
                                     "available": args.units, "reserved": 0})
    rng = random.Random(7)
    customers = [{"key": f"LT-{run_id}-{i:03d}", "qty": rng.choice([1, 1, 2])} for i in range(args.customers)]
    print(f"Run {run_id}: {args.customers} customers, {args.units} units, every request sent twice ...")

    def attempt(c):
        body = {"store_id": STORE, "lines": [{"sku_id": SKU, "qty": c["qty"]}], "hold_seconds": args.hold}
        return c["key"], send("POST", "/checkout", body, key=c["key"])

    started = time.time()
    jobs = [c for c in customers for _ in range(2)]  # the duplicate is the "retry"
    random.shuffle(jobs)
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        results = list(pool.map(attempt, jobs))
    took = time.time() - started

    by_key = {}
    for key, (status, out) in results:
        by_key.setdefault(key, []).append(out.get("ok", False))
    winners = [c for c in customers if any(by_key[c["key"]])]
    split = sum(1 for oks in by_key.values() if len(set(oks)) > 1)
    held = sum(c["qty"] for c in winners)

    payers = [c for c in winners if rng.random() < args.pay_share]
    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        list(pool.map(lambda c: send("POST", f"/checkout/{c['key']}/pay"), payers * 2))  # pay twice, too
    paid = sum(c["qty"] for c in payers)

    stock = db_table("stock").get_item(Key={"pk": PK}, ConsistentRead=True)["Item"]
    records = scan_run(run_id)
    print(f"\n{len(jobs)} checkout requests in {took:.1f} s")
    print(f"  customers who got a hold : {len(winners)} ({held} units)")
    print(f"  sold out                 : {len(customers) - len(winners)}")
    print(f"  stock counter            : available {stock['available']}, reserved {stock['reserved']}")
    print(f"  hold records written     : {len(records)} (one per winning customer)")
    print(f"  paid / walked away       : {len(payers)} ({paid} units) / {len(winners) - len(payers)}")
    check_books(args.units, held, int(stock["available"]), int(stock["reserved"]), len(records), len(winners), split)
    print(f"\nUnpaid holds expire in {args.hold} s. Then run: python -m scripts.load_test check")


def check_books(units, held, available, reserved, records, winners, split) -> None:
    checks = [
        ("never oversold (available >= 0)", available >= 0),
        ("units held == units reserved", held == reserved),
        ("available + reserved == starting stock", available + reserved == units),
        ("no double holds (one record per winner)", records == winners),
        ("both copies of a request got the same answer", split == 0),
    ]
    print()
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")


def scan_run(run_id: str) -> list[dict]:
    t, items, kwargs = db_table("checkouts"), [], {"FilterExpression": Attr("checkout_id").begins_with(f"LT-{run_id}-")}
    while True:
        page = t.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def check(args) -> None:
    runs = sorted({i["checkout_id"].split("-")[1] for i in db_table("checkouts").scan(
        FilterExpression=Attr("store_id").eq(STORE), ProjectionExpression="checkout_id")["Items"]})
    if not runs:
        raise SystemExit("No load test run found")
    records = scan_run(runs[-1])
    by_status = {}
    for r in records:
        by_status.setdefault(r["status"], []).append(int(sum(int(l["qty"]) for l in r["lines"])))
    stock = db_table("stock").get_item(Key={"pk": PK}, ConsistentRead=True)["Item"]
    paid = sum(by_status.get("paid", []))
    print(f"Run {runs[-1]}: " + ", ".join(f"{s} {len(v)} ({sum(v)} units)" for s, v in sorted(by_status.items())))
    print(f"Stock counter: available {stock['available']}, reserved {stock['reserved']}")
    still_held = len(by_status.get("held", []))
    print(f"\n  {'PASS' if int(stock['reserved']) == paid else 'WAIT'}  reserved == paid units ({paid})"
          + ("" if not still_held else f"  ({still_held} holds not released yet: try again in a minute)"))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["run", "check"])
    p.add_argument("--customers", type=int, default=300)
    p.add_argument("--units", type=int, default=20)
    p.add_argument("--hold", type=int, default=120)
    p.add_argument("--pay-share", type=float, default=0.7)
    p.add_argument("--threads", type=int, default=40)
    a = p.parse_args()
    {"run": run, "check": check}[a.cmd](a)
