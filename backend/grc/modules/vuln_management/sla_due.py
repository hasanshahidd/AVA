"""Effective remediation due date - ONE rule behind every "overdue" / "past SLA" number.

A finding created by hand gets `due_date` stamped from the SLA policy (create endpoint), but scan imports
leave it NULL, so "Past due 0" sat beside critical findings 65 days old against a 7-day SLA. The effective
due date is the stored one, else first detection + the tenant's SLA days for the severity.

Self-check:  python backend/grc/modules/vuln_management/sla_due.py
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Dict, Iterable, Optional

DEFAULT_DAYS = {"critical": 7, "high": 30, "medium": 90, "low": 180, "info": 365}   # = escalation_service.DEFAULT_SLA
_TTL = 60.0
_cache: Dict[tuple, tuple] = {}


def sla_days(db, tenant_ids: Iterable[int]) -> Dict[str, int]:
    """{severity: remediation days} from the tenant's active SLA policy, defaults where none is set (cached 60 s)."""
    key = tuple(sorted(int(t) for t in tenant_ids if t is not None))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    out = dict(DEFAULT_DAYS)
    if key:
        from grc.models import VulnerabilitySLAConfig as C
        try:
            for sev, days in db.query(C.severity, C.remediation_days).filter(C.tenant_id.in_(key), C.is_active.is_(True)).all():
                if sev and days is not None:
                    out[sev.strip().lower()] = int(days)
        except Exception:  # noqa: BLE001 - no policy table yet: the defaults are the policy
            db.rollback()
    _cache[key] = (time.monotonic(), out)
    return out


def effective_due(due_date: Optional[datetime], discovered_at: Optional[datetime], severity: Optional[str],
                  days: Dict[str, int]) -> Optional[datetime]:
    if due_date:
        return due_date
    if not discovered_at:
        return None
    s = (severity or "").strip().lower()
    return discovered_at + timedelta(days=days.get(s, days.get("info", DEFAULT_DAYS["info"])))


if __name__ == "__main__":
    d0 = datetime(2026, 9, 26)
    assert effective_due(None, d0, "Critical", DEFAULT_DAYS) == d0 + timedelta(days=7)
    assert effective_due(None, d0, "informational", DEFAULT_DAYS) == d0 + timedelta(days=365)
    assert effective_due(d0, None, "high", DEFAULT_DAYS) == d0          # a stored due date wins
    assert effective_due(None, None, "high", DEFAULT_DAYS) is None
    print("sla_due self-check OK")
