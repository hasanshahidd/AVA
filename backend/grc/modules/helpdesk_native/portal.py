"""Requester portal — the end-user surface of Help Desk.

A normal employee (a "requester") can raise a request, track ONLY their own
requests, reply on them, and browse the self-service catalog / request library
/ knowledge base. This is the non-agent view: every endpoint is gated by the
`helpdesk:requests:*` perms (which a requester-only role has but the agent
`helpdesk:tickets:*` perms it does NOT), and own-ticket isolation is enforced
server-side on `raised_by == current_user.email` — the client is never trusted
to say whose tickets it wants. Administrator + primary-contact bypass the gate
as everywhere, which is fine.

Tenant isolation is inherited from get_db (DB-per-tenant) + tenant_id(db); the
extra layer here is the per-USER filter.
"""
from __future__ import annotations

import html
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import (
    get_db,
    HDApproval,
    HDApprovalVote,
    HDBusinessService,
    HDCommunication,
    HDCIType,
    HDConfigurationItem,
    HDIncidentCategory,
    HDRequestItem,
    HDServiceCategory,
    HDTicket,
    HDTicketActivity,
    HDTicketFeedbackOption,
)
from . import department, kb, itsm_seed, tickets, approvals, sla, approver_resolve, category_dedupe, portal_home
from . import fulfilment  # r14: service request fulfilment tasks + stages
from . import custom_fields  # r18: the catalogue item's request form
from .approver_access import is_named, permission_or_named
from .audit import hd_audit
from .common import (
    current_user_email,
    require_request_create,
    require_requester,
    tenant_id,
)

router = APIRouter(prefix="/helpdesk/portal", tags=["Help Desk (requester portal)"])


# ─── request bodies ──────────────────────────────────────────────────────
class RequestCreate(BaseModel):
    subject: str
    description: Optional[str] = None
    process: Optional[str] = None          # defaults to 'incident' in create_ticket
    department_id: Optional[int] = None    # routed to a Team, like the agent form
    impact: Optional[str] = None           # feeds the priority matrix
    urgency: Optional[str] = None
    request_category: Optional[str] = None
    request_subcategory: Optional[str] = None
    incident_category_id: Optional[int] = None  # incident taxonomy tag (report-an-issue)
    request_item_id: Optional[int] = None  # links the ticket to the chosen catalogue item
    ci_id: Optional[int] = None            # the affected asset / CI this request is about (optional)
    location_id: Optional[int] = None      # wave-e where the requester is (validated in create_ticket)
    fields: Optional[Any] = None           # wizard field answers (already folded into description by the UI)
    answers: Optional[Dict[str, Any]] = None  # r18: the item's request form {question id: value}, checked per type


class AnswersIn(BaseModel):
    answers: Dict[str, Any] = Field(default_factory=dict)


class RequestReply(BaseModel):
    content: str = ""


class ReasonBody(BaseModel):
    reason: str = Field("", max_length=2000)


class FeedbackSubmit(BaseModel):
    # same scale as the emailed CSAT link (mail.py): 1-5 stars arrive as 0.2-1.0; NaN/inf refused
    rating: float = Field(..., gt=0, le=1, allow_inf_nan=False)
    comment: Optional[str] = Field(None, max_length=2000)


class PortalVote(BaseModel):
    decision: str                          # approve | reject | abstain
    comment: Optional[str] = None
    role: Optional[str] = None             # the ROLE-* the approver votes as (CAB)


# ─── own-ticket helper ─────────────────────────────────────────────────────
def _own_ticket(db: Session, tid: int, name: str, email: str):
    """Fetch a ticket ONLY if it belongs to this requester (tenant-scoped +
    raised_by match). Anything else → 404, so a requester can neither read nor
    act on another user's ticket (and can't tell one exists)."""
    ticket = tickets._get_ticket(db, tid, name)
    if not ticket or (ticket.raised_by or "").lower() != (email or "").lower():
        raise HTTPException(status_code=404, detail="not found")
    return ticket


# ─── requests (create / track-own / reply) ─────────────────────────────────
PORTAL_PROCESSES = ("service_request", "incident")  # Request something | Report an issue


def catalogue_item(db: Session, tid: int, item_id: Optional[int]):
    """The tenant's catalogue item, or None (an unknown or another tenant's id links nothing)."""
    return db.query(HDRequestItem).filter_by(tenant_id=tid, id=item_id).first() if item_id else None


