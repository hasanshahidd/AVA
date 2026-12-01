"""Same-cause linking (r16, owner: "when the root cause is known, the AI should suggest linking the other tickets
with the same cause"). Pure code, no LLM: open incidents that likely share this ticket's cause, ranked, with the
reasons, and one POST that links the ones the agent ticks through the existing links (a problem's
linked_incident_ids, raised by the convert path when the incident has no open problem yet).

Signals, strongest first: the same CVE or vulnerability finding (VulnTicketLink via itsm_service, or a CVE id in the
text), the same affected CI or host, text similar to the approved root cause and subject (the RCA memory's TF-IDF
similarity), and the same category (a weak signal: it only ranks, and is never ticked by default on its own).

Routes: GET  /helpdesk/tickets/{name}/same-cause       (tickets:view)
        POST /helpdesk/tickets/{name}/same-cause/link  (tickets:edit + processes:manage, audited)
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDConfigurationItem, HDIncidentCategory, HDRcaAnalysis, HDTicket, get_db
from . import convert, tickets
from .audit import hd_audit
from .common import current_user_email, require_edit, require_processes_manage, require_view, tenant_id
from .problem import _log_link
from .rca.memory import similarity
from .relations import _linked_ids, stamp
from .root_cause import _open, _prefill_from_rca, is_ended, linked_problems

router = APIRouter(prefix="/helpdesk", tags=["Help Desk same-cause linking (native)"])

MAX_ITEMS = 10
POOL = 500           # newest open incidents scanned
MIN_TEXT = 0.2       # TF-IDF cosine at or above this reads as "Similar description"
WEIGHT = {"cve": 4.0, "finding": 4.0, "ci": 3.0, "host": 3.0, "text": 2.0, "category": 1.0}
_CVE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.I)
_TAG = re.compile(r"<[^>]+>")


def _plain(*parts) -> str:
    return " ".join(_TAG.sub(" ", p or "") for p in parts)


def _vulns(db: Session, tid, ids: list) -> dict:
    """{ticket id: (vulnerability id, CVE, host)} for tickets raised from a finding; {} when the link tables are
    absent (non-fatal, as the ticket list's origin labelling)."""
    from ...services import itsm_service
    origins = itsm_service.native_ticket_origins(db, tid, ids)
    if not origins:
        return {}
    from ...models import Vulnerability
    rows = {v.id: v for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == tid,
                                                            Vulnerability.id.in_(set(origins.values())))}
    out = {}
    for ext, vid in origins.items():
        v = rows.get(vid)
        if ext.isdigit():
            out[int(ext)] = (vid, ((v.cve_id or "").upper() or None) if v else None, (v.affected_host or None) if v else None)
    return out


def _approved_cause(db: Session, tid, ticket_id: int) -> str:
    row = (db.query(HDRcaAnalysis.approved_root_cause)
           .filter(HDRcaAnalysis.tenant_id == tid, HDRcaAnalysis.incident_id == ticket_id,
                   HDRcaAnalysis.approved_root_cause.isnot(None))
           .order_by(HDRcaAnalysis.approved_at.desc()).first())
    return row[0] if row else ""


def _taken(db: Session, tid) -> set:
    """Every incident already under a problem: it is tracked, so it is never suggested again."""
    rows = db.query(HDTicket.linked_incident_ids).filter(
        HDTicket.tenant_id == tid, HDTicket.process == "problem", HDTicket.linked_incident_ids.isnot(None))
    return {i for (raw,) in rows for i in _linked_ids(raw)}


def _pool(db: Session, tid, exclude: set) -> list:
    """Open incidents (not resolved, closed, cancelled or merged), newest first, minus `exclude`."""
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.process == "incident",
                    or_(HDTicket.is_merged.is_(None), HDTicket.is_merged.is_(False)),
                    HDTicket.cancelled_on.is_(None),
                    or_(HDTicket.status_category.is_(None), HDTicket.status_category != tickets.RESOLVED))
            .order_by(HDTicket.id.desc()).limit(POOL).all())
    return [t for t in rows if t.id not in exclude and not is_ended(t)]


def _anchor(db: Session, tid, ticket: HDTicket) -> tuple[list, list]:
    """(the tickets whose signals count, ids that can't be suggested): a problem counts with its linked incidents."""
    if (ticket.process or "incident") == "problem":
        ids = _linked_ids(ticket.linked_incident_ids)
        members = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(ids)).all() if ids else []
        return [ticket, *members], [ticket.id, *ids]
    return [ticket], [ticket.id]


def _names(db: Session, model, ids: set) -> dict:
    return {r.id: r.name for r in db.query(model.id, model.name).filter(model.id.in_(ids))} if ids else {}


