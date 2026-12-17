"""One truck's morning run, driven by the night-plan workflow's Wait states.

  depart  mark the truck on the road.
  arrive  put the load on the store's shelf as new batches (the shelf planner's inward), minus
          whatever the dock refuses.

The simulation assumes the fog came as forecast, so the dock refuses what the plan expected.
Both steps are safe to run twice: status checks, and inward refuses a batch id it has seen.
"""

import json
import math
from datetime import datetime, timedelta, timezone

from core.ledger import ledger_event
from core.timeutil import from_iso, to_iso
from handlers import inventory_ops
from handlers.common import get_item, load_skus, set_fields, write_ledger


def handler(event, context):
    now = datetime.now(timezone.utc)
    key = {"truck_id": event["truck_id"], "plan_date": event["plan_date"]}
    truck = get_item("trucks", key)
    result = depart(key, truck, now) if event["step"] == "depart" else arrive(key, truck, now)
    print(json.dumps({"step": event["step"], **key, **result}))
    return result


def depart(key, truck, now):
    if truck.get("status") in ("on_road", "arrived"):
        return {"skipped": truck["status"]}
    set_fields("trucks", key, {"status": "on_road", "departed_at": to_iso(now)})
    return {"status": "on_road"}


def arrive(key, truck, now):
    if truck.get("status") == "arrived":
        return {"skipped": "arrived"}
    skus = load_skus()
    chosen = truck.get("chosen", {})
    share, refused = chosen.get("reject_share", 0.0), set(chosen.get("refused_lines", []))
    procured = from_iso(truck["procured_at"])
    store_id = truck["store_id"]
    inwarded, rejected_units, rejected_rs, ledger = 0, 0, 0.0, []

    for sku_id, line in truck.get("lines", {}).items():
        sku = skus[sku_id]
        qty = int(line["qty"])
        accept = 0 if sku_id in refused else math.floor(qty * (1 - share))
        if accept > 0:
            inventory_ops.inward({
                "store_id": store_id, "sku_id": sku_id, "qty": accept,
                "batch_id": f"TRK-{key['plan_date']}",  # one batch per truck per SKU; a re-run is refused
                "expiry": to_iso(procured + timedelta(hours=sku["shelf_life_h"])),
            }, now)
            inwarded += accept
        if qty - accept > 0:
            value = (qty - accept) * sku["cost"]
            rejected_units += qty - accept
            rejected_rs += value
            ledger.append(ledger_event("truck_reject", store_id, sku_id, qty - accept, value, now,
                                       truck_id=key["truck_id"]))
    write_ledger(ledger)
    set_fields("trucks", key, {"status": "arrived", "arrived_at": to_iso(now), "inwarded_units": inwarded,
                               "rejected_units": rejected_units, "rejected_rs": round(rejected_rs, 2)})
    return {"status": "arrived", "inwarded_units": inwarded, "rejected_units": rejected_units}