def apply_catalogue_item(db: Session, tid: int, res: dict, ri, email: str) -> None:
    """A new request raised for catalogue item ``ri`` (portal or agent console, r16): link the item, open its
    sign-off when it needs one, and add its fulfilment checklist. Routing to the item's fulfilment team happens
    before create (the caller sets agent_group_id). No-op without an item or a created ticket."""
    if ri is None or not res.get("ok"):
        return
    t = tickets._get_ticket(db, tid, res["name"])
    if t is None:
        return
    t.request_item_id = ri.id
    db.flush()
    # ITSM: an approval-gated catalogue item opens a sign-off approval so
    # the request parks in 'pending_approval', surfaces in My Approvals,
    # and freezes its SLA until signed off — the service-request mirror of
    # the change CAB routing (approvals engine, flow #3). When the item
    # names an approver ("Line Manager + Security", a ROLE-* code), it is
    # resolved to named people per stage (approver_resolve), with a fallback
    # so somebody can always act; SoD on the vote stops self-approval.
    if approvals.request_item_needs_approval(db, tid, ri):  # deploy 4: chains count
        approvals.open_approval(db, tid, t, kind="request", required_quorum=1, opened_by=email,
                                stages=approver_resolve.request_stages(db, tid, t, ri.approver_role))
        try:
            sla.recompute(db, t, prev_status_category=t.status_category)
        except Exception:  # noqa: BLE001 — SLA pause must never block the sign-off
            pass
        res["approval_state"] = t.approval_state
    db.commit()
    fulfilment.ensure_tasks(db, tid, t)  # r14: the item's checklist (or the default 3)


@router.post("/requests")
def create_request(body: RequestCreate, db: Session = Depends(get_db),
                   email: str = Depends(current_user_email),
                   _: bool = Depends(require_request_create)):
    """Raise a request. raised_by is FORCED to the signed-in user (the body has
    no raised_by field, so create_ticket falls back to this kwarg) — a requester
    can never file as someone else."""
    tid = tenant_id(db)
    data = body.model_dump(exclude_none=True)
    # r16 trust boundary: the portal raises only "Request something" and "Report an issue"; a requester posting
    # process "change" or "problem" straight to the API gets an incident, as when no process is sent
    if data.get("process") not in PORTAL_PROCESSES:
        data["process"] = "incident"
    # request_item_id / fields are handled here (create_ticket doesn't take them):
    # the UI already folds field answers into `description`; we just persist the
    # catalogue link after the ticket exists.
    req_item_id = data.pop("request_item_id", None)
    inc_cat_id = data.pop("incident_category_id", None)
    data.pop("fields", None)
    answers = data.pop("answers", None)
    # Load the catalogue item up front so its OWN config drives routing + approval
    # (previously both were dropped, making the admin's catalogue setup cosmetic).
    ri = catalogue_item(db, tid, req_item_id)
    # r18: the item's form, checked per type and for required answers BEFORE anything is created
    form_answers = custom_fields.clean_form_answers(db, tid, ri.id, answers or {}) if ri is not None else {}
    # Routing: an explicit department pick wins; otherwise the catalogue item's
    # own fulfilment team (grc_teams) routes the request to the right queue.
    if data.get("department_id"):
        team_id = department.resolve_department_team(db, tid, data["department_id"])
        if team_id:
            data["agent_group_id"] = team_id
    elif ri is not None and ri.fulfilment_team_id and not data.get("agent_group_id"):
        data["agent_group_id"] = ri.fulfilment_team_id
    res = tickets.create_ticket(db, tid, data, raised_by=email)
    if res.get("ok"):  # intake channel = Portal (dashboard "By channel", list Source)
        pt = tickets._get_ticket(db, tid, res["name"])
        if pt is not None:
            pt.via_customer_portal = True
            if form_answers:
                pt.custom_fields = custom_fields.dumps({**custom_fields.loads(pt.custom_fields), **form_answers})
            db.commit()
    # Tag the reported incident's category (validated to this tenant). Report-an-issue
    # sends incident_category_id; service requests never do, so the two paths don't overlap.
    if inc_cat_id is not None and res.get("ok"):
        t = tickets._get_ticket(db, tid, res["name"])
        if t is not None and db.query(HDIncidentCategory.id).filter(
                HDIncidentCategory.id == inc_cat_id, HDIncidentCategory.tenant_id == tid).first():
            t.incident_category_id = inc_cat_id
            db.flush()
            db.commit()
    apply_catalogue_item(db, tid, res, ri, email)
    if res.get("ok"):  # ai-rest: AI category for the agent when the requester picked none (never raises)
        from .ai_assist import suggest_in_background
        suggest_in_background(db, tid, res.get("name"))
    return res


