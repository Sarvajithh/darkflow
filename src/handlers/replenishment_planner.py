"""First step of the 16:00 IST night plan: tomorrow's truck load for every store (what and how much).
The truck planner then decides WHEN each truck leaves; the load assumes the usual morning arrival."""

import json
from datetime import datetime, timedelta, timezone

from core.forecast import forecast, total_p50
from core.inventory import batch_pk
from core.ordering import order_quantity, projected_sellable
from core.timeutil import floor_local_hour, local_date, next_local_time, to_iso
from handlers.common import (load_config, load_skus, load_stores, query_batches, table,
                             to_dynamo, weather_by_hour)


def handler(event, context):
    now = datetime.now(timezone.utc)
    cfg, skus, stores = load_config(), load_skus(), load_stores()
    o = cfg["ordering"]
    arrival = next_local_time(now, (event or {}).get("arrival_local", o["default_arrival_local"]))
    hours_before = max(0, int((arrival - floor_local_hour(now)).total_seconds() // 3600))
    coverage = o["coverage_hours"]
    summary = {}

    for store in stores:
        sid = store["store_id"]
        weather = weather_by_hour(sid, floor_local_hour(now), arrival + timedelta(hours=coverage))
        lines = {}
        for sku in skus.values():
            batches = query_batches(batch_pk(sid, sku["sku_id"]))
            before = total_p50(forecast(sku, now, hours_before, weather, cfg))
            during = total_p50(forecast(sku, arrival, coverage, weather, cfg))
            sellable = projected_sellable(batches, arrival, before, o["sellable_buffer_hours"])
            line = order_quantity(sku, during, sellable, o["stockout_penalty"],
                                  o["coverage_hours"] + o["sellable_buffer_hours"])
            if line["qty"] > 0:
                lines[sku["sku_id"]] = line

        table("trucks").put_item(Item=to_dynamo({
            "truck_id": f"T-{sid}",
            "plan_date": local_date(arrival),
            "store_id": sid,
            "arrival_planned": to_iso(arrival),
            "status": "planned",
            "lines": lines,
            "created_at": to_iso(now),
        }))
        summary[sid] = {"skus": len(lines), "units": sum(l["qty"] for l in lines.values())}

    result = {"arrival": to_iso(arrival), "stores": summary}
    print(json.dumps(result))
    return result
