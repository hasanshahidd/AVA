"""ITIL cross-process relationship resolver (Batch 4 linkage A) — read side.

Surfaces the cross-process links the ticket columns already store, reverse-
resolved so every process sees its counterparts without the caller joining:

  * incident → the problem(s) that reference it (reverse of
    problem.linked_incident_ids) + any change raised from it
  * problem  → its linked incidents (its own linked_incident_ids) + the
    change(s) raised to resolve it
  * change   → its originating incident/problem (origin_ticket_id/origin_process) + the problem a failed
    change was linked to by "Find root cause" (root_cause.py)

Pure read, tenant-scoped (the tenant filter is the isolation guard; a value that
points at another tenant's ticket resolves to nothing). It imports no sibling module at
load time, so it cannot create an import cycle; the write endpoints live in problem.py
(incident↔problem, pre-existing) and change.py (origin). The one write here is ``stamp``
(r14 G2): who linked two tickets and when, which every link path calls.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from ...models import HDTicket, HDTicketLinkStamp
from .common import iso


def _ref(t: HDTicket) -> dict:
    """The compact ticket object a related-block entry carries — enough for the UI
    to render a link to /helpdesk/tickets/{name} with its process + status."""
    return {
        "name": str(t.id),
        "subject": t.subject,
        "process": t.process or "incident",
        "status": t.status.label_agent if t.status else None,
        # rd-flows G2: a problem's conversation shows who its incidents affect and how recent they are
        "requester": t.contact or t.raised_by,
        "created": t.created_at.isoformat() if t.created_at else None,
        "modified": t.updated_at.isoformat() if t.updated_at else None,
    }


def _linked_ids(raw) -> list:
    """Parse a linked_incident_ids JSON array string → list[int]; tolerate
    null/garbage (never raise on a corrupt value)."""
    try:
        v = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    out = []
    for x in v if isinstance(v, list) else []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _tagged(ref: dict, relation: Optional[str]) -> dict:
    """r13 (prod #17): the relation tag the Related tab shows ("Converted from #12", "Change raised from #12")."""
    if relation:
        ref["relation"] = relation
    return ref


def _converted(parent: HDTicket, child: HDTicket) -> Optional[str]:
    """The tag when `child` (a problem or change) was raised from `parent`, else None."""
    if child.origin_ticket_id != parent.id:
        return None
    return f"Change raised from #{parent.id}" if (child.process or "") == "change" else f"Converted from #{parent.id}"


def _by_ids(db: Session, tid: int, ids: list) -> list:
    if not ids:
        return []
    rows = (
        db.query(HDTicket)
        .filter(HDTicket.tenant_id == tid, HDTicket.id.in_(list(set(ids))))
        .order_by(HDTicket.id.asc())
        .all()
    )
    return [_ref(r) for r in rows]


def _changes_from(db: Session, tid: int, ticket: HDTicket) -> list:
    """Changes raised FROM this incident/problem (reverse of origin_ticket_id)."""
    proc = ticket.process or "incident"
    rows = (
        db.query(HDTicket)
        .filter(HDTicket.tenant_id == tid, HDTicket.process == "change",
                HDTicket.origin_ticket_id == ticket.id,
                HDTicket.origin_process == proc)
        .order_by(HDTicket.id.asc())
        .all()
    )
    # r16: the problem stepper's Fix step is done only once a change closed successful (approval_state + PIR outcome)
    return [_tagged({**_ref(r), "approval_state": r.approval_state, "outcome": _outcome(r)}, _converted(ticket, r))
            for r in rows]


def _outcome(change: HDTicket) -> Optional[str]:
    """The change's post-implementation review outcome (successful / failed / rolled_back), else None."""
    try:
        pir = json.loads(change.pir) if isinstance(change.pir, str) else change.pir
    except ValueError:
        return None
    return pir.get("outcome") if isinstance(pir, dict) else None


def _problems_referencing(db: Session, tid: int, incident_id: int) -> list:
    """Problems whose linked_incident_ids contains this incident id (the reverse
    surfacing an incident previously lacked). Scans only problems that have a
    non-null linked_incident_ids — a small set per tenant — and tests membership
    in Python so it is JSON-store agnostic (SQLite + Postgres TEXT alike)."""
    out = []
    rows = (
        db.query(HDTicket)
        .filter(HDTicket.tenant_id == tid, HDTicket.process == "problem",
                HDTicket.linked_incident_ids.isnot(None))
        .order_by(HDTicket.id.asc())
        .all()
    )
    for p in rows:
        if incident_id in _linked_ids(p.linked_incident_ids):
            out.append(_tagged(_ref(p), f"Converted from #{incident_id}" if p.origin_ticket_id == incident_id else None))
    return out


def stamp(db: Session, tid: int, ticket_id: int, related_ids, actor: Optional[str]) -> None:
    """r14 G2: record that `actor` linked `related_ids` to the ticket holding the link (a re-link restamps).
    No commit: the caller's commit carries it. A system link (no actor) records nothing."""
    if not actor:
        return
    now = datetime.utcnow()
    for rid in {int(r) for r in related_ids if r}:
        row = (db.query(HDTicketLinkStamp)
               .filter(HDTicketLinkStamp.tenant_id == tid, HDTicketLinkStamp.ticket_id == ticket_id,
                       HDTicketLinkStamp.related_id == rid).first())
        if row is None:
            db.add(HDTicketLinkStamp(tenant_id=tid, ticket_id=ticket_id, related_id=rid, linked_by=actor, linked_at=now))
        else:
            row.linked_by, row.linked_at = actor, now


def add_linked_by(db: Session, items: list) -> None:
    """r14 G2: put linked_by_name / linked_at on each (ref, email, when); a link with no stamp gets neither."""
    from .portal_home import name_of, person_names  # lazy: keeps this module free of sibling imports at load
    names = person_names(db, [by for _, by, _ in items])
    for ref, by, at in items:
        if ref is not None and by:
            ref.update(linked_by_name=name_of(names, by), linked_at=iso(at))
        elif ref is not None and at:  # qa5: a link from before stamps, found in the activity log: when, not who
            ref.update(linked_at=iso(at))


def _unstamped(db: Session, tid: int, missing: list) -> list:
    """qa5: (ref, email, when) for links made before r14 stamped them: the holder's "linked ..." activity row gives
    the time; a ticket raised / converted from the other with no such row was linked by its raiser as it was made."""
    from ...models import HDTicketActivity  # lazy, like the other optional lookups here
    holders = {t.id: t for t in db.query(HDTicket).filter(
        HDTicket.tenant_id == tid, HDTicket.id.in_({h for _, h, _ in missing})).all()}
    acts = (db.query(HDTicketActivity.ticket_id, HDTicketActivity.action, HDTicketActivity.created_at)
            .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id.in_(set(holders)),
                    HDTicketActivity.action.like("linked %")).all())
    audited = _audited_links(db, tid, set(holders))
    out = []
    for ref, h, r in missing:
        t = holders.get(h)
        if t is None:
            continue
        if (h, r) in audited:  # r16: the audit log of the link names who linked it and when
            out.append((ref, *audited[(h, r)]))
            continue
        said = (f"linked incident #{r}", f"linked to #{r}")
        when = max((at for tk, action, at in acts if tk == h and action in said and at), default=None)
        if when:  # linked after it was made: the log has when, not who
            out.append((ref, None, when))
        elif t.origin_ticket_id == r:  # raised from it: its raiser linked it as it was made
            out.append((ref, t.raised_by, t.created_at))
    return out