@router.get("/my-requests")
def my_requests(status: Optional[str] = None, q: Optional[str] = None,
                db: Session = Depends(get_db),
                email: str = Depends(current_user_email),
                _: bool = Depends(require_requester)):
    """List ONLY the caller's own requests (raised_by filtered at the SQL layer
    in list_tickets — never trusting a client-supplied owner)."""
    tid = tenant_id(db)
    out = tickets.list_tickets(db, tid, status, q, raised_by=email)
    # rd-portal: whether the team has replied yet, so the list says the next target (reply, then fix)
    ids = [int(r["name"]) for r in out.get("tickets", []) if str(r.get("name") or "").isdigit()]
    answered = {i for (i,) in db.query(HDTicket.id).filter(
        HDTicket.tenant_id == tid, HDTicket.id.in_(ids or [-1]), HDTicket.first_responded_on.isnot(None))}
    for r in out.get("tickets", []):
        r["first_responded"] = str(r.get("name") or "").isdigit() and int(r["name"]) in answered
        r["can_rate"], r["to_rate"] = portal_home.can_rate(r), portal_home.to_rate(r)  # deploy 4: one rule
    return out


def _approval_summary(db: Session, tid: int, ticket_id: int, viewer: str) -> Optional[dict]:
    """The latest approval gating this ticket (pending or decided), with the
    vote tally and whether the VIEWER may still act on it. get_detail already
    carries the bare `approval_state`; this adds the summary the ticket-detail UI
    needs to render the approval card (quorum, counts, can-vote). None when the
    ticket has no approval."""
    ap = (db.query(HDApproval)
          .filter(HDApproval.tenant_id == tid, HDApproval.ticket_id == ticket_id,
                  HDApproval.kind != "closure")  # closure sign-off gates nothing
          .order_by(HDApproval.id.desc())
          .first())
    if ap is None:
        return None
    approve_count = (db.query(HDApprovalVote)
                     .filter_by(approval_id=ap.id, decision="approve").count())
    viewer_voted = (db.query(HDApprovalVote)
                    .filter_by(approval_id=ap.id, approver=viewer).first() is not None)
    t = db.query(HDTicket).filter_by(id=ticket_id, tenant_id=tid).first()
    from .portal_home import name_of, person_names
    votes = (db.query(HDApprovalVote).filter_by(approval_id=ap.id)
             .order_by(HDApprovalVote.voted_at.asc(), HDApprovalVote.id.asc()).all())
    names = person_names(db, [v.approver for v in votes])
    is_raiser = bool(t and (t.raised_by or "").lower() == (viewer or "").lower())
    return {
        "id": ap.id, "kind": ap.kind, "state": ap.state,
        "required_quorum": ap.required_quorum,
        "required_role_codes": ap.required_role_codes,
        "approve_count": approve_count,
        "opened_at": ap.opened_at.isoformat() if ap.opened_at else None,
        "decided_at": ap.decided_at.isoformat() if ap.decided_at else None,
        # who it waits on, by name (the requester sees who will sign, not their emails)
        "waiting_on": [w["name"] for w in approver_resolve.waiting_on(db, tid, ap)],
        # rd-portal: each decision so far, by name (the requester never sees approvers' addresses)
        "votes": [{"name": name_of(names, v.approver), "decision": v.decision, "comment": v.comment,
                   "at": v.voted_at.isoformat() if v.voted_at else None} for v in votes],
        "stages": [s.get("label") for s in (ap.stages or []) if isinstance(s, dict)],
        # a requester can never approve their own request (segregation of duties)
        "can_vote": ap.state == "pending" and not viewer_voted and not is_raiser
        and (not ap.stages or (viewer or "").strip().lower() in approvals.stage_approver_emails(db, tid, ap)),
    }


@router.get("/requests/{name}")
def request_detail(name: str, db: Session = Depends(get_db),
                   email: str = Depends(current_user_email),
                   _: bool = Depends(require_requester)):
    """Full detail + conversation for the caller's OWN request only; 404 otherwise.
    Adds an `approval` summary block (the bare approval_state is already on the
    ticket) so the UI can render the approval status/card."""
    tid = tenant_id(db)
    ticket = _own_ticket(db, tid, name, email)  # ownership gate (raises 404)
    detail = tickets.get_detail(db, tid, name)
    detail["approval"] = _approval_summary(db, tid, ticket.id, email)
    until = reopen_deadline(ticket)
    detail["reopen_until"] = until.isoformat() if until else None
    detail["fulfilment"] = fulfilment.portal_block(db, tid, ticket)  # r14: stages + task names (no owners)
    detail["request_form"] = custom_fields.request_form_block(db, tid, ticket)  # r18: answers + what's missing
    if detail.get("ticket"):
        detail["ticket"]["feedback_rating"] = ticket.feedback_rating
        detail["ticket"]["feedback_comment"] = ticket.feedback_extra  # rd-forms: their own comment, for "Change rating"
    return detail


