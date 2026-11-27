"""Visual workflow designer backend (RFP: workflow management).

One process's lifecycle as a graph: its statuses (HDTicketStatus) are the nodes
and its state-machine rows (HDStateTransition, enforced by
tickets.transition_allowed) are the arrows. No new model — it reads and writes
exactly the tables governance_admin / masters manage.

GET  /helpdesk/admin/governance/workflows/{process}   the graph + its problems
PUT  /helpdesk/admin/governance/workflows/{process}   save the whole edited graph

The save is ONE transaction: apply the draft, flush, validate the resulting
graph, then commit — or roll back and return the problems. Applying it as a
string of separate create/delete calls could leave a half-edited state machine
enforced on live tickets. `?dry_run=true` validates without saving.

Validation (all must hold to save):
  * the process has an entry status (tickets._default_open_status);
  * every status is reachable from the entry (no orphans);
  * every non-Resolved-category status has a path to a Resolved/Closed status;
  * a status still used by tickets (or an SLA / HD Settings default) can't be deleted;
  * labels are unique (tenant-wide, case-insensitive), plus the masters guards
    (e.g. the 'Closed' status can't be renamed).
"""
from __future__ import annotations

from collections import deque
from typing import Dict, List, Literal, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDRoleMap, HDServiceLevelAgreement, HDSettings, HDStateTransition, HDTicket,
    HDTicketStatus, get_db,
)
from ...routers.auth_router import require_auth
from . import tickets
from .audit import hd_audit
from .common import require_settings_manage, require_settings_view, tenant_id
from .governance_admin import _check_process
from .masters import _validate_status_update

router = APIRouter(prefix="/helpdesk/admin/governance/workflows", tags=["Help Desk Workflow Designer"])

GUARD_RE = r"^[A-Za-z0-9_ .-]{1,40}$"  # loose enough to round-trip workbook / governance-typed values
ROLE_RE = r"^[A-Za-z0-9_ .-]{1,60}$"
_SLA_FIELDS = ("default_ticket_status_id", "ticket_reopen_status_id")
_SETTINGS_FIELDS = ("default_ticket_status_id", "ticket_reopen_status_id", "update_status_to_id",
                    "auto_close_status_id", "send_email_feedback_on_status_id")


class StatusNode(BaseModel):
    key: str = Field(..., min_length=1, max_length=40)       # str(id) for existing, any temp key for new
    id: Optional[int] = None
    label: str = Field(..., min_length=1, max_length=140)
    category: Literal["Open", "Paused", "Resolved"]
    order: int = Field(0, ge=0, le=10000)


class TransitionEdge(BaseModel):
    from_key: str = Field(..., max_length=40)
    to_key: str = Field(..., max_length=40)
    guard: Optional[str] = Field(None, pattern=GUARD_RE)
    required_role: Optional[str] = Field(None, pattern=ROLE_RE)


class WorkflowPut(BaseModel):
    statuses: List[StatusNode] = Field(..., max_length=100)
    transitions: List[TransitionEdge] = Field(..., max_length=500)


# ─── reading the graph ───────────────────────────────────────────────────────
def _transitions(db: Session, tid: int, process: str) -> List[HDStateTransition]:
    return (db.query(HDStateTransition)
            .filter(HDStateTransition.tenant_id == tid, HDStateTransition.process == process)
            .order_by(HDStateTransition.id.asc()).all())


def _nodes(db: Session, tid: int, process: str) -> List[HDTicketStatus]:
    """This process's own statuses + any status its transitions use (shared ones
    like 'New'/'Closed') + its entry status."""
    used: Set[int] = set()
    for t in _transitions(db, tid, process):
        used |= {t.from_status_id, t.to_status_id}
    rows = (db.query(HDTicketStatus)
            .filter(HDTicketStatus.tenant_id == tid,
                    or_(HDTicketStatus.process == process, HDTicketStatus.id.in_(list(used) or [-1])))
            .all())
    entry = tickets._default_open_status(db, tid, process)
    if entry is not None and entry.id not in {r.id for r in rows}:
        rows.append(entry)
    return sorted(rows, key=lambda s: (s.order if s.order is not None else 9999, s.id))


def _reach(start: Set[int], adj: Dict[int, Set[int]]) -> Set[int]:
    seen, q = set(start), deque(start)
    while q:
        for n in adj.get(q.popleft(), ()):
            if n not in seen:
                seen.add(n)
                q.append(n)
    return seen


