"""Run the night plan now, and show what it decided.

  python -m scripts.night_plan demo     # whole night in ~10 minutes: plan, re-check, trucks run
  python -m scripts.night_plan show     # each truck's decision, reason and saving

`demo` plans tomorrow morning's trucks with the real departure times and fog forecast; only the
waiting is compressed, so the trucks "drive" a minute apart and inward their load straight away.
"""

import json
import sys
from datetime import datetime, timezone

import boto3

from scripts.common import db_table

from core.timeutil import from_iso, IST, local_date, next_local_time  # noqa: E402


def machine_arn(name: str = "darkflow-night-plan") -> str:
    sfn = boto3.client("stepfunctions")
    for page in sfn.get_paginator("list_state_machines").paginate():
        for m in page["stateMachines"]:
            if m["name"] == name:
                return m["stateMachineArn"]
    sys.exit(f"State machine {name} not deployed")


def demo() -> None:
    resp = boto3.client("stepfunctions").start_execution(stateMachineArn=machine_arn(),
                                                          input=json.dumps({"demo": True}))
    print("Started:", resp["executionArn"])
    print("Watch it in Step Functions -> darkflow-night-plan. Then: python -m scripts.night_plan show")


def hm(iso: str | None) -> str:
    return from_iso(iso).astimezone(IST).strftime("%H:%M") if iso else "-"


def show() -> None:
    plan_date = local_date(next_local_time(datetime.now(timezone.utc), "06:00"))
    items = [i for i in db_table("trucks").scan()["Items"] if i["plan_date"] == plan_date]
    total = 0.0
    print(f"Trucks for {plan_date}\n")
    for t in sorted(items, key=lambda i: i.get("depart_at", "")):
        c, b = t.get("chosen", {}), t.get("baseline", {})
        saved = float(t.get("saved_rs", 0))
        lo, hi = float(t.get("saved_p10_rs", 0)), float(t.get("saved_p90_rs", 0))
        total += saved
        if saved == 0:
            note = ""
        elif round(lo) == round(hi):
            note = " (fixed: fog risk and spoilage only, no customer orders at risk)"
        else:
            note = f" (likely Rs {lo:,.0f} to {hi:,.0f})"
        print(f"{t['store_id']:<16} {c.get('option', '?'):<8} leave {hm(t.get('depart_at'))} "
              f"arrive {hm(t.get('arrive_at'))}  (regular would arrive {hm(b.get('arrive_at'))})  "
              f"saved Rs {saved:,.0f}{note}  [{t.get('status')}]")
        print(f"    {t.get('reason', '')}")
    print(f"\nTotal saved vs everyone leaving at the regular time: Rs {total:,.0f}")


if __name__ == "__main__":
    {"demo": demo, "show": show}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