@router.post("/requests/{name}/reply")
def reply_request(name: str, body: RequestReply, db: Session = Depends(get_db),
                  email: str = Depends(current_user_email),
                  _: bool = Depends(require_request_create)):
    """The requester replies on their OWN request (customer-reply path: files a
    Received message + reopens per the lifecycle). Ownership-guarded."""
    tid = tenant_id(db)
    ticket = _own_ticket(db, tid, name, email)  # ownership gate (raises 404)
    if (ticket.status_category or "") == tickets.RESOLVED:
        _check_reopen_window(ticket)  # a reply reopens it, so the same window applies
    return tickets.receive_customer_reply(db, tid, name, body.content, sender=email)


@router.post("/requests/{name}/answers")
def answer_request_form(name: str, body: AnswersIn, db: Session = Depends(get_db),
                        email: str = Depends(current_user_email),
                        _: bool = Depends(require_request_create)):
    """r18: the requester fills the request-form answers their OWN request is missing (an emailed
    request for an item with a form). Every shown required answer must be there afterwards."""
    tid = tenant_id(db)
    ticket = _own_ticket(db, tid, name, email)  # ownership gate (raises 404)
    defs = custom_fields._item_defs(db, tid, ticket.request_item_id)
    if not defs:
        raise HTTPException(status_code=400, detail="This request has no form to fill.")
    sent = custom_fields.merge_answers(db, tid, ticket, body.answers, defs)
    gaps = custom_fields.missing_answers(db, tid, ticket)
    if gaps:
        db.rollback()
        raise HTTPException(status_code=400, detail="Required: " + ", ".join(gaps))
    db.add(HDTicketActivity(tenant_id=tid, ticket_id=ticket.id, action="requester answered the request form"))
    hd_audit(db, tenant_id=tid, actor_email=email, action="ticket.update", entity="ticket",
             entity_id=ticket.id, after={"custom_fields_set": sent})
    db.commit()
    return {"ok": True, "request_form": custom_fields.request_form_block(db, tid, ticket)}


# ─── reopen / cancel (requester, own request only) ─────────────────────────
REOPEN_DAYS = 7  # shortcut: fixed window; make it an HD Settings field if a tenant asks


def reopen_deadline(ticket) -> Optional[datetime]:
    """Until when a resolved request may be reopened (None = not reopenable)."""
    if (ticket.status_category or "") != tickets.RESOLVED or ticket.is_merged:
        return None
    done = ticket.resolution_date or ticket.updated_at
    return done + timedelta(days=REOPEN_DAYS) if done else None


def _check_reopen_window(ticket) -> None:
    until = reopen_deadline(ticket)
    if until is None:
        raise HTTPException(status_code=400, detail="Only a resolved request can be reopened.")
    if datetime.utcnow() > until:
        raise HTTPException(status_code=400, detail=(
            f"This request was resolved more than {REOPEN_DAYS} days ago. Please raise a new request."))


def _requester_message(db: Session, tid: int, ticket, email: str, label: str, reason: str) -> None:
    db.add(HDCommunication(
        tenant_id=tid, reference_ticket_id=ticket.id, sent_or_received="Received", sender=email,
        content=f"<p><strong>{label}</strong></p>" + (f"<p>{html.escape(reason)}</p>" if reason else ""),
        communication_date=datetime.utcnow()))
    ticket.last_customer_response = datetime.utcnow()


def reopen_request(db: Session, tid: int, ticket, reason: str, email: str) -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="Please say why you're reopening this request.")
    _check_reopen_window(ticket)
    target = tickets._reopen_status(db, tid, ticket) or tickets._default_open_status_for(db, tid, ticket)
    if target is None:
        raise HTTPException(status_code=400, detail="No open status is configured for this request.")
    old_category = ticket.status_category
    _requester_message(db, tid, ticket, email, "Reopened by the requester", reason)
    tickets._apply_status_change(db, tid, ticket, target)
    tickets._activity(db, tid, ticket, "reopened by the requester")
    hd_audit(db, tenant_id=tid, actor_email=email, action="ticket.reopen", entity="ticket",
             entity_id=ticket.id, before={"status_category": old_category}, after={"status": target.label_agent})
    db.commit()  # the audit row rides this commit (hd_audit only flushes)
    tickets._emit_status(db, tid, ticket, old_category)
    tickets._event("customer_replied", db, tid, ticket, sender=email)  # bell the assignee / team lead
    tickets._watchers(db, tid, ticket, "reopened by the requester", email)
    return {"ok": True, "status": target.label_agent}