def graph_problems(db: Session, tid: int, process: str) -> List[str]:
    nodes = {s.id: s for s in _nodes(db, tid, process)}
    entry = tickets._default_open_status(db, tid, process)
    if entry is None:
        return ["This process has no entry status: add an enabled status in the Open category."]
    fwd: Dict[int, Set[int]] = {}
    back: Dict[int, Set[int]] = {}
    for t in _transitions(db, tid, process):
        fwd.setdefault(t.from_status_id, set()).add(t.to_status_id)
        back.setdefault(t.to_status_id, set()).add(t.from_status_id)
    problems: List[str] = []
    resolved = {i for i, s in nodes.items() if s.category == "Resolved"}
    if not resolved:
        problems.append("Add at least one status in the Resolved category (Resolved / Closed).")
    reachable = _reach({entry.id}, fwd)
    can_finish = _reach(resolved, back)
    for i, s in nodes.items():
        if i not in reachable:
            problems.append(f"'{s.label_agent}' can't be reached from the entry status '{entry.label_agent}'.")
        elif s.category != "Resolved" and resolved and i not in can_finish:
            problems.append(f"'{s.label_agent}' has no path to a Resolved or Closed status.")
    return problems


def _ticket_counts(db: Session, tid: int, ids) -> Dict[int, int]:
    if not ids:
        return {}
    return dict(db.query(HDTicket.status_id, func.count(HDTicket.id))
                .filter(HDTicket.tenant_id == tid, HDTicket.status_id.in_(list(ids)))
                .group_by(HDTicket.status_id).all())


def get_workflow(db: Session, tid: int, process: str) -> dict:
    process = _check_process(process)
    nodes = _nodes(db, tid, process)
    counts = _ticket_counts(db, tid, [s.id for s in nodes])
    entry = tickets._default_open_status(db, tid, process)
    trs = _transitions(db, tid, process)
    guards = sorted({"approved"} | {t.guard for t in db.query(HDStateTransition.guard)
                                    .filter(HDStateTransition.tenant_id == tid,
                                            HDStateTransition.guard.isnot(None)).distinct()})
    roles = [{"code": r.code, "name": r.name} for r in
             db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).order_by(HDRoleMap.code.asc()).all()]
    return {
        "process": process,
        "entry_status_id": entry.id if entry else None,
        "enforced": bool(trs),
        "statuses": [{
            "id": s.id, "label": s.label_agent, "category": s.category, "order": s.order or 0,
            "process": s.process, "enabled": s.enabled is not False, "is_terminal": bool(s.is_terminal),
            "ticket_count": counts.get(s.id, 0),
        } for s in nodes],
        "transitions": [{"id": t.id, "from_status_id": t.from_status_id, "to_status_id": t.to_status_id,
                         "guard": t.guard, "required_role": t.required_role} for t in trs],
        "guards": guards,
        "roles": roles,
        "problems": graph_problems(db, tid, process),
    }


# ─── saving the graph ────────────────────────────────────────────────────────
def _delete_blocker(db: Session, tid: int, process: str, s: HDTicketStatus) -> Optional[str]:
    n = db.query(func.count(HDTicket.id)).filter(HDTicket.tenant_id == tid, HDTicket.status_id == s.id).scalar()
    if n:
        return f"'{s.label_agent}' is used by {n} ticket(s) and can't be deleted."
    if db.query(HDStateTransition.id).filter(
            HDStateTransition.tenant_id == tid, HDStateTransition.process != process,
            or_(HDStateTransition.from_status_id == s.id, HDStateTransition.to_status_id == s.id)).first():
        return f"'{s.label_agent}' is used by another process's workflow and can't be deleted."
    for model, fields in ((HDServiceLevelAgreement, _SLA_FIELDS), (HDSettings, _SETTINGS_FIELDS)):
        if db.query(model.id).filter(model.tenant_id == tid,
                                     or_(*[getattr(model, f) == s.id for f in fields])).first():
            return f"'{s.label_agent}' is a default status in an SLA or Help Desk settings and can't be deleted."
    return None


