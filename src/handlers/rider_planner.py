"""Daily at 16:05 IST: tomorrow's rider gap per store and hour, with incentive slots.
Pass {"day": "today"} to plan the current day instead (handy while a fog scenario is on)."""

import json
from datetime import datetime, timedelta, timezone

from core.forecast import hourly_mean
from core.rider_supply import late_order_rs, plan_hours
from core.timeutil import IST, local_date, next_local_time, to_iso
from handlers.common import load_config, load_skus, load_stores, scan_all, table, to_dynamo, weather_by_hour


def handler(event, context):
    now = datetime.now(timezone.utc)
    cfg, skus, stores = load_config(), load_skus(), load_stores()
    r, items_mean = cfg["riders"], cfg["order_generator"]["items_mean"]
    if (event or {}).get("day") == "today":
        start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    else:
        start = next_local_time(now, "00:00")
    riders = scan_all("riders")
    summary = {}

    for store in stores:
        sid = store["store_id"]
        weather = weather_by_hour(sid, start, start + timedelta(hours=23))
        hours = []
        for i in range(24):
            h = start + timedelta(hours=i)
            w = weather.get(to_iso(h), {})
            units = sum(hourly_mean(sku, h, w, cfg) for sku in skus.values())
            hours.append({"hour": to_iso(h), "local_hour": h.astimezone(IST).hour,
                          "orders": units / items_mean, "fog_band": w.get("fog_band"), "temp_c": w.get("temp_c")})
        rows = plan_hours(hours, [x for x in riders if x["store_id"] == sid], r,
                          late_order_rs(r, cfg["trucks"]["rush_orders"]))
        incentive = [row["local_hour"] for row in rows if row["incentive"]]
        table("shiftplans").put_item(Item=to_dynamo({
            "store_id": sid,
            "plan_date": local_date(start),
            "hours": rows,
            "total_gap": round(sum(max(0.0, row["gap"]) for row in rows), 1),
            "incentive_hours": incentive,
            "extra_riders_booked": sum(row["book"] for row in rows),
            "created_at": to_iso(now),
        }))
        summary[sid] = {"incentive_hours": incentive}

    result = {"plan_date": local_date(start), "stores": summary}
    print(json.dumps(result))
    return result
