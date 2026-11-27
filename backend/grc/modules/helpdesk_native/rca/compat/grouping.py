"""What the RCA reads from Avacom's alert grouping, for Help Desk tickets.

Avacom reads each monitoring tool's fields for an alert's host, service and tested endpoint, with per-tenant
field lists, and classifies alert events for re-analysis. A Help Desk "alert" (``compat.alerts``) already
names its host (its CI) and service, so the dimensions are read straight from those fields; there are no
tenant field lists.
"""
import enum
from types import SimpleNamespace


class EventKind(str, enum.Enum):
    NEW_ALERT_TYPE = "new_alert_type"
    ESCALATED = "escalated"
    REOPENED = "reopened"
    REPEAT = "repeat"


def load(tenant_id) -> SimpleNamespace:
    """The tenant's grouping settings: no field lists of its own."""
    return SimpleNamespace(fields={})


def provider_of(alert: dict) -> str | None:
    source = alert.get("source")
    return source[0] if isinstance(source, list) and source else None


def field_lists(provider_type: str | None, tenant_fields: dict | None = None) -> dict[str, list[str]]:
    return {"host": ["host"], "service": ["service"], "endpoint": ["endpoint"], "device_ip": ["ip"]}


def read(alert: dict, tenant_fields: dict | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """(dimension -> value, dimension -> the field it came from), lower case."""
    found, origins = {}, {}
    for dimension, fields in field_lists(provider_of(alert)).items():
        for name in fields:
            value = alert.get(name) or (alert.get("labels") or {}).get(name)
            if isinstance(value, str) and value.strip():
                found[dimension], origins[dimension] = value.strip().lower(), name
                break
    return found, origins
