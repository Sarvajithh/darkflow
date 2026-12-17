from datetime import datetime, timedelta, timezone

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
IST = timezone(timedelta(hours=5, minutes=30))


def to_iso(dt: datetime) -> str:
    """UTC ISO string. Fixed width and always UTC, so plain string order == time order.
    DynamoDB sort keys compare as strings, which is what makes the FEFO query work."""
    return dt.astimezone(timezone.utc).strftime(ISO_FORMAT)


def from_iso(text: str) -> datetime:
    return datetime.strptime(text, ISO_FORMAT).replace(tzinfo=timezone.utc)


def floor_local_hour(dt: datetime) -> datetime:
    """Start of the current IST hour, returned in UTC.

    IST is UTC+5:30, so IST hour starts fall on :30 in UTC (05:00 IST = 23:30Z). Weather rows
    are keyed by IST hours, so every hourly loop must step on IST hours or lookups miss.
    """
    local = dt.astimezone(IST).replace(minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


def next_local_time(now: datetime, hhmm: str) -> datetime:
    """The next occurrence of an IST wall-clock time (e.g. "06:00"), in UTC."""
    h, m = (int(x) for x in hhmm.split(":"))
    local = now.astimezone(IST)
    target = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return target.astimezone(timezone.utc)


def local_at(day: str, hhmm: str) -> datetime:
    """An IST wall-clock time on an IST date, e.g. ("2026-12-19", "04:30"), returned in UTC."""
    h, m = (int(x) for x in hhmm.split(":"))
    y, mo, d = (int(x) for x in day.split("-"))
    return datetime(y, mo, d, h, m, tzinfo=IST).astimezone(timezone.utc)


def local_date(dt: datetime) -> str:
    return dt.astimezone(IST).date().isoformat()