def cancel_request(db: Session, tid: int, ticket, reason: str, email: str) -> dict:
    if (ticket.status_category or "") == tickets.RESOLVED:
        raise HTTPException(status_code=400, detail="This request is already resolved or closed.")
    # r16: a withdrawn request ends Cancelled (cancelled_on, no resolution), not Closed
    target = (tickets.cancelled_end.cancelled_status(db, tid)
              or tickets._status_by_label(db, tid, tickets.CLOSED_LABEL)
              or tickets._resolved_status(db, tid, ticket.process))
    if target is None:
        raise HTTPException(status_code=400, detail="No closed status is configured.")
    reason = (reason or "").strip()
    old_category = ticket.status_category
    _requester_message(db, tid, ticket, email, "Cancelled by the requester", reason)
    ticket.resolution_code = "Cancelled by requester"
    ticket.resolution_details = reason or "Cancelled by the requester."
    # a withdrawn request needs no sign-off: drop it from approvers' queues
    db.query(HDApproval).filter(HDApproval.tenant_id == tid, HDApproval.ticket_id == ticket.id,
                                HDApproval.state == "pending").update({"state": "cancelled"},
                                                                      synchronize_session=False)
    # The requester may always withdraw their own request, so this skips the agent state machine.
    tickets._apply_status_change(db, tid, ticket, target)
    tickets._activity(db, tid, ticket, "cancelled by the requester")
    hd_audit(db, tenant_id=tid, actor_email=email, action="ticket.cancel", entity="ticket",
             entity_id=ticket.id, before={"status_category": old_category}, after={"status": target.label_agent})
    db.commit()
    tickets._emit_status(db, tid, ticket, old_category)
    tickets._event("customer_replied", db, tid, ticket, sender=email)
    tickets._watchers(db, tid, ticket, "cancelled by the requester", email)
    return {"ok": True, "status": target.label_agent}


def confirm_request(db: Session, tid: int, ticket, email: str) -> dict:
    """r14: the requester confirms a resolved request is done -> Closed. Settings -> General
    auto-close (tickets.close_tickets_after_n_days) confirms it for them after N quiet days."""
    if (ticket.status_category or "") != tickets.RESOLVED:
        raise HTTPException(status_code=400, detail="You can confirm a request once the team has resolved it.")
    target = tickets._status_by_label(db, tid, tickets.CLOSED_LABEL)
    if target is None:
        raise HTTPException(status_code=400, detail="No closed status is configured.")
    if ticket.status_id == target.id or ticket.cancelled_on:
        return {"ok": True, "status": target.label_agent}  # already closed: nothing to do
    old_category = ticket.status_category
    tickets._apply_status_change(db, tid, ticket, target)
    tickets._activity(db, tid, ticket, "confirmed done by the requester")
    hd_audit(db, tenant_id=tid, actor_email=email, action="ticket.confirm", entity="ticket",
             entity_id=ticket.id, before={"status_category": old_category}, after={"status": target.label_agent})
    db.commit()
    tickets._emit_status(db, tid, ticket, old_category)
    tickets._watchers(db, tid, ticket, "confirmed done by the requester", email)
    return {"ok": True, "status": target.label_agent}


@router.post("/requests/{name}/confirm")
def confirm_route(name: str, db: Session = Depends(get_db),
                  email: str = Depends(current_user_email),
                  _: bool = Depends(require_request_create)):
    tid = tenant_id(db)
    return confirm_request(db, tid, _own_ticket(db, tid, name, email), email)


@router.post("/requests/{name}/reopen")
def reopen_route(name: str, body: ReasonBody, db: Session = Depends(get_db),
                 email: str = Depends(current_user_email),
                 _: bool = Depends(require_request_create)):
    tid = tenant_id(db)
    return reopen_request(db, tid, _own_ticket(db, tid, name, email), body.reason, email)


@router.post("/requests/{name}/cancel")
def cancel_route(name: str, body: ReasonBody, db: Session = Depends(get_db),
                 email: str = Depends(current_user_email),
                 _: bool = Depends(require_request_create)):
    tid = tenant_id(db)
    return cancel_request(db, tid, _own_ticket(db, tid, name, email), body.reason, email)


@router.get("/feedback-options")
def portal_feedback_options(db: Session = Depends(get_db),
                            _: bool = Depends(require_requester)):
    """The CSAT scale a requester can rate a resolved request with."""
    tid = tenant_id(db)
    opts = (db.query(HDTicketFeedbackOption)
            .filter(HDTicketFeedbackOption.tenant_id == tid,
                    HDTicketFeedbackOption.disabled == False)  # noqa: E712
            .order_by(HDTicketFeedbackOption.rating.asc())
            .all())
    return {"options": [{"rating": o.rating, "label": o.label} for o in opts]}


