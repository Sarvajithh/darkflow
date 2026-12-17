"""Every rupee-relevant event goes to the Ledger table; the dashboard sums these."""

import uuid
from datetime import datetime

from core.timeutil import local_date, to_iso


def ledger_event(kind: str, store_id: str, sku_id: str, units: float, value_rs: float,
                 now: datetime, **detail) -> dict:
    """kind: spoilage | markdown | ... ; value_rs is the money lost or given away (positive)."""
    return {
        "day": local_date(now),  # IST business day, so a night shift doesn't split across two days
        "event_id": f"{to_iso(now)}#{uuid.uuid4().hex[:8]}",  # sortable by time, unique
        "kind": kind,
        "store_id": store_id,
        "sku_id": sku_id,
        "units": round(units, 2),
        "value_rs": round(value_rs, 2),
        "at": to_iso(now),
        **detail,
    }
