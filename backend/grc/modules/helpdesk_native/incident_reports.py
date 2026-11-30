"""Reports → Incident reports (SBP) (rd-rca-kb, owner decision C: "reporting belongs in the Reports module").

The incident report itself is unchanged (``rca/incident_report`` and its routes under
/helpdesk/tickets/{name}/rca/report/*: generate, complete, second-manager approval, export). This module only
lists the reports across tickets and offers the tickets one may be written for:

  GET /helpdesk/incident-reports            every ticket's latest report version (newest change first)
  GET /helpdesk/incident-reports/eligible   incidents a new report may be written for: EVERY incident (owner,
                                            30 Nov), each tagged with why it stands out (major, P1/P2, its own
                                            or its linked problem's root cause analysis, root_cause.py)

Both need helpdesk:reports:view (the Reports module) and helpdesk:tickets:view (the reports hold ticket data,
and the per-ticket report routes need it too).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import Session

from ...models import HDRcaAnalysis, HDRcaIncidentReport, HDTicket, get_db
from .common import iso, require_tenant_permission, require_view, tenant_id
from .relations import _linked_ids
from .rca.incident_report import templates
from .root_cause import is_p1_p2

router = APIRouter(prefix="/helpdesk/incident-reports", tags=["Help Desk incident reports (native)"])
require_reports = require_tenant_permission("helpdesk:reports:view")

MAX_LISTED = 500
MAX_PICK = 50
MAX_SCANNED = 1000


def _template_name(key: Optional[str]) -> Optional[str]:
    t = templates.TEMPLATES.get(key or "")
    return t.name if t else key


def _ticket_ref(t: Optional[HDTicket]) -> Optional[dict]:
    if t is None:
        return None
    return {"name": str(t.id), "subject": t.subject, "process": t.process or "incident", "is_major": bool(t.is_major),
            "priority": t.priority.name if t.priority else None, "status": t.status.label_agent if t.status else None}


def list_reports(db: Session, tid) -> dict:
    rows = (db.query(HDRcaIncidentReport).filter(HDRcaIncidentReport.tenant_id == tid)
            .order_by(HDRcaIncidentReport.incident_id, HDRcaIncidentReport.version.desc()).all())
    latest: dict = {}
    counts: dict = {}
    for r in rows:
        latest.setdefault(r.incident_id, r)
        counts[r.incident_id] = counts.get(r.incident_id, 0) + 1
    tix = {t.id: t for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(list(latest)))} \
        if latest else {}
    items = [{"ticket": _ticket_ref(tix.get(r.incident_id)), "version": r.version, "versions": counts[r.incident_id],
              "template": r.template, "template_name": _template_name(r.template), "stage": r.stage,
              "status": r.status, "author": r.created_by, "approved_by": r.approved_by,
              "updated": iso(r.updated_at or r.created_at)}
             for r in latest.values() if r.incident_id in tix]
    items.sort(key=lambda i: i["updated"] or "", reverse=True)
    return {"items": items[:MAX_LISTED], "total": len(items)}


def _analysed(db: Session, tid) -> set:
    return {i for (i,) in db.query(HDRcaAnalysis.incident_id)
            .filter(HDRcaAnalysis.tenant_id == tid, HDRcaAnalysis.status == "done").distinct()}


def eligible(db: Session, tid, q: str = "") -> dict:
    """Every incident (a report may be written for any), each with why it stands out: major, P1/P2, its RCA or
    its problem's; a plain incident says "Incident"."""
    query = db.query(HDTicket).filter(HDTicket.tenant_id == tid,
                                      or_(HDTicket.process.is_(None), HDTicket.process == "incident"),
                                      or_(HDTicket.is_merged.is_(None), HDTicket.is_merged.is_(False)))
    term = (q or "").strip()
    if term:
        query = query.filter(or_(func.lower(HDTicket.subject).contains(term.lower()),
                                 cast(HDTicket.id, String) == term.lstrip("#")))
    incidents = query.order_by(HDTicket.id.desc()).limit(MAX_SCANNED).all()
    analysed = _analysed(db, tid)
    via: dict = {}  # incident id -> the analysed problem that covers it
    for p in (db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.process == "problem",
                                        HDTicket.linked_incident_ids.isnot(None)).order_by(HDTicket.id.desc())):
        if p.id in analysed:
            for i in _linked_ids(p.linked_incident_ids):
                via.setdefault(i, p.id)
    reported = {i for (i,) in db.query(HDRcaIncidentReport.incident_id)
                .filter(HDRcaIncidentReport.tenant_id == tid).distinct()}
    out = []
    for t in incidents:
        why = ("Major incident" if t.is_major else
               f"{t.priority.name}" if is_p1_p2(t) else
               "Has a root cause analysis" if t.id in analysed else
               f"Root cause analysis on problem #{via[t.id]}" if t.id in via else "Incident")
        out.append({**_ticket_ref(t), "why": why, "has_report": t.id in reported})
        if len(out) >= MAX_PICK:
            break
    return {"items": out}


@router.get("", description="Every ticket's latest incident report version, newest change first")
def r_list(db: Session = Depends(get_db), _r: bool = Depends(require_reports), _v: bool = Depends(require_view)):
    return list_reports(db, tenant_id(db))


@router.get("/eligible", description="Incidents a new incident report may be written for")
def r_eligible(q: str = Query("", max_length=200), db: Session = Depends(get_db),
               _r: bool = Depends(require_reports), _v: bool = Depends(require_view)):
    return eligible(db, tenant_id(db), q)