@router.post("/requests/{name}/feedback")
def submit_feedback(name: str, body: FeedbackSubmit, db: Session = Depends(get_db),
                    email: str = Depends(current_user_email),
                    _: bool = Depends(require_requester)):
    """Rate your OWN request once it's resolved/closed. Ownership-guarded; only in
    the Resolved category (Resolved + Closed share it). Idempotent — re-rating
    overwrites. Matches the rating to a feedback option so agent CSAT reports align."""
    tid = tenant_id(db)
    ticket = _own_ticket(db, tid, name, email)
    if (ticket.status_category or "") != "Resolved":
        raise HTTPException(status_code=400, detail="You can rate a request once it's resolved.")
    if (ticket.resolution_code or "") == "Cancelled by requester" or getattr(ticket, "cancelled_on", None):
        raise HTTPException(status_code=400, detail="A cancelled request has nothing to rate.")
    opt = (db.query(HDTicketFeedbackOption)
           .filter(HDTicketFeedbackOption.tenant_id == tid,
                   HDTicketFeedbackOption.rating == body.rating)
           .first())
    ticket.feedback_rating = body.rating
    ticket.feedback_id = opt.id if opt else None
    ticket.feedback_extra = (body.comment or "").strip() or None
    # qa7 #7: a feedback event on the agent's timeline, with the comment when there is one
    stars = max(1, min(5, int(round(float(body.rating or 0) * 5))))
    note = f'{email} rated this request {stars}/5' + (f': "{ticket.feedback_extra[:400]}"' if ticket.feedback_extra else "")
    db.add(HDTicketActivity(tenant_id=tid, ticket_id=ticket.id, action=note))
    db.commit()
    from .csat_followup import maybe_open_followup  # night-a: low rating -> follow-up ticket
    maybe_open_followup(db, tid, ticket, actor_email=email)
    return {"ok": True}


# ─── self-service reads (so the requester form + help page work) ────────────
@router.get("/catalog")
def catalog(db: Session = Depends(get_db), email: str = Depends(current_user_email),
            _: bool = Depends(require_requester)):
    """The category→subcategory service catalog (shared with the agent form)."""
    return itsm_seed.SERVICE_CATALOG


@router.get("/templates")
def templates(department_id: Optional[int] = None, process: Optional[str] = None,
              db: Session = Depends(get_db), email: str = Depends(current_user_email),
              _: bool = Depends(require_requester)):
    """The predefined request library, optionally filtered by department/process."""
    from .request_templates import list_request_templates
    return list_request_templates(department_id, process, db, True)


@router.get("/kb")
def knowledge_base(db: Session = Depends(get_db), email: str = Depends(current_user_email),
                   _: bool = Depends(require_requester)):
    """Browse the knowledge base (gated on requests:view_own so any requester can
    read self-help; authoring stays behind the agent kb:author/edit gates)."""
    return kb.list_articles(db, tenant_id(db))


@router.get("/assets")
def portal_assets(q: Optional[str] = None, db: Session = Depends(get_db),
                  email: str = Depends(current_user_email),
                  _: bool = Depends(require_requester)):
    """Assets (CMDB CIs) a requester can attach to a request/report.

    With NO query -> the caller's OWN assets (CI.owner == their email), falling
    back to the tenant's linkable assets when they own none (CI.owner is usually a
    team/blank, so most requesters own nothing — an empty default was wrong); with
    a query -> a tenant-wide name/code search so they can find a shared asset
    (printer, server, meeting-room PC). Owned assets always sort first and are
    badged "mine". Retired CIs are excluded (they can't be linked). Only
    id/code/name/type/owner are returned (no sensitive attributes)."""
    tid = tenant_id(db)
    el = (email or "").strip().lower()
    ql = (q or "").strip().lower()
    # Exclude installed-software CIs: a requester attaches a real asset (host /
    # workstation / service), not a software package. Without this, searching
    # "DESKTOP" surfaced "Chrome Remote Desktop Host" etc. alongside the workstation.
    soft_type_id = (db.query(HDCIType.id)
                    .filter(HDCIType.tenant_id == tid, HDCIType.code == "CIT-SOFTWARE")
                    .scalar())
    query = db.query(HDConfigurationItem).filter(
        HDConfigurationItem.tenant_id == tid,
        func.lower(func.coalesce(HDConfigurationItem.status, "")) != "retired")
    if soft_type_id is not None:
        query = query.filter(HDConfigurationItem.ci_type_id != soft_type_id)
    cis = query.all()
    mine = lambda c: el != "" and (c.owner or "").strip().lower() == el  # noqa: E731
    if ql:
        hits = [c for c in cis if ql in (c.name or "").lower() or ql in (c.code or "").lower()]
    else:
        own = [c for c in cis if mine(c)]
        # CI.owner is usually a team/blank, so a requester rarely "owns" a CI and
        # the default list came back empty. Fall back to the tenant's linkable
        # assets (search already exposes these) so the picker is never empty; owned
        # assets still sort first and keep the "Mine" badge.
        hits = own if own else cis
    hits.sort(key=lambda c: (not mine(c), (c.name or "").lower()))
    return {"assets": [{"id": c.id, "code": c.code, "name": c.name,
                        "type": c.ci_type.name if c.ci_type else None,
                        "owner": c.owner, "mine": mine(c)} for c in hits[:50]]}


