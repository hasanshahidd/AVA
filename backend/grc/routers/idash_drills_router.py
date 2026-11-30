"""Records behind dashboard figures that have no list endpoint of their own (interactive dashboards).

GET /idash/helpdesk-window-tickets?from_date&to_date
    The tickets behind the Performance page's Help Desk card, which reads /helpdesk/dashboard-overview
    (helpdesk_native.dashboard.analytics) over the same window. Each row carries the per-ticket facts that
    card aggregates, computed with the SAME helpers (sla_verdict, the created-window rule, the
    first-response / resolution deltas), so a drawer filtered on them totals exactly the card's figure:
      in_window      created in [from, to]          -> Still open / status bar / "of N created"
      category       Open | Paused | Resolved        -> the status bar segments
      sla            met | breached | None           -> SLA fulfilled = met / (met + breached)
      first_response_hours, resolution_days          -> the averages (drawer sorted by them)
      created_day, resolved_day                      -> New / Resolved and the weekly bars (any ticket)
Tenant-scoped (the request's tenant), read-only, Help Desk view permission (same as the card).
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..models import get_db
from ..modules.helpdesk_native.common import require_view, tenant_id
from ..modules.helpdesk_native.dashboard import RESOLVED, _status_ids_by_category, _to_date, sla_verdict

router = APIRouter(prefix="/idash", tags=["Interactive dashboards (drills)"])


def window_ticket_rows(all_rows, resolved_ids, now: datetime, lo: datetime, hi: datetime) -> List[Dict[str, Any]]:
    """Pure: one row per ticket created OR resolved in [lo, hi). Tested in tests/test_idash_drills.py."""
    out = []
    for t in all_rows:
        c, r = getattr(t, "created_at", None), getattr(t, "resolution_date", None)
        created_in = bool(c) and lo <= c < hi
        resolved_in = bool(r) and lo <= r < hi
        if not (created_in or resolved_in):
            continue
        fr = getattr(t, "first_responded_on", None)
        out.append({
            "id": t.id, "name": str(getattr(t, "name", None) or t.id), "subject": getattr(t, "subject", None) or "",
            # HDTicket.status is the status ROW (a relationship): its agent label, never the object (crashed the drawer)
            "status": getattr(getattr(t, "status", None), "label_agent", getattr(t, "status", None)) or "", "category": getattr(t, "status_category", None) or "Open",
            "in_window": created_in,
            "sla": sla_verdict(t, resolved_ids, now) if created_in else None,
            "first_response_hours": round((fr - c).total_seconds() / 3600, 2) if created_in and c and fr and fr >= c else None,
            "resolution_days": round((r - c).total_seconds() / 86400, 2) if created_in and c and r and r >= c else None,
            "created_day": c.date().isoformat() if created_in else None,
            "resolved_day": r.date().isoformat() if resolved_in else None,
            "created_at": c.isoformat() if c else None,
        })
    return out


@router.get("/helpdesk-window-tickets")
def helpdesk_window_tickets(from_date: Optional[str] = None, to_date: Optional[str] = None,
                            db: Session = Depends(get_db), _: bool = Depends(require_view)):
    from ..models import HDTicket
    tid = tenant_id(db)
    if tid is None:
        return {"tickets": []}
    now = datetime.utcnow()
    to_d = _to_date(to_date, now.date())
    from_d = _to_date(from_date, to_d - timedelta(days=29))
    lo = datetime.combine(from_d, datetime.min.time())
    hi = datetime.combine(to_d + timedelta(days=1), datetime.min.time())
    rows = db.query(HDTicket).filter(HDTicket.tenant_id == tid).all()
    resolved_ids = _status_ids_by_category(db, tid).get(RESOLVED, set())
    return {"from_date": from_d.isoformat(), "to_date": to_d.isoformat(),
            "tickets": window_ticket_rows(rows, resolved_ids, now, lo, hi)}
