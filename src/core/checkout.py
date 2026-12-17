"""Safe checkout rules that don't need AWS: cart validation, hold times, shelf-count corrections."""

from datetime import datetime, timedelta

from core.timeutil import to_iso


def clean_cart(lines: list[dict], skus: dict, max_lines: int) -> tuple[list[dict], list[str]]:
    """Merge repeated SKUs, check every line. Returns (lines, errors); any error rejects the cart.
    Merging matters: two lines of the same SKU in one transaction would touch the same stock item
    twice, which DynamoDB refuses."""
    errors, merged = [], {}
    for line in lines or []:
        sku_id = line.get("sku_id")
        try:
            qty = int(line.get("qty", 0))
        except (TypeError, ValueError):
            qty = 0
        if sku_id not in skus:
            errors.append(f"unknown sku {sku_id!r}")
        elif qty <= 0:
            errors.append(f"{sku_id}: qty must be a positive whole number")
        else:
            merged[sku_id] = merged.get(sku_id, 0) + qty
    if not merged and not errors:
        errors.append("empty cart")
    if len(merged) > max_lines:
        errors.append(f"too many products in one cart (max {max_lines})")
    return [{"sku_id": s, "qty": q} for s, q in merged.items()], errors


def cart_value(lines: list[dict], skus: dict) -> float:
    return round(sum(l["qty"] * skus[l["sku_id"]]["price"] for l in lines), 2)


def hold_seconds(requested, cfg: dict) -> int:
    """How long units stay reserved while the customer pays. A caller may ask for a shorter hold
    (the load test does, so expiry shows within a minute) but never longer than the maximum."""
    c = cfg["checkout"]
    if requested is None:
        return c["hold_seconds"]
    return max(c["min_hold_seconds"], min(int(requested), c["max_hold_seconds"]))


def hold_until(now: datetime, seconds: int) -> str:
    return to_iso(now + timedelta(seconds=seconds))


def count_correction(system_qty: int, counted: int, available: int) -> dict:
    """A picker counted a batch. Returns how to fix the books.

    Missing units come out of `available` first. If more are missing than are available, the rest
    were already promised to customers who paid: we can't sell what isn't there, so those units are
    reported as at risk (their orders will come up short at picking) rather than silently hidden."""
    diff = counted - system_qty
    if diff >= 0:
        return {"diff": diff, "available_change": diff, "reserved_at_risk": 0}
    missing = -diff
    from_available = min(available, missing)
    return {"diff": diff, "available_change": -from_available, "reserved_at_risk": missing - from_available}
