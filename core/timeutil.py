"""UTC time without the deprecated datetime.utcnow() (ISO 25010 audit, REC-11).

STRADA stores naive UTC datetimes; utcnow() keeps that form, so values compare and store exactly
as before.
"""
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Current UTC time as a naive datetime (same value datetime.utcnow() returned)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