_LINK_AUDITS = {"problem.link_incident": "incident_id", "change.set_origin": "origin_ticket_id"}


def _audited_links(db: Session, tid: int, holder_ids: set) -> dict:
    """r16: {(holder id, related id): (actor email, when)} from the audit rows of links made before r14 stamped
    them (problem "link incident", change "link origin"); the latest row wins."""
    from ...models import AuditLog  # lazy, like the other optional lookups here
    rows = (db.query(AuditLog.resource_id, AuditLog.action, AuditLog.changes, AuditLog.timestamp)
            .filter(AuditLog.tenant_id == tid, AuditLog.action.in_(tuple(_LINK_AUDITS)),
                    AuditLog.resource_id.in_(holder_ids or {-1}))
            .order_by(AuditLog.timestamp.asc()).all())
    out: dict = {}
    for holder, action, changes, at in rows:
        changes = changes if isinstance(changes, dict) else {}
        after = (changes.get("snapshot") or {}).get("after") or {}
        rid, actor = after.get(_LINK_AUDITS[action]), changes.get("actor")
        if str(rid or "").isdigit() and actor:
            out[(holder, int(rid))] = (actor, at)
    return out


def _stamped(db: Session, tid: int, pairs: list) -> None:
    """pairs: (ref, holder ticket id, related id) → add_linked_by from the stored stamps."""
    if not pairs:
        return
    rows = (db.query(HDTicketLinkStamp)
            .filter(HDTicketLinkStamp.tenant_id == tid,
                    HDTicketLinkStamp.ticket_id.in_({h for _, h, _ in pairs}),
                    HDTicketLinkStamp.related_id.in_({r for _, _, r in pairs})).all())
    got = {(s.ticket_id, s.related_id): s for s in rows}
    items = [(ref, got[(h, r)].linked_by, got[(h, r)].linked_at) for ref, h, r in pairs if (h, r) in got]
    missing = [(ref, h, r) for ref, h, r in pairs if (h, r) not in got]
    add_linked_by(db, items + (_unstamped(db, tid, missing) if missing else []))


def related_block(db: Session, tid: int, ticket: HDTicket) -> dict:
    """The `related` block for a ticket detail: incidents / problems / changes /
    origin, each a list (origin is a single object or null). Only the fields that
    make sense for the ticket's process are populated; the rest stay empty."""
    proc = ticket.process or "incident"
    incidents: list = []
    problems: list = []
    changes: list = []
    origin: Optional[dict] = None

    if proc == "problem":
        incidents = [_tagged(r, f"Converted from #{r['name']}" if str(ticket.origin_ticket_id) == r["name"] else None)
                     for r in _by_ids(db, tid, _linked_ids(ticket.linked_incident_ids))]
        changes = _changes_from(db, tid, ticket)
    elif proc == "incident":
        problems = _problems_referencing(db, tid, ticket.id)
        changes = _changes_from(db, tid, ticket)
    elif proc == "change":
        problems = _problems_referencing(db, tid, ticket.id)  # rd-rca-kb: a failed change's root-cause problem
        if ticket.origin_ticket_id:
            row = (
                db.query(HDTicket)
                .filter(HDTicket.id == ticket.origin_ticket_id,
                        HDTicket.tenant_id == tid)
                .first()
            )
            if row is not None:
                origin = _tagged(_ref(row), f"Change raised from #{row.id}")

    # r14 G2: who linked each one. The problem holds incident links; a raised change holds its origin.
    me = ticket.id
    _stamped(db, tid, [(r, me, int(r["name"])) for r in incidents]
             + [(r, int(r["name"]), me) for r in problems + changes]
             + ([(origin, me, int(origin["name"]))] if origin else []))

    return {
        "related": {
            "incidents": incidents,
            "problems": problems,
            "changes": changes,
            "origin": origin,
        }
    }
