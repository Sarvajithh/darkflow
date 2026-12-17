"""Batch-level inventory: inward, FEFO picking and scan checks. Batches are dicts with
pk, sk, batch_id, qty, expiry (UTC ISO) and bin."""

import zlib
from datetime import datetime, timedelta

from core.timeutil import from_iso, to_iso


def batch_pk(store_id: str, sku_id: str) -> str:
    return f"{store_id}#{sku_id}"


def assign_bin(zone: str, batch_id: str) -> str:
    """Deterministic bin per batch, so a batch keeps its bin across retries. A real store would
    ask its layout service; this stands in for that."""
    return f"{zone[0].upper()}-{zlib.crc32(batch_id.encode()) % 40 + 1:02d}"


def new_batch(store_id: str, sku: dict, qty: int, now: datetime, batch_id: str,
              expiry: datetime | None = None) -> dict:
    expiry = expiry or now + timedelta(hours=sku["shelf_life_h"])
    return {
        "pk": batch_pk(store_id, sku["sku_id"]),
        "sk": f"{to_iso(expiry)}#{batch_id}",
        "store_id": store_id,
        "sku_id": sku["sku_id"],
        "batch_id": batch_id,
        "qty": qty,
        "expiry": to_iso(expiry),
        "received_at": to_iso(now),
        "bin": assign_bin(sku["zone"], batch_id),
        "status": "active",
    }


def sellable_batches(batches: list[dict], now: datetime) -> list[dict]:
    """Unexpired batches with stock, oldest expiry first. Expired stock is never offered:
    this is the food-safety block."""
    live = [b for b in batches if b["qty"] > 0 and from_iso(b["expiry"]) > now]
    return sorted(live, key=lambda b: b["sk"])


def plan_picks(batches: list[dict], qty: int, now: datetime) -> tuple[list[dict], int]:
    """FEFO: take from the oldest sellable batch first. Returns (picks, units_short)."""
    picks, need = [], qty
    for b in sellable_batches(batches, now):
        if need == 0:
            break
        take = min(need, b["qty"])
        picks.append({"sk": b["sk"], "batch_id": b["batch_id"], "bin": b["bin"], "take": take})
        need -= take
    return picks, need


def check_scan(batches: list[dict], scanned_batch_id: str, now: datetime) -> dict:
    """What the picker app says when a batch is scanned."""
    scanned = next((b for b in batches if b["batch_id"] == scanned_batch_id), None)
    if scanned is None:
        return {"ok": False, "reason": "unknown_batch"}
    if from_iso(scanned["expiry"]) <= now:
        return {"ok": False, "reason": "expired", "message": "Expired: do not sell. Set aside for write-off."}
    if scanned["qty"] <= 0:
        return {"ok": False, "reason": "empty_batch", "message": "System shows this batch as empty: report a stock mismatch."}
    oldest = sellable_batches(batches, now)[0]
    if oldest["batch_id"] != scanned_batch_id:
        hours_left = (from_iso(oldest["expiry"]) - now).total_seconds() / 3600
        return {
            "ok": False,
            "reason": "older_batch_first",
            "message": f"Pick from bin {oldest['bin']} first: that batch expires in {hours_left:.0f} h.",
            "pick_instead": {"batch_id": oldest["batch_id"], "bin": oldest["bin"], "expiry": oldest["expiry"]},
        }
    return {"ok": True}


def expired_batches(batches: list[dict], now: datetime) -> list[dict]:
    return [b for b in batches if b["qty"] > 0 and from_iso(b["expiry"]) <= now]
