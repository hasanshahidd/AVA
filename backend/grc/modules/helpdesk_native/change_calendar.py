"""Change calendar + freeze periods (wave-e).

GET /helpdesk/change-calendar lists changes by planned window with a clash flag:
two live changes clash when their windows overlap AND they touch the same CI
(primary ci_id or any impacted CI) or the same business service, or (r18) when their
downstream impact sets from the CMDB dependency graph overlap (ci_impact; listed again in
`impact_clashes_with`). Freeze periods
(grc_hd_change_freeze, CRUD on the settings gate) block submitting/scheduling a
non-emergency change whose window overlaps one — `check_freeze`, called from
change.py. All datetimes are naive UTC, like every HD datetime.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, HDChangeFreeze, HDTicket, HDTicketCI, get_db
from ...routers.auth_router import require_auth
from . import ci_impact, releases
from .audit import hd_audit
from .common import _require_any, iso, require_processes_view, require_settings_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

require_freeze_view = _require_any("helpdesk:processes:view", "helpdesk:settings:view")
NO_CLASH_STATES = {"cancelled", "rejected", "closed"}


def _naive(d: Optional[datetime]) -> Optional[datetime]:
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d is not None and d.tzinfo else d


def overlapping_freeze(db: Session, tid: int, start: datetime, end: datetime) -> Optional[HDChangeFreeze]:
    """First freeze overlapping [start, end); a zero-length window is a point in time."""
    q = db.query(HDChangeFreeze).filter(HDChangeFreeze.tenant_id == tid, HDChangeFreeze.end_at > start)
    q = q.filter(HDChangeFreeze.start_at < end) if end > start else q.filter(HDChangeFreeze.start_at <= start)
    return q.order_by(HDChangeFreeze.start_at.asc()).first()


def check_freeze(db: Session, tid: int, change: HDTicket, start: Optional[datetime],
                 end: Optional[datetime]) -> None:
    """400 when the planned window overlaps a freeze, unless it's an emergency change.
    No window yet = nothing to check; a start or end alone counts as a point in time."""
    if (change.change_type or "").strip().lower() == "emergency":
        return
    start, end = _naive(start), _naive(end)
    if start is None and end is None:
        return
    start, end = start or end, end or start
    f = overlapping_freeze(db, tid, start, end)
    if f:
        raise HTTPException(
            status_code=400,
            detail=(f"This change's window overlaps the change freeze '{f.name}' "
                    f"({f.start_at:%d %b %Y %H:%M} – {f.end_at:%d %b %Y %H:%M} UTC). "
                    "Move the planned window, or raise it as an emergency change."))


def find_clashes(rows: Iterable[dict]) -> dict:
    """{change id: [ids it clashes with]} for rows of {id, start, end, state, keys}.
    Pure: O(n²) over one calendar range, which is small."""
    live = [r for r in rows if r["start"] and r["end"] and (r["state"] or "draft") not in NO_CLASH_STATES]
    out: dict = {}
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            if a["start"] < b["end"] and b["start"] < a["end"] and a["keys"] & b["keys"]:
                out.setdefault(a["id"], []).append(b["id"])
                out.setdefault(b["id"], []).append(a["id"])
    return out


def _freeze_row(f: HDChangeFreeze) -> dict:
    return {"id": f.id, "name": f.name, "start_at": iso(f.start_at), "end_at": iso(f.end_at), "reason": f.reason}


def calendar(db: Session, tid: int, start: Optional[datetime], end: Optional[datetime]) -> dict:
    start, end = _naive(start), _naive(end)
    q = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.process == "change",
                                  HDTicket.planned_start.isnot(None))
    if end:
        q = q.filter(HDTicket.planned_start < end)
    rows = [t for t in q.all() if not start or (t.planned_end or t.planned_start) >= start]
    impacted: dict = {}
    if rows:
        for link in (db.query(HDTicketCI)
                     .filter(HDTicketCI.tenant_id == tid, HDTicketCI.ticket_id.in_([t.id for t in rows])).all()):
            impacted.setdefault(link.ticket_id, set()).add(f"ci:{link.ci_id}")
    keyed, reach_keyed = [], []
    neighbours = ci_impact.graph(db, tid) if rows else None   # one memoised graph for every change's walk
    for t in rows:
        keys = set(impacted.get(t.id, set()))
        if t.ci_id:
            keys.add(f"ci:{t.ci_id}")
        if t.business_service_id:
            keys.add(f"bs:{t.business_service_id}")
        row = {"id": t.id, "start": t.planned_start, "end": t.planned_end or t.planned_start,
               "state": t.approval_state, "keys": keys}
        keyed.append(row)
        # r18: the change's impact set (downstream CIs + the services they serve) also clashes when shared
        ci_ids = [int(k[3:]) for k in keys if k.startswith("ci:")]
        down = ci_impact.impact_keys(db, tid, ci_impact.reach(db, tid, ci_ids, neighbours)) if ci_ids else set()
        reach_keyed.append({**row, "keys": keys | down})
    clashes = find_clashes(keyed)
    via_impact = {k: sorted(set(v) - set(clashes.get(k, []))) for k, v in find_clashes(reach_keyed).items()}
    via_impact = {k: v for k, v in via_impact.items() if v}
    for k, v in via_impact.items():
        clashes[k] = list(clashes.get(k, [])) + v
    fq = db.query(HDChangeFreeze).filter(HDChangeFreeze.tenant_id == tid)
    if start:
        fq = fq.filter(HDChangeFreeze.end_at > start)
    if end:
        fq = fq.filter(HDChangeFreeze.start_at < end)
    return {
        "changes": [{
            "name": str(t.id), "subject": t.subject, "approval_state": t.approval_state or "draft",
            "change_type": t.change_type, "change_risk": t.change_risk,
            "planned_start": iso(t.planned_start), "planned_end": iso(t.planned_end),
            "clashes_with": [str(x) for x in sorted(clashes.get(t.id, []))],
            # the subset of clashes_with that only share downstream impact (no CI or service in common)
            "impact_clashes_with": [str(x) for x in via_impact.get(t.id, [])],
        } for t in sorted(rows, key=lambda x: x.planned_start)],
        "freezes": [_freeze_row(f) for f in fq.order_by(HDChangeFreeze.start_at.asc()).all()],
        "releases": releases.calendar_rows(db, tid, start, end),  # night-e
    }


@router.get("/change-calendar")
def change_calendar(start: Optional[datetime] = None, end: Optional[datetime] = None,
                    db: Session = Depends(get_db), _: bool = Depends(require_processes_view)):
    return calendar(db, tenant_id(db), start, end)


# ─── freeze periods CRUD ─────────────────────────────────────────────────────
class FreezeIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    start_at: datetime
    end_at: datetime
    reason: Optional[str] = Field(None, max_length=500)


def _clean_freeze(body: FreezeIn) -> dict:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    start, end = _naive(body.start_at), _naive(body.end_at)
    if end <= start:
        raise HTTPException(status_code=400, detail="The freeze must end after it starts")
    return {"name": name, "start_at": start, "end_at": end, "reason": (body.reason or "").strip() or None}


def _get_freeze(db: Session, tid: int, fid: int) -> HDChangeFreeze:
    f = db.query(HDChangeFreeze).filter(HDChangeFreeze.id == fid, HDChangeFreeze.tenant_id == tid).first()
    if not f:
        raise HTTPException(status_code=404, detail="Freeze period not found")
    return f


@router.get("/change-freezes")
def list_freezes(db: Session = Depends(get_db), _: bool = Depends(require_freeze_view)):
    tid = tenant_id(db)
    rows = (db.query(HDChangeFreeze).filter(HDChangeFreeze.tenant_id == tid)
            .order_by(HDChangeFreeze.start_at.desc()).all())
    return {"freezes": [_freeze_row(f) for f in rows]}


@router.post("/change-freezes")
def create_freeze(body: FreezeIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    f = HDChangeFreeze(tenant_id=tid, **_clean_freeze(body))
    db.add(f)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="change_freeze.create", entity="change_freeze",
             entity_id=f.id, after=_freeze_row(f))
    db.commit()
    return {"ok": True, "id": f.id}


@router.put("/change-freezes/{fid}")
def update_freeze(fid: int, body: FreezeIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    f = _get_freeze(db, tid, fid)
    before = _freeze_row(f)
    for k, v in _clean_freeze(body).items():
        setattr(f, k, v)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="change_freeze.update", entity="change_freeze",
             entity_id=f.id, before=before, after=_freeze_row(f))
    db.commit()
    return {"ok": True}


@router.delete("/change-freezes/{fid}")
def delete_freeze(fid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                  _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    f = _get_freeze(db, tid, fid)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="change_freeze.delete", entity="change_freeze",
             entity_id=f.id, before=_freeze_row(f), after={})
    db.delete(f)
    db.commit()
    return {"ok": True}
