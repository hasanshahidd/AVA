"""The workspace time zone that scheduled reports run in (RFP row 36, round-3 reports).

Stored on the tenant's Help Desk settings row (grc_hd_settings.time_zone, boot-healed by
helpdesk_native/itsm_seed). A tenant with no value, no settings row, or a name this server
cannot resolve runs in Asia/Karachi. Stored datetimes stay naive UTC; this module only
converts the wall-clock time a person picks ("every Monday 08:00") to and from UTC, so a
schedule keeps its local time of day in every season.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

DEFAULT_TZ = "Asia/Karachi"
_FALLBACK = timezone(timedelta(hours=5), DEFAULT_TZ)  # PKT has no DST; used if tzdata is missing


def is_valid(name: Optional[str]) -> bool:
    if not name or len(name) > 64:
        return False
    try:
        ZoneInfo(name)
        return True
    except Exception:  # noqa: BLE001 - unknown key, bad characters
        return False


def zone(name: Optional[str]):
    if is_valid(name):
        return ZoneInfo(name)
    try:
        return ZoneInfo(DEFAULT_TZ)
    except Exception:  # noqa: BLE001
        return _FALLBACK


def tenant_tz_name(db: Session, tenant_id: Optional[int]) -> str:
    """The tenant's configured zone name, else Asia/Karachi. Never raises: a missing
    table/column (a DB the Help Desk boot heal has not touched yet) reads as the default."""
    from grc.models import HDSettings  # lazy: keep the scheduler import-light
    try:
        with db.begin_nested():
            row = db.query(HDSettings.time_zone).filter(HDSettings.tenant_id == tenant_id).first()
    except Exception:  # noqa: BLE001
        return DEFAULT_TZ
    name = row[0] if row else None
    return name if is_valid(name) else DEFAULT_TZ


def set_tenant_tz(db: Session, tenant_id: int, name: str):
    """Upsert the zone on the tenant's settings row. Caller audits + commits."""
    from grc.models import HDSettings
    if not is_valid(name):
        raise ValueError(f"'{name}' is not a time zone this server knows (use an IANA name like Asia/Karachi).")
    row = db.query(HDSettings).filter(HDSettings.tenant_id == tenant_id).first()
    if row is None:
        row = HDSettings(tenant_id=tenant_id)
        db.add(row)
    before = row.time_zone
    row.time_zone = name
    db.flush()
    return before


def to_local(utc_naive: Optional[datetime], tz) -> Optional[datetime]:
    if utc_naive is None or tz is None:
        return utc_naive
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)


def to_utc(local_naive: Optional[datetime], tz) -> Optional[datetime]:
    if local_naive is None or tz is None:
        return local_naive
    return local_naive.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def parse_local(value: str) -> datetime:
    """'YYYY-MM-DDTHH:MM' (what a datetime-local input sends) -> naive wall-clock."""
    try:
        return datetime.fromisoformat(str(value).strip()[:16]).replace(second=0, microsecond=0)
    except ValueError:
        raise ValueError(f"'{value}' is not a date and time (use YYYY-MM-DDTHH:MM).")


if __name__ == "__main__":
    pkt = zone(None)
    assert to_utc(datetime(2026, 1, 5, 8, 0), pkt) == datetime(2026, 1, 5, 3, 0)
    assert to_local(datetime(2026, 1, 5, 3, 0), pkt) == datetime(2026, 1, 5, 8, 0)
    assert is_valid("Europe/London") and not is_valid("Mars/Base") and not is_valid("")
    ny = zone("America/New_York")  # DST: 08:00 local is 13:00 UTC in Jan, 12:00 UTC in Jul
    assert to_utc(datetime(2026, 1, 5, 8), ny).hour == 13 and to_utc(datetime(2026, 7, 6, 8), ny).hour == 12
    print("timezone self-check ok")
