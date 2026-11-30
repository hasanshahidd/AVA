"""Report cells in the one house date format, in the workspace time zone.

"29 Nov 2026, 13:00" for an instant, "29 Nov 2026" for a calendar date (the same format the
Help Desk UI and the Reports preview use, grc-frontend reports/dates.ts). Stored datetimes are
naive UTC; they are shown as wall-clock time in the workspace zone (tenant_tz). A calendar
date is a day, not an instant, so it is never shifted. A naive timestamp at exactly midnight is
a date stored in a DateTime column (contract end dates, review dates) and shows as that date.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import object_session

from . import tenant_tz

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$")


def fmt_hours(hours: Any) -> Any:
    """Hours -> the dashboard's one adaptive unit (frontend lib/hdFormat fmtDuration): '<1m',
    '35m', '3.7h', '2.3d'. Non-numbers (blank cells) pass through."""
    if isinstance(hours, bool) or not isinstance(hours, (int, float)):
        return hours
    h = max(0.0, float(hours))
    m = int(h * 60 + 0.5)  # half-up, like Math.round
    if h > 0 and m < 1:
        return "<1m"
    if m < 60:
        return f"{m}m"
    return f"{h:.1f}h" if h < 48 else f"{h / 24:.1f}d"


def fmt_date(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"


def to_local(dt: datetime, tz) -> datetime:
    """Naive UTC (or aware) -> naive wall-clock in `tz`."""
    aware = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(tz).replace(tzinfo=None)


def fmt_datetime(dt: datetime, tz) -> str:
    local = to_local(dt, tz)
    return f"{fmt_date(local)}, {local:%H:%M}"


def local_date(dt: Optional[datetime], tz) -> Optional[date]:
    return to_local(dt, tz).date() if dt else None


def _is_midnight(dt: datetime) -> bool:
    return dt.tzinfo is None and (dt.hour, dt.minute, dt.second, dt.microsecond) == (0, 0, 0, 0)


def cell(v: Any, tz) -> Any:
    """One report cell as a person reads it. Non-date values pass through unchanged."""
    if isinstance(v, datetime):
        return fmt_date(v) if _is_midnight(v) else fmt_datetime(v, tz)
    if isinstance(v, date):
        return fmt_date(v)
    if not isinstance(v, str):
        return v
    m = _ISO.match(v.strip())
    if not m:
        return v
    try:
        if m.group(4) is None:
            return fmt_date(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return v
    return cell(dt, tz)


def session_tz(obj: Any):
    """The workspace zone for an ORM row's tenant, looked up once per DB session."""
    try:
        db = object_session(obj)
    except Exception:  # noqa: BLE001 - not an ORM row (tests, plain objects)
        db = None
    tid = getattr(obj, "tenant_id", None)
    if db is None:
        return tenant_tz.zone(None)
    cache = db.info.setdefault("house_dates_tz", {})
    if tid not in cache:
        cache[tid] = tenant_tz.zone(tenant_tz.tenant_tz_name(db, tid))
    return cache[tid]


def zone_label(dt_utc: datetime, tz) -> str:
    """'GMT+5', 'GMT+5:30', 'GMT' (the zone's offset at that instant; same form as the browser's shortOffset)."""
    aware = dt_utc if dt_utc.tzinfo else dt_utc.replace(tzinfo=timezone.utc)
    minutes = int(aware.astimezone(tz).utcoffset().total_seconds() // 60)
    if not minutes:
        return "GMT"
    sign, minutes = ("+" if minutes > 0 else "-"), abs(minutes)
    return f"GMT{sign}{minutes // 60}" + (f":{minutes % 60:02d}" if minutes % 60 else "")


def fmt_with_utc(dt: datetime, tz) -> str:
    """For documents sent outside (a regulator): '30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)'.
    The UTC day is only repeated when it differs; a UTC workspace reads '29 Nov 2026, 21:40 UTC'."""
    utc = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    label = zone_label(utc, tz)
    if label == "GMT":
        return f"{fmt_date(utc)}, {utc:%H:%M} UTC"
    local = to_local(utc, tz)
    utc_part = f"{utc:%H:%M}" if local.date() == utc.date() else f"{utc.day} {_MONTHS[utc.month - 1]}, {utc:%H:%M}"
    return f"{fmt_datetime(utc, tz)} {label} ({utc_part} UTC)"