@router.get("/incident-categories")
def portal_incident_categories(db: Session = Depends(get_db),
                               _: bool = Depends(require_requester)):
    """Incident categories a requester can tag a reported issue with (report-an-issue).
    Tenant-scoped; id + name only."""
    tid = tenant_id(db)
    rows = (db.query(HDIncidentCategory)
            .filter(HDIncidentCategory.tenant_id == tid,
                    HDIncidentCategory.level == "category",  # top-level only for the picker
                    HDIncidentCategory.enabled.isnot(False))
            .order_by(HDIncidentCategory.sort_order.asc().nullslast(), HDIncidentCategory.name.asc(),
                      HDIncidentCategory.id.asc())
            .all())
    # one entry per name, even if a tenant still holds duplicate rows (category_dedupe heals them)
    return {"categories": [{"id": c.id, "name": c.name} for c in category_dedupe.unique_by_name(rows)]}


@router.get("/catalogue")
def portal_catalogue(db: Session = Depends(get_db), email: str = Depends(current_user_email),
                     _: bool = Depends(require_requester)):
    """The live service catalogue for the end-user request wizard: enabled
    categories, business services and request items from the ingested tables.
    Read-only + requester-gated (the admin /helpdesk/admin/catalogue surface is
    settings-gated and not for end users). Agents read the same list (r16)."""
    return catalogue(db, tenant_id(db))


def catalogue(db: Session, tid: int) -> dict:
    cats = db.query(HDServiceCategory).filter_by(tenant_id=tid, enabled=True).all()
    svcs = db.query(HDBusinessService).filter_by(tenant_id=tid, enabled=True).all()
    reqs = db.query(HDRequestItem).filter_by(tenant_id=tid, enabled=True).all()
    from ...models import Team
    from .portal_home import approver_label
    team_ids = {r.fulfilment_team_id for r in reqs if r.fulfilment_team_id}
    teams = dict(db.query(Team.id, Team.name).filter(Team.tenant_id == tid, Team.id.in_(team_ids)).all())         if team_ids else {}
    by_cat: dict = {}  # deploy 4 (B2): one chain lookup per category, same rule as submit

    def _approval(r):
        if r.category_id not in by_cat:
            by_cat[r.category_id] = approvals.request_item_chain(db, tid, r)
        chain = by_cat[r.category_id]
        if chain is not None:
            return True, approvals.chain_approvers_label(db, tid, chain)
        return bool(r.approval_required), approver_label(db, tid, r.approver_role) if r.approval_required else None
    signoff = {r.id: _approval(r) for r in reqs}
    forms = custom_fields.forms_by_item(db, tid)  # r18: each item's request form
    return {
        "categories": [{"id": c.id, "name": c.name, "description": c.description,
                        "parent_id": c.parent_id} for c in cats],
        "services": [{"id": s.id, "name": s.name, "category_id": s.category_id,
                      "description": s.description} for s in svcs],
        "requests": [{"id": r.id, "code": r.code, "name": r.name, "description": r.description,
                      "category_id": r.category_id, "business_service_id": r.business_service_id,
                      "approval_required": signoff[r.id][0], "sla_hours": r.sla_hours,
                      "cost": r.cost,
                      # rd-portal: who signs it off, in words (never a ROLE-* code), and who fulfils it
                      "approver": signoff[r.id][1],
                      "team": teams.get(r.fulfilment_team_id), "form": forms.get(r.id, [])} for r in reqs],
    }


