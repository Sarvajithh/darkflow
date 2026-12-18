"""A whole fog day on live AWS, compressed, ending in PASS/FAIL. Doubles as the demo-video run.

  python -m scripts.full_day run          # fog on, night plan, trucks, markdowns, 3 order waves, savings
  python -m scripts.full_day run 6        # 6 orders per store per wave (default 4)
  python -m scripts.full_day check        # after the deliveries finish (~30 min): the verdict
  python -m scripts.full_day savings      # recompute and print just the savings for tomorrow's plan

`run` writes what it started to runs/full_day_<id>.json so `check` knows what to look at.
"""

import json
import sys
import time
from datetime import datetime, timezone

import boto3

from scripts import fog_scenario
from scripts.common import ROOT, db_table, invoke
from scripts.night_plan import machine_arn, show

from core.timeutil import IST, from_iso, local_date, next_local_time  # noqa: E402
from infra.names import results_bucket  # noqa: E402

RUNS = ROOT / "runs"
WAVES = ["morning rush", "lunch", "evening fog peak"]


def wait_for(execution_arn: str, minutes: int = 20) -> str:
    sfn = boto3.client("stepfunctions")
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        status = sfn.describe_execution(executionArn=execution_arn)["status"]
        if status != "RUNNING":
            return status
        print("  ...night plan still running", flush=True)
        time.sleep(30)
    return "STILL_RUNNING"


def rupees(x: float) -> str:
    return f"Rs {x:,.0f}"


def run(per_store: int) -> None:
    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%d%H%M%S")
    sfn = boto3.client("stepfunctions")
    night_arn = machine_arn()
    others = sfn.list_executions(stateMachineArn=night_arn, statusFilter="RUNNING")["executions"]
    if others:
        print(f"Warning: {len(others)} night plan(s) already running (e.g. the 16:00 schedule). "
              "Stop them in the console so they don't overwrite tonight's trucks.\n")

    print("1. Fog rolls in")
    fog_scenario.on()

    print("\n2. Night plan: shelf loads, truck departures, rider shifts; trucks drive and arrive")
    arn = sfn.start_execution(stateMachineArn=night_arn, input=json.dumps({"demo": True}))["executionArn"]
    status = wait_for(arn)
    print(f"  night plan {status}")
    if status != "SUCCEEDED":
        sys.exit("Night plan did not succeed: open it in Step Functions and look at the red step.")
    show()

    print("\n3. Shelf scan: expired stock written off, at-risk stock marked down")
    scan = invoke("AtRiskScanner", {})
    print(f"  {json.dumps(scan)[:300]}")

    orders = []
    for i, wave in enumerate(WAVES):
        print(f"\n4.{i + 1} Orders: {wave} ({per_store} per store, through safe checkout, then dispatch)")
        res = invoke("OrderGenerator", {"burst": per_store})
        orders += res.get("orders", [])
        print(f"  created {res.get('created')}, abandoned at checkout {res.get('abandoned_checkouts')}")
        if i < len(WAVES) - 1:
            time.sleep(60)

    print("\n5. What Darkflow saved today (twin-day simulation, DaySavings Lambda -> S3)")
    saved = invoke("DaySavings", {})
    print_savings(saved.get("key"))

    RUNS.mkdir(exist_ok=True)
    record = {"run_id": run_id, "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "plan_date": local_date(next_local_time(now, "06:00")), "night_plan": arn,
              "orders": orders, "savings_key": saved.get("key")}
    (RUNS / f"full_day_{run_id}.json").write_text(json.dumps(record, indent=2))
    print(f"\n{len(orders)} orders are being delivered now. In ~30 minutes: python -m scripts.full_day check")


def bucket() -> str:
    return results_bucket(boto3.client("sts").get_caller_identity()["Account"])