def find(db: Session, tid, ticket: HDTicket) -> list:
    """Ranked open incidents that likely share this ticket's cause, each with its reasons; at most MAX_ITEMS."""
    if (ticket.process or "incident") not in ("incident", "problem"):
        return []
    anchors, own = _anchor(db, tid, ticket)
    pool = _pool(db, tid, set(own) | _taken(db, tid))
    if not pool:
        return []
    vulns = _vulns(db, tid, [t.id for t in anchors + pool])
    text_of = lambda t: _plain(t.subject, t.description)  # noqa: E731
    a_text = _plain(_approved_cause(db, tid, ticket.id), ticket.root_cause, ticket.subject, ticket.description)
    a_cves = {c.upper() for t in anchors for c in _CVE.findall(text_of(t))} | {v[1] for t in anchors
                                                                              if (v := vulns.get(t.id)) and v[1]}
    a_finding = {vulns[t.id][0] for t in anchors if t.id in vulns}
    a_hosts = {vulns[t.id][2].lower() for t in anchors if t.id in vulns and vulns[t.id][2]}
    a_ci = {t.ci_id for t in anchors if t.ci_id}
    a_cat = {t.incident_category_id for t in anchors if t.incident_category_id}
    scores = similarity.text_scores(similarity.terms(a_text), [similarity.terms(text_of(t)) for t in pool])
    ci_names = _names(db, HDConfigurationItem, a_ci)
    cat_names = _names(db, HDIncidentCategory, a_cat)
    out = []
    for t, text in zip(pool, scores):
        v = vulns.get(t.id)
        cves = sorted(({c.upper() for c in _CVE.findall(text_of(t))} | ({v[1]} if v and v[1] else set())) & a_cves)
        hits = [(WEIGHT["cve"], f"Same {c}") for c in cves[:2]]
        if v and v[0] in a_finding and not cves:
            hits.append((WEIGHT["finding"], "Same vulnerability finding"))
        if t.ci_id in a_ci:
            hits.append((WEIGHT["ci"], f"Same asset {ci_names.get(t.ci_id) or f'CI {t.ci_id}'}"))
        elif v and v[2] and v[2].lower() in a_hosts:
            hits.append((WEIGHT["host"], f"Same asset {v[2]}"))
        if text >= MIN_TEXT:
            hits.append((WEIGHT["text"] * text, "Similar description"))
        if t.incident_category_id in a_cat:
            hits.append((WEIGHT["category"], f"Same category {cat_names.get(t.incident_category_id) or ''}".strip()))
        if not hits:
            continue
        out.append({"name": str(t.id), "subject": t.subject, "status": t.status.label_agent if t.status else None,
                    "reasons": [r for _, r in hits], "score": round(sum(w for w, _ in hits), 3),
                    "strong": any(not r.startswith("Same category") for _, r in hits)})
    out.sort(key=lambda c: (-c["score"], -int(c["name"])))
    return out[:MAX_ITEMS]


def target(db: Session, tid, ticket: HDTicket) -> dict:
    """Where the chosen incidents go. this: the problem itself; existing: the incident's open problem;
    new: a problem raised from the incident (convert)."""
    if (ticket.process or "incident") == "problem":
        return {"mode": "this", "problem": str(ticket.id)}
    open_ = [p for p in linked_problems(db, tid, ticket.id) if _open(p)]
    return {"mode": "existing", "problem": str(open_[0].id)} if open_ else {"mode": "new", "problem": None}


def link(db: Session, tid, name: str, incident_ids: list, actor: str) -> dict:
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if (ticket.process or "incident") not in ("incident", "problem"):
        raise HTTPException(status_code=400, detail="Only an incident or a problem links incidents with the same cause.")
    if is_ended(ticket):
        raise HTTPException(status_code=400, detail="This ticket is closed or cancelled: nothing can be linked to it.")
    chosen = list(dict.fromkeys(int(i) for i in incident_ids))
    _, own = _anchor(db, tid, ticket)
    eligible = {t.id for t in _pool(db, tid, set(own) | _taken(db, tid))}
    bad = [i for i in chosen if i not in eligible]
    if bad:
        raise HTTPException(status_code=400, detail=f"Incident #{bad[0]} can't be linked: it is not an open incident "
                                                    "in this desk, or it is already linked to a problem.")
    where = target(db, tid, ticket)
    created = where["mode"] == "new"
    if created:
        made = convert.convert_ticket(db, tid, name, "problem", actor)  # links this incident and stamps who did it
        if not made.get("ok"):
            raise HTTPException(status_code=400, detail=made.get("error") or "The problem could not be created.")
        where["problem"] = str(made["name"])
    problem = tickets._get_ticket(db, tid, where["problem"])
    if created:
        _prefill_from_rca(db, tid, problem, ticket)  # the new problem starts from this incident's approved cause
    ids = _linked_ids(problem.linked_incident_ids)
    done = tickets.update_ticket(db, tid, problem.id, {"linked_incident_ids": [*ids, *chosen]})
    if not done.get("ok"):
        raise HTTPException(status_code=400, detail=done.get("error") or "The incidents could not be linked.")
    tickets._emit("problem_incident_linked", db, tid, problem)
    stamp(db, tid, problem.id, chosen, actor)  # Linked by
    for i in chosen:
        _log_link(db, tid, problem, i, "linked")
    hd_audit(db, tenant_id=tid, actor_email=actor, action="problem.link_same_cause", entity="problem",
             entity_id=problem.id, after={"from_ticket": ticket.id, "incident_ids": chosen, "created": created})
    db.commit()  # the request session rolls back at its end: activity, stamps and audit must be committed
    return {"ok": True, "problem": str(problem.id), "created": created, "linked": [str(i) for i in chosen]}


class LinkIn(BaseModel):
    incident_ids: list[int] = Field(..., min_length=1, max_length=50)


@router.get("/tickets/{name}/same-cause", description="Open incidents that likely share this ticket's cause")
def r_same_cause(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    tid = tenant_id(db)
    ticket = tickets._get_ticket(db, tid, name)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    items = [] if is_ended(ticket) else find(db, tid, ticket)
    return {"items": items, "target": target(db, tid, ticket) if items else None}


@router.post("/tickets/{name}/same-cause/link",
             description="Link the chosen incidents to this problem, the incident's open problem, or a new one")
def r_link(name: str, body: LinkIn, db: Session = Depends(get_db), _e: bool = Depends(require_edit),
           _m: bool = Depends(require_processes_manage), actor: str = Depends(current_user_email)):
    return link(db, tenant_id(db), name, body.incident_ids, actor)