@router.get("/my-approvals")
def portal_my_approvals(db: Session = Depends(get_db), email: str = Depends(current_user_email),
                        _: bool = Depends(permission_or_named("helpdesk:requests:view_own"))):
    """Pending approvals the signed-in user can still act on (hasn't voted yet).
    Interim scope: tenant-wide pending approvals minus ones this user already
    voted on — a precise user→ROLE eligibility filter waits on the user-role map.
    Without the portal permission (`_` False) only approvals naming the caller show."""
    tid = tenant_id(db)
    voted = [v[0] for v in db.query(HDApprovalVote.approval_id)
             .join(HDApproval, HDApproval.id == HDApprovalVote.approval_id)
             .filter(HDApproval.tenant_id == tid, HDApprovalVote.approver == email).all()]
    q = db.query(HDApproval).filter(HDApproval.tenant_id == tid, HDApproval.state == "pending")
    if voted:
        q = q.filter(~HDApproval.id.in_(voted))
    out = []
    from .portal_home import name_of, person_names
    rows = q.order_by(HDApproval.id.desc()).all()
    names = person_names(db, [r for (r,) in db.query(HDTicket.raised_by).filter(
        HDTicket.tenant_id == tid, HDTicket.id.in_([a.ticket_id for a in rows] or [-1]))])
    for ap in rows:
        t = db.query(HDTicket).filter_by(id=ap.ticket_id, tenant_id=tid).first()
        # segregation of duties: the server rejects a vote on your own request
        if t is not None and (t.raised_by or "").strip().lower() == (email or "").strip().lower():
            continue
        # named approvers (chain / resolved stage): only the people it waits on see it
        if (ap.stages or not _) and not is_named(db, tid, ap, email):
            continue
        approve_count = (db.query(HDApprovalVote)
                         .filter_by(approval_id=ap.id, decision="approve").count())
        # Enrich with the context an approver needs to decide WITHOUT opening the
        # requester-owned ticket (the detail page is own-ticket gated; an approver
        # is by SoD never the raiser). The My Approvals card already renders these.
        ci = cost = risk = rf = None
        if t is not None:
            rf = custom_fields.request_form_block(db, tid, t)
            if t.ci_id:
                c = db.query(HDConfigurationItem).filter_by(id=t.ci_id, tenant_id=tid).first()
                ci = {"id": c.id, "name": c.name, "code": c.code} if c else None
            if t.request_item_id:
                ri = db.query(HDRequestItem).filter_by(id=t.request_item_id, tenant_id=tid).first()
                cost = ri.cost if ri else None
            risk = getattr(t, "risk_level", None) or getattr(t, "risk", None)
        out.append({
            "id": ap.id, "kind": ap.kind, "ticket_name": str(ap.ticket_id),
            "subject": t.subject if t else None,
            "description": t.description if t else None,
            "process": t.process if t else None,
            "requested_by": name_of(names, t.raised_by) if t else None,  # rd-portal: a name, not an email
            "ci": ci, "cost": cost, "risk": risk,
            # r18: the request-form answers, so the approver decides on what was actually asked for
            "answers": [{"label": r["label"], "text": r["text"]} for r in (rf["rows"] if rf else []) if r["text"]],
            "opened_at": ap.opened_at.isoformat() if ap.opened_at else None,
            "required_quorum": ap.required_quorum, "approve_count": approve_count,
        })
    return {"approvals": out}


@router.post("/approvals/{aid}/vote")
def portal_vote(aid: int, body: PortalVote, db: Session = Depends(get_db),
                email: str = Depends(current_user_email),
                _: bool = Depends(permission_or_named("helpdesk:requests:create"))):
    """Cast a vote on a pending approval from the portal, resuming the ticket's SLA
    once the approval is decided. Segregation of duties: you cannot vote on a
    request you raised. A caller without the portal permission may vote only where
    the active stage names them."""
    tid = tenant_id(db)
    decision = (body.decision or "").strip().lower()
    if decision not in ("approve", "reject", "abstain"):
        raise HTTPException(status_code=400, detail="decision must be approve, reject or abstain")
    ap = db.query(HDApproval).filter_by(id=aid, tenant_id=tid).first()
    if ap is None or (not _ and not is_named(db, tid, ap, email)):
        raise HTTPException(status_code=404, detail="This approval isn't waiting on you. Refresh My Approvals.")
    t = db.query(HDTicket).filter_by(id=ap.ticket_id, tenant_id=tid).first()
    if t and (t.raised_by or "").lower() == (email or "").lower():
        raise HTTPException(status_code=400,
                            detail="You cannot vote on a request you raised (segregation of duties).")
    was_state = t.approval_state if t is not None else None
    approvals.cast_vote(db, tid, aid, email, decision, role=body.role, comment=body.comment)
    db.refresh(ap)
    if t is not None and ap.state in ("approved", "rejected"):
        try:
            sla.recompute(db, t, prev_status_category=t.status_category)
        except Exception:  # noqa: BLE001 — SLA resume must never fail the vote
            pass
    db.commit()
    tickets.emit_change_approved(db, tid, t, was_state)  # r18-api webhook
    return {"ok": True, "state": ap.state}
