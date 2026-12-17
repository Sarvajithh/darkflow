"""When will an order be packed?"""


def pack_minutes(items: int, zones: int, items_ahead: int, r: dict) -> float:
    """Queue wait + own picking time.

    Queue: items already waiting, shared across the store's pickers. At peak this term dominates,
    which is why item count alone is a poor estimate.
    Own: fixed overhead + per item + a walk for each extra temperature zone (chilled, frozen).
    """
    queue_s = items_ahead * r["sec_per_item"] / r["pickers_per_store"]
    own_s = r["sec_order_overhead"] + items * r["sec_per_item"] + max(0, zones - 1) * r["sec_zone_switch"]
    return (queue_s + own_s) / 60


def items_ahead(order: dict, queue: list[dict]) -> int:
    """Items in unpacked orders that will be picked before this one: higher priority first,
    then earlier orders."""
    mine = (-order.get("priority", 0), order["created_at"])
    return sum(o["items"] for o in queue
               if o["order_id"] != order["order_id"] and (-o.get("priority", 0), o["created_at"]) < mine)
