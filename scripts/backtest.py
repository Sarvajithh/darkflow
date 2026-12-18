"""Last winter on real airport fog, run on AWS (darkflow-winter-backtest workflow).

  python -m scripts.backtest run            # fetch fog (once), replay ~150 stores x 62 days, summarise
  python -m scripts.backtest run --refetch  # download the fog again even if it's already in S3
  python -m scripts.backtest show           # print the latest summary again
  python -m scripts.backtest summarise      # redo only the summary of the latest run (after a deploy
                                            # that changes how it's summarised; ~1 minute)

Takes about 10-15 minutes. Watch it in the Step Functions console: the two Map states fill up.
"""

import json
import sys
import time

import boto3

from botocore.config import Config

from scripts.common import find_function
from scripts.full_day import bucket, rupees
from scripts.night_plan import machine_arn

PIECES = [("shelf_planner", "Shelf planner"), ("night_trucks", "Night trucks"),
          ("rider_dispatch", "Rider dispatch"), ("safe_checkout", "Safe checkout")]


def run(refetch: bool) -> None:
    sfn = boto3.client("stepfunctions")
    arn = sfn.start_execution(stateMachineArn=machine_arn("darkflow-winter-backtest"),
                              input=json.dumps({"refetch": refetch}))["executionArn"]
    print(f"Started {arn.rsplit(':', 1)[-1]}")
    started = time.time()
    while True:
        time.sleep(30)
        status = sfn.describe_execution(executionArn=arn)["status"]
        print(f"  {status} after {int(time.time() - started) // 60} min", flush=True)
        if status != "RUNNING":
            break
    if status != "SUCCEEDED":
        sys.exit("The backtest did not succeed: open it in Step Functions and look at the red step.")
    show()


def show() -> None:
    body = json.loads(boto3.client("s3").get_object(Bucket=bucket(), Key="backtest/latest.json")["Body"].read())
    base = body["variants"]["base"]
    cons = body["variants"].get("conservative")
    p = body["period"]
    print(f"\nWinter {p['start']} to {p['end']}: {base['stores']} stores, {base['store_days']:,} store-days "
          f"(run {body['run_id']})")
    print(f"  {'':<16}{'cash saved':>14}{'orders kept':>13}")
    for key, label in PIECES:
        print(f"  {label:<16}{rupees(base['cash_saved'][key]):>14}{base['orders_kept'][key]:>13,.0f}")
    print(f"  {'TOTAL':<16}{rupees(base['cash_saved']['total']):>14}{base['orders_kept']['total']:>13,.0f}")
    print(f"  = {rupees(base['cash_per_store_day'])} per store per day, {base['cash_share_of_sales']:.1%} of sales, "
          f"{base['cash_share_of_gross_margin']:.0%} of gross margin")
    if cons:
        print(f"  Conservative assumptions: {rupees(cons['cash_saved']['total'])} "
              f"({cons['cash_share_of_gross_margin']:.0%} of gross margin)")
    print(f"  Not in the total: goodwill {rupees(base['goodwill'])}. "
          f"Store-days skipped for missing airport data: {body['skipped_store_days']}")

    print(f"\n  {'city':<12}{'stores':>7}{'fog nights':>11}{'cash saved':>14}{'per store-day':>15}")
    for city, c in sorted(body["cities"].items(), key=lambda kv: -kv[1]["cash_saved"]["total"]):
        print(f"  {city:<12}{c['stores']:>7}{c['fog_nights']:>11}{rupees(c['cash_saved']['total']):>14}"
              f"{rupees(c['cash_per_store_day']):>15}")

    print(f"\n  Calling the night ({body['fog_nights']} fog nights in {body['city_nights']} city-nights):")
    for name, label in (("persistence", "same as last night"), ("plan", "22:00 rule"), ("recheck", "03:00 recheck")):
        n = body["night_calls"][name]
        print(f"    {label:<20} caught {n['fog_called_and_came']:>3}, missed {n['fog_missed']:>3}, "
              f"false alarms {n['false_alarms']:>3}, right {n['right_share']:.0%}")
    t = body["trucks"]
    print(f"  Early trucks: {t['early_runs']} runs, {t['early_needed']} needed, {t['early_not_needed']} not needed; "
          f"stale mornings {t['stale_mornings_without_darkflow']} without Darkflow, "
          f"{t.get('stale_mornings_with_darkflow', t['stale_mornings_missed'])} with (any staleness)")
    if "fresh_sales_hit_with" in t:
        print(f"  Fresh sales lost on those mornings: {t['fresh_sales_hit_without']:.1%} without, "
              f"{t['fresh_sales_hit_with']:.1%} with Darkflow")
    r = body.get("stale_reasons")
    if r:
        print(f"  Stale with Darkflow because: fog not called at 22:00 {r['fog_not_called']}, "
              f"no early slot {r['called_but_no_early_slot']}, early truck still stale {r['early_truck_still_stale']}")
    if body.get("sweep"):
        print(f"\n  {'22:00 rule':<12}{'missed':>8}{'early, no fog':>15}{'stale':>7}{'night trucks':>14}{'total':>14}")
        for v in body["sweep"]:
            print(f"  {v['variant']:<12}{v['night_calls']['fog_missed']:>8}{v['trucks']['early_not_needed']:>15}"
                  f"{v['trucks'].get('stale_mornings_with_darkflow', v['trucks']['stale_mornings_missed']):>7}{rupees(v['night_trucks_rs']):>14}{rupees(v['total_rs']):>14}")
    print("  Best nights: " + ", ".join(f"{b['city']} {b['date']} ({rupees(b['cash_per_store'])}/store)"
                                        for b in body["best_nights"][:3]))


def summarise() -> None:
    latest = json.loads(boto3.client("s3").get_object(Bucket=bucket(), Key="backtest/latest.json")["Body"].read())
    print(f"Summarising run {latest['run_id']} again with the deployed code...")
    # Summarising reads ~100 chunk files: allow up to the Lambda's 15 minutes, and never retry,
    # so a slow answer can't start a second summary.
    lam = boto3.client("lambda", config=Config(read_timeout=900, retries={"max_attempts": 0}))
    resp = lam.invoke(FunctionName=find_function("WinterBacktest"),
                      Payload=json.dumps({"step": "summarise", "run_id": latest["run_id"]}).encode())
    if resp.get("FunctionError"):
        sys.exit(f"Summary failed: {resp['Payload'].read().decode()[:500]}")
    show()


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "run":
        run(refetch="--refetch" in sys.argv)
    elif cmd == "show":
        show()
    elif cmd == "summarise":
        summarise()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
