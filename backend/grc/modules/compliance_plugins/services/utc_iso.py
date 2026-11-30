"""Timestamps of CIS runs are stored as naive UTC (datetime.utcnow()). Serialise them WITH the UTC
offset, so a browser cannot read them as local time (the "5h ago" for a scan that ran 2 minutes ago)."""
from datetime import datetime, timezone
from typing import Optional


def utc_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
