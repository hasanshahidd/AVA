"""Where root cause analysis lives per ITIL process (rd-rca-kb, owner decision A).

The RCA itself is unchanged (``rca/``): it runs on a Problem and on every incident ("own"; owner 30 Nov: the full
RCA on the incident itself). A failed change reaches it through a Problem ("problem"): "Find root cause" raises a Problem from the ticket
(or links the ticket to an open one the agent picks or the system suggests), and runs the RCA on that Problem.
One Problem's RCA covers all its linked tickets; the incident report of a linked incident is written from it
(``rca/incident_report/facts.py``).

Rules (``rules``; mirrored for the page in ``helpdesk/tickets/[name]/_rca_rules.ts``):
  * Problem, incident (any priority, major or not): their own RCA (Analyse -> Approve).
  * Incident, optional third step: "Track as a problem" (find-root-cause) raises or links a Problem pre-filled
    from the incident's approved RCA, for a recurring issue; ``find`` says whether that may run now.
  * Change: only one that failed or was rolled back (the post-implementation review's outcome).
  * Service request (and any other process): no RCA at all; convert it first.
  * A closed or cancelled ticket can only view an existing RCA, never start one.

Routes: GET  /helpdesk/tickets/{name}/root-cause       (tickets:view)  the rules, the linked problem's RCA,
                                                                         and open problems to pick from;
        POST /helpdesk/tickets/{name}/find-root-cause  (tickets:edit + processes:manage, audited).
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDTicket, get_db
from . import convert, tickets
from .audit import hd_audit
from .common import current_user_email, iso, require_edit, require_processes_manage, require_view, tenant_id
from .escalation_cluster import ANCHORS
from .relations import _linked_ids, stamp
from .sla_state import UNRESOLVED_ENDS
from .sla_unify import code_for

router = APIRouter(prefix="/helpdesk", tags=["Help Desk root cause (native)"])

FAILED_CHANGE = ("failed", "rolled_back")
ENDED = frozenset({"closed", *UNRESOLVED_ENDS})
MAX_CANDIDATES = 50

WHY_REQUEST = "A service request has no root cause analysis. Convert it to an incident or a problem first."
WHY_CHANGE = ("Only a change that failed or was rolled back gets a root cause analysis: record that outcome in "
              "its post-implementation review.")
WHY_ENDED = "This ticket is closed or cancelled: you can view an existing root cause analysis, not start one."
WHY_LINKED = "This ticket is linked to a problem already: that problem's root cause analysis covers it."


# ─── pure rules (unit-tested) ────────────────────────────────────────────────
def _label(ticket) -> str:
    status = getattr(ticket, "status", None)
    label = getattr(status, "label_agent", None) if status is not None and not isinstance(status, str) else status
    return (label or "").strip().lower()


def is_ended(ticket) -> bool:
    """Closed or cancelled / rejected: the work is over (a resolved ticket may still look for its cause)."""
    return _label(ticket) in ENDED


def is_p1_p2(ticket) -> bool:
    priority = getattr(ticket, "priority", None)
    if priority is None:
        return False
    if isinstance(priority, str):
        return code_for(priority) in ("P1", "P2")
    return (priority.code or code_for(priority.name) or code_for(priority.level)) in ("P1", "P2")


def pir_outcome(ticket) -> Optional[str]:
    raw = getattr(ticket, "pir", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw.get("outcome") if isinstance(raw, dict) else None


def rules(ticket, linked: bool) -> dict:
    """What RCA this ticket gets. mode: own | problem | none; tab: the RCA tab shows; find: "Find root cause"
    may run now (``why`` says why not)."""
    process = (ticket.process or "incident").lower()
    if process == "problem":
        return {"mode": "own", "tab": True, "find": False, "why": None}
    if process == "incident":  # its own RCA; find = "Track as a problem" may run now
        why = WHY_ENDED if is_ended(ticket) else WHY_LINKED if linked else None
        return {"mode": "own", "tab": True, "find": why is None, "why": why}
    if process not in ("incident", "change"):
        return {"mode": "none", "tab": False, "find": False, "why": WHY_REQUEST}
    eligible = process == "incident" or pir_outcome(ticket) in FAILED_CHANGE
    tab = linked or eligible  # every incident; a change only once failed or rolled back
    why = (WHY_CHANGE if not eligible else WHY_ENDED if is_ended(ticket) else WHY_LINKED if linked else None)
    return {"mode": "problem", "tab": tab, "find": why is None, "why": why}


# ─── reads ───────────────────────────────────────────────────────────────────
def _open(t: HDTicket) -> bool:
    return t.status_category != tickets.RESOLVED and not is_ended(t)


def linked_problems(db: Session, tid, ticket_id: int) -> list:
    """Problems whose linked tickets include this one: open ones first, then newest first."""
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.process == "problem", HDTicket.linked_incident_ids.isnot(None))
            .order_by(HDTicket.id.desc()).all())
    found = [p for p in rows if int(ticket_id) in _linked_ids(p.linked_incident_ids)]
    return sorted(found, key=lambda p: not _open(p))


def _similar(ticket: HDTicket, other: HDTicket) -> bool:
    """The cluster rule's "similar" (escalation_cluster): same incident category and the same CI, service or
    location."""
    return bool(ticket.incident_category_id and ticket.incident_category_id == other.incident_category_id
                and any(getattr(ticket, f, None) and getattr(ticket, f) == getattr(other, f, None) for f in ANCHORS))


def candidates(db: Session, tid, ticket: HDTicket) -> list:
    """Open problems the agent may link to, the suggested ones (they hold similar incidents, or share the CI or
    service) first."""
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.process == "problem",
                    or_(HDTicket.status_category.is_(None), HDTicket.status_category != tickets.RESOLVED))
            .order_by(HDTicket.id.desc()).limit(MAX_CANDIDATES).all())
    rows = [p for p in rows if _open(p)]
    members = {i for p in rows for i in _linked_ids(p.linked_incident_ids)}
    by_id = {t.id: t for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(list(members)))} \
        if members else {}
    out = []
    for p in rows:
        similar = [i for i in _linked_ids(p.linked_incident_ids) if i in by_id and _similar(ticket, by_id[i])]
        reason = (f"Holds {len(similar)} similar incident{'' if len(similar) == 1 else 's'} (same category and the "
                  "same CI, service or location)" if similar else
                  "Same configuration item" if ticket.ci_id and p.ci_id == ticket.ci_id else
                  "Same business service" if ticket.business_service_id
                  and p.business_service_id == ticket.business_service_id else None)
        out.append({"name": str(p.id), "subject": p.subject, "status": p.status.label_agent if p.status else None,
                    "suggested": reason is not None, "reason": reason,
                    "linked": len(_linked_ids(p.linked_incident_ids))})
    return sorted(out, key=lambda c: not c["suggested"])


def _analysis(db: Session, tid, problem: HDTicket) -> Optional[dict]:
    from .rca import service
    from .rca.rca import analysis as rca_analysis
    with service.bound(db):
        a = rca_analysis.latest_analysis(tid, problem.id)
        if a is None:
            return None
        report = a.report if isinstance(a.report, dict) else {}
        cause = report.get("probable_cause") if isinstance(report.get("probable_cause"), dict) else {}
        status = "failed" if a.status == "running" and rca_analysis.is_interrupted(a) else a.status
        return {"status": status, "title": report.get("title"), "summary": report.get("summary"),
                "cause": cause.get("statement"), "confidence": cause.get("confidence"),
                "finished_at": iso(a.finished_at), "approved_by": a.approved_by, "approved_at": iso(a.approved_at),
                "approved_root_cause": a.approved_root_cause, "error": a.error}


def root_cause(db: Session, tid, ticket: HDTicket) -> dict:
    problems = linked_problems(db, tid, ticket.id) if (ticket.process or "incident") != "problem" else []
    r = rules(ticket, bool(problems))
    out = {"rules": r, "problem": None,
           "problems": [{"name": str(p.id), "subject": p.subject} for p in problems],
           "candidates": candidates(db, tid, ticket) if r["find"] else []}
    if problems:  # an incident's linked problem (and its analysis) shows next to its own RCA
        p = problems[0]
        out["problem"] = {"name": str(p.id), "subject": p.subject, "status": p.status.label_agent if p.status else None,
                          "root_cause": p.root_cause, "known_error": bool(p.known_error), "workaround": p.workaround,
                          "linked": len(_linked_ids(p.linked_incident_ids)), "analysis": _analysis(db, tid, p)}
    return out


# ─── find root cause ─────────────────────────────────────────────────────────
def _new_problem(db: Session, tid, src: HDTicket, actor: str) -> HDTicket:
    """A Problem raised from the ticket, pre-filled and linked as convert does (a change may raise one too)."""
    if (src.process or "incident") == "change":
        payload = {f: getattr(src, f) for f in convert._COPIED if getattr(src, f, None) not in (None, "")}
        payload.update(process="problem", linked_incident_ids=[src.id],
                       subject=f"Failed change: {src.subject or src.id}"[:140])
    else:
        payload = convert.convert_payload(src, "problem")
    if not (payload.get("impact") and payload.get("urgency")):
        iu = convert._impact_urgency_for(db, tid, payload.get("priority_id"))
        if iu:
            payload["impact"], payload["urgency"] = iu
    category = convert._mapped_category(db, tid, src, "problem")
    if category:
        payload["problem_category_id"] = category
    made = tickets.create_ticket(db, tid, payload, raised_by=actor)
    if not made.get("ok"):
        raise HTTPException(status_code=400, detail=made.get("error") or "The problem could not be created.")
    return tickets._get_ticket(db, tid, str(made["name"]))


def _link(db: Session, tid, problem: HDTicket, src: HDTicket, actor: Optional[str] = None) -> None:
    ids = _linked_ids(problem.linked_incident_ids)
    if src.id not in ids:
        done = tickets.update_ticket(db, tid, problem.id, {"linked_incident_ids": [*ids, src.id]})
        if not done.get("ok"):
            raise HTTPException(status_code=400, detail=done.get("error") or "The ticket could not be linked.")
        tickets._emit("problem_incident_linked", db, tid, problem)
        stamp(db, tid, problem.id, [src.id], actor)  # r14 G2: who linked it (after the hooks: a failed hook rolls back)


def _start_rca(db: Session, tid, problem: HDTicket, actor: str) -> tuple[bool, Optional[str]]:
    from .rca import service
    from .rca.compat.models import IncidentAnalysisTrigger
    from .rca.rca import analysis as rca_analysis
    from .rca.rca.report import ai_configured
    with service.bound(db):
        if not ai_configured(tid):
            return False, "AI is not configured, so the analysis did not start: an administrator connects it first."
        try:
            rca_analysis.start_analysis(tid, problem.id, IncidentAnalysisTrigger.MANUAL, requested_by=actor)
        except rca_analysis.AnalysisInProgress:
            return True, "The problem's analysis is already running."
    return True, None


def find_root_cause(db: Session, tid, name: str, problem_name: Optional[str], actor: str) -> dict:
    src = tickets._get_ticket(db, tid, name)
    if src is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    r = rules(src, bool(linked_problems(db, tid, src.id)))
    incident = (src.process or "incident") == "incident"
    if r["mode"] == "own" and not incident:
        raise HTTPException(status_code=400, detail="This ticket runs its own root cause analysis: use Run RCA.")
    if not r["find"]:
        raise HTTPException(status_code=400, detail=r["why"])
    created = problem_name is None
    if created:
        problem = _new_problem(db, tid, src, actor)
    else:
        problem = tickets._get_ticket(db, tid, problem_name)
        if problem is None or (problem.process or "") != "problem":
            raise HTTPException(status_code=404, detail="That problem was not found.")
        if not _open(problem):
            raise HTTPException(status_code=400, detail="That problem is resolved or closed: pick an open one or raise a new one.")
        _link(db, tid, problem, src, actor)
    # an incident tracked as a problem after its own RCA was approved: the problem starts from that RCA
    prefilled = _prefill_from_rca(db, tid, problem, src) if incident else []
    started, note = (False, None) if prefilled else _start_rca(db, tid, problem, actor)
    tickets._activity(db, tid, src, f"linked to problem #{problem.id} to find the root cause")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="rca.find_root_cause", entity="ticket", entity_id=src.id,
             after={"problem": problem.id, "created": created, "rca_started": started, "prefilled": prefilled})
    db.commit()  # the request session rolls back at its end: the activity and audit rows must be committed
    return {"ok": True, "problem": str(problem.id), "created": created, "rca_started": started, "note": note,
            "prefilled": prefilled}


def _prefill_from_rca(db: Session, tid, problem: HDTicket, src: HDTicket) -> list:
    """The incident's approved RCA root cause goes into the problem record's empty root cause (never over text).
    Returns the fields written; [] when the incident has no approved RCA (the problem then runs its own)."""
    from ...models import HDRcaAnalysis
    run = (db.query(HDRcaAnalysis).filter(HDRcaAnalysis.tenant_id == tid, HDRcaAnalysis.incident_id == src.id,
                                         HDRcaAnalysis.approved_root_cause.isnot(None))
           .order_by(HDRcaAnalysis.approved_at.desc()).first())
    if run is None or (problem.root_cause or "").strip():
        return []
    done = tickets.update_ticket(db, tid, problem.id, {"root_cause": run.approved_root_cause})
    return ["root_cause"] if done.get("ok") else []


class FindIn(BaseModel):
    problem: Optional[str] = Field(None, max_length=20, pattern=r"^\d+$")  # an open problem to link to; none = raise one


@router.get("/tickets/{name}/root-cause", description="Where this ticket's root cause analysis lives, and its state")
def r_root_cause(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return root_cause(db, tid, ticket)


@router.post("/tickets/{name}/find-root-cause",
             description="Raise a problem from this ticket (or link it to an open one) and run the RCA on it")
def r_find_root_cause(name: str, body: FindIn, db: Session = Depends(get_db), _e: bool = Depends(require_edit),
                      _m: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    return find_root_cause(db, tenant_id(db), name, body.problem, actor)