def print_savings(key: str | None) -> None:
    if not key:
        print("  no savings file written: check the DaySavings logs")
        return
    body = json.loads(boto3.client("s3").get_object(Bucket=bucket(), Key=key)["Body"].read())
    cash, kept, sanity = body["cash_saved"], body["orders_kept"], body["sanity"]
    print(f"  {'':<16}{'cash saved':>12}{'orders kept':>13}")
    for piece, label in [("shelf_planner", "Shelf planner"), ("night_trucks", "Night trucks"),
                         ("rider_dispatch", "Rider dispatch"), ("safe_checkout", "Safe checkout")]:
        print(f"  {label:<16}{rupees(cash[piece]):>12}{kept[piece]:>13.0f}")
    print(f"  {'TOTAL':<16}{rupees(cash['total']):>12}{kept['total']:>13.0f}   ({len(body['stores'])} stores)")
    print(f"  = {sanity['cash_share_of_sales']:.1%} of sales, {sanity['cash_share_of_gross_margin']:.0%} of gross margin"
          + ("" if sanity["believable"] else "   <-- too high to be believable: check the assumptions"))
    print(f"  Not in the total: goodwill of kept customers + fog-driving risk avoided, {rupees(body['goodwill']['total'])}. "
          f"Safe checkout assumes {body['assumptions']['phantom_order_share']:.0%} of orders hit phantom stock without holds.")
    for sid, st in body["stores"].items():
        tr = st["truck"]
        print(f"    {sid:<15} {rupees(st['cash_saved']['total']):>9}  {st['orders_kept']['total']:>4.0f} orders kept   "
              f"truck {tr['option']} {tr['depart']}, shelf ready {tr['ready']}, dense fog {st['dense_fog_hours']} h")


def check() -> None:
    runs = sorted(RUNS.glob("full_day_*.json"))
    if not runs:
        sys.exit("No run found: python -m scripts.full_day run")
    rec = json.loads(runs[-1].read_text())
    print(f"Full day {rec['run_id']} (plan date {rec['plan_date']}, {len(rec['orders'])} orders)\n")
    results = []

    def verdict(ok: bool, what: str, detail: str = "") -> None:
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {what}{('  -- ' + detail) if detail else ''}")

    trucks = [t for t in db_table("trucks").scan()["Items"] if t["plan_date"] == rec["plan_date"]]
    late = [t["truck_id"] for t in trucks if t.get("status") != "arrived"]
    verdict(bool(trucks) and not late, f"all {len(trucks)} trucks arrived and inwarded", ", ".join(late))

    stock = db_table("stock").scan()["Items"]
    bad = [s["pk"] for s in stock if s.get("available", 0) < 0 or s.get("reserved", 0) < 0]
    verdict(not bad, f"no stock counter below zero across {len(stock)} store-products (nothing oversold)",
            ", ".join(bad[:5]))

    sfn = boto3.client("stepfunctions")
    flow_arn = machine_arn("darkflow-order-flow").replace(":stateMachine:", ":execution:")
    orders_t = db_table("orders")
    riders = {r["rider_id"]: r for r in db_table("riders").scan()["Items"]}
    states, broken, off_shift, still = {}, [], [], []
    for oid in rec["orders"]:
        status = sfn.describe_execution(executionArn=f"{flow_arn}:{oid}")["status"]
        states[status] = states.get(status, 0) + 1
        order = orders_t.get_item(Key={"order_id": oid}).get("Item", {})
        if status in ("FAILED", "TIMED_OUT", "ABORTED"):
            broken.append(f"{oid} {status}")
        elif status == "RUNNING":
            still.append(oid)
        elif order.get("status") != "delivered":
            broken.append(f"{oid} finished as {order.get('status')}")
        rider = riders.get(order.get("rider_id", ""))
        if rider and order.get("created_at"):
            hour = from_iso(order["created_at"]).astimezone(IST).hour
            if not rider["shift_start"] <= hour < rider["shift_end"]:
                off_shift.append(f"{oid} -> {rider['rider_id']}")
    delivered = states.get("SUCCEEDED", 0)
    verdict(not broken, f"{delivered} of {len(rec['orders'])} orders delivered, none failed",
            "; ".join(broken[:5]))
    if still:
        print(f"WAIT  {len(still)} orders still on their way: run check again in a few minutes")
    verdict(not off_shift, "every rider sent was on shift", "; ".join(off_shift[:5]))

    try:
        boto3.client("s3").head_object(Bucket=bucket(), Key=rec["savings_key"] or "")
        verdict(True, f"savings written to s3://{bucket()}/{rec['savings_key']}")
    except Exception as exc:  # noqa: BLE001 - any failure here just means "not there"
        verdict(False, "savings file in S3", str(exc)[:120])

    print(f"\n{sum(results)}/{len(results)} checks passed" + (" (orders still running)" if still else ""))
    if rec.get("savings_key"):
        print()
        print_savings(rec["savings_key"])


def main() -> None:
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    if args[0] == "run":
        run(int(args[1]) if len(args) > 1 else 4)
    elif args[0] == "check":
        check()
    elif args[0] == "savings":
        print_savings(invoke("DaySavings", {}).get("key"))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
