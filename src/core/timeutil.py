from datetime import datetime, timezone

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def to_iso(dt: datetime) -> str:
    """UTC ISO string. Fixed width and always UTC, so plain string order == time order.
    DynamoDB sort keys compare as strings, which is what makes the FEFO query work."""
    return dt.astimezone(timezone.utc).strftime(ISO_FORMAT)


def from_iso(text: str) -> datetime:
    return datetime.strptime(text, ISO_FORMAT).replace(tzinfo=timezone.utc)