def _apply_statuses(db: Session, tid: int, process: str, body: WorkflowPut,
                    problems: List[str]) -> Dict[str, HDTicketStatus]:
    current = {s.id: s for s in _nodes(db, tid, process)}
    by_key: Dict[str, HDTicketStatus] = {}
    keys = [n.key for n in body.statuses]
    if len(set(keys)) != len(keys):
        raise HTTPException(status_code=400, detail="duplicate status key")
    labels = [n.label.strip().lower() for n in body.statuses]
    if len(set(labels)) != len(labels):
        problems.append("Two statuses have the same name.")
    keep_ids = {n.id for n in body.statuses if n.id is not None}
    clash = (db.query(HDTicketStatus.label_agent)
             .filter(HDTicketStatus.tenant_id == tid, func.lower(HDTicketStatus.label_agent).in_(labels),
                     HDTicketStatus.id.notin_(list(keep_ids) or [-1])).all())
    for (lbl,) in clash:
        problems.append(f"A status named '{lbl}' already exists (statuses are shared across processes).")
    # deletions first, so a freed label can't block a rename
    for sid, s in current.items():
        if sid in keep_ids or s.process != process:
            continue  # a shared/legacy status just leaves this flow when its arrows go
        blocker = _delete_blocker(db, tid, process, s)
        if blocker:
            problems.append(blocker)
            continue
        db.query(HDStateTransition).filter(
            HDStateTransition.tenant_id == tid, HDStateTransition.process == process,
            or_(HDStateTransition.from_status_id == sid, HDStateTransition.to_status_id == sid),
        ).delete(synchronize_session=False)
        db.delete(s)
    db.flush()
    for n in body.statuses:
        label = n.label.strip()
        if n.id is None:
            s = HDTicketStatus(tenant_id=tid, label_agent=label, category=n.category, order=n.order,
                               sort_order=n.order, enabled=True, process=process)
            db.add(s)
        else:
            s = (db.query(HDTicketStatus)
                 .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.id == n.id).first())
            if s is None:
                raise HTTPException(status_code=400, detail=f"status {n.id} does not exist")
            data = {k: v for k, v in (("label_agent", label), ("category", n.category), ("order", n.order))
                    if getattr(s, k) != v}
            try:
                if data:
                    _validate_status_update(db, tid, s, data)
            except HTTPException as exc:
                problems.append(f"'{s.label_agent}': {exc.detail}")  # any problem rolls the save back
            else:
                for k, v in data.items():
                    setattr(s, k, v)
        by_key[n.key] = s
    db.flush()
    return by_key


def _apply_transitions(db: Session, tid: int, process: str, body: WorkflowPut,
                       by_key: Dict[str, HDTicketStatus], problems: List[str]) -> None:
    want: Dict[tuple, tuple] = {}
    for e in body.transitions:
        a, b = by_key.get(e.from_key), by_key.get(e.to_key)
        if a is None or b is None:
            raise HTTPException(status_code=400, detail="a transition points at an unknown status")
        if a.id == b.id:
            problems.append(f"'{a.label_agent}' can't transition to itself.")
            continue
        want[(a.id, b.id)] = (e.guard or None, e.required_role or None)
    for t in _transitions(db, tid, process):
        spec = want.pop((t.from_status_id, t.to_status_id), None)
        if spec is None:
            db.delete(t)
        else:
            t.guard, t.required_role = spec
    for (a, b), (guard, role) in want.items():
        db.add(HDStateTransition(tenant_id=tid, process=process, from_status_id=a, to_status_id=b,
                                 guard=guard, required_role=role))
    db.flush()


def _snapshot(db: Session, tid: int, process: str) -> dict:
    return {"status_ids": sorted(s.id for s in _nodes(db, tid, process)),
            "transitions": sorted(f"{t.from_status_id}->{t.to_status_id}:{t.guard or ''}:{t.required_role or ''}"
                                  for t in _transitions(db, tid, process))}


def save_workflow(db: Session, tid: int, process: str, body: WorkflowPut, *,
                  dry_run: bool = False, actor_email: Optional[str] = None) -> dict:
    process = _check_process(process)
    before = _snapshot(db, tid, process)
    problems: List[str] = []
    try:
        by_key = _apply_statuses(db, tid, process, body, problems)
        _apply_transitions(db, tid, process, body, by_key, problems)
        problems += graph_problems(db, tid, process)
        entry = tickets._default_open_status(db, tid, process)
        entry_key = next((k for k, s in by_key.items() if entry is not None and s.id == entry.id), None)
    except IntegrityError:
        db.rollback()
        return {"ok": False, "saved": False, "problems": ["The database refused the change (a duplicate name, or a status still referenced elsewhere)."],
                "entry_key": None}
    except Exception:
        db.rollback()
        raise
    if problems or dry_run:
        db.rollback()
        return {"ok": not problems, "saved": False, "problems": problems, "entry_key": entry_key}
    hd_audit(db, tenant_id=tid, actor_email=actor_email, action="workflow.save", entity="workflow",
             entity_id=process, before=before, after=_snapshot(db, tid, process))
    db.commit()
    return {"ok": True, "saved": True, "problems": [], "workflow": get_workflow(db, tid, process)}


@router.get("/{process}")
def r_get_workflow(process: str, db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return get_workflow(db, tenant_id(db), process)


@router.put("/{process}")
def r_save_workflow(process: str, body: WorkflowPut, dry_run: bool = Query(False),
                    db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    return save_workflow(db, tenant_id(db), process, body, dry_run=dry_run, actor_email=user.email)
