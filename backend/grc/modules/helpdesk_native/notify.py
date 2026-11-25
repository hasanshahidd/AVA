"""Help Desk notifications: one call = a header-bell notification (grc_workflow_notifications)
for each recipient + one email through the tenant's Help Desk outgoing account (mail.send —
a guarded no-op until an account is configured in Help Desk Settings → Email).

`notify_users` is the shared helper other modules reuse (e.g. contract renewal alerts).
It never raises and never commits: the bell rows ride the caller's transaction inside a
savepoint, so a notification problem can never undo the operation that triggered it.

The event helpers below are what the ticket/approval hooks call.
"""
from __future__ import annotations

import html
import logging
from typing import Iterable, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDApproval, HDRoleMap, HDSettings, HDTicket, Role, Team, UserRole, WorkflowNotification,
)

logger = logging.getLogger(__name__)


def _norm(email: Optional[str]) -> str:
    return (email or "").strip().lower()


def _email_enabled(db: Session, tid: int) -> bool:
    st = db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()
    return not (st and st.skip_email_workflow)


def notify_users(db: Session, tid: int, *, subject: str, message: str,
                 emails: Iterable[Optional[str]] = (), user_ids: Iterable[Optional[int]] = (),
                 exclude: Iterable[Optional[str]] = (), kind: str = "info",
                 ticket_id: Optional[int] = None, link_path: Optional[str] = None,
                 send_email: bool = True) -> dict:
    """Bell + email to users given by email and/or user id, de-duplicated, minus `exclude`
    (emails — normally the actor, who needs no alert about their own action).

    Bell: every recipient that is a real user. Email: every recipient address (an address
    passed in `emails` is mailed even without a user account). `link_path` (default: the
    ticket page when `ticket_id` is given) becomes the "Open" link in the email.
    Returns {"in_app": n, "email": mail.send result | None}."""
    try:
        excluded = {_norm(e) for e in exclude if e}
        wanted = {_norm(e) for e in emails if e} - excluded
        ids = {int(u) for u in user_ids if u}

        bell_ids, addresses = set(), set(wanted)
        # savepoint: a failed lookup or bad row can't poison the caller's transaction
        with db.begin_nested():
            rows = []
            if wanted:
                rows += db.query(GRCUser.id, GRCUser.email).filter(func.lower(GRCUser.email).in_(wanted)).all()
            if ids:
                rows += db.query(GRCUser.id, GRCUser.email).filter(GRCUser.id.in_(ids)).all()
            for uid, email in rows:
                if _norm(email) in excluded:
                    continue
                bell_ids.add(uid)
                if email:
                    addresses.add(_norm(email))
            db.add_all(WorkflowNotification(tenant_id=tid, user_id=uid, notification_type=kind,
                                            subject=subject[:500], message=message)
                       for uid in sorted(bell_ids))

        mailed = None
        if send_email and addresses:
            from . import mail  # lazy: mail imports tickets, tickets imports this
            with db.begin_nested():  # the settings/account reads can't poison the caller either
                if _email_enabled(db, tid):
                    path = link_path or (f"/helpdesk/tickets/{ticket_id}" if ticket_id is not None else None)
                    body = f"<p>{html.escape(message)}</p>"
                    if path:
                        body += f'<p><a href="{html.escape(mail._portal_url(path))}">Open in CAIVA</a></p>'
                    mailed = mail.send(db, tid, sorted(addresses), subject, body, ticket_id=ticket_id,
                                       headers={"X-Auto-Generated": "hd-notification"})
        return {"in_app": len(bell_ids), "email": mailed}
    except Exception:  # noqa: BLE001 — notifications must never break the triggering action
        logger.warning("helpdesk.notify failed subject=%r", subject, exc_info=True)
        return {"in_app": 0, "email": None, "error": True}


# ─── recipients ───────────────────────────────────────────────────────────────
def _team_lead(db: Session, team_id: Optional[int]) -> Optional[int]:
    if not team_id:
        return None
    team = db.query(Team).filter(Team.id == team_id).first()
    return team.lead_user_id if team else None


def _users_with_roles(db: Session, tid: int, role_names) -> List[int]:
    if not role_names:
        return []
    return [u for (u,) in db.query(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .filter(UserRole.tenant_id == tid, Role.name.in_(list(role_names))).all()]


def approver_user_ids(db: Session, tid: int, approval: HDApproval, ticket: HDTicket) -> List[int]:
    """Who to ask: users whose AVA role maps (Governance → Roles) to a required approval
    role; else the ticket team's lead; else the workspace Administrators. The requester is
    removed BEFORE choosing a fallback (segregation of duties), so a requester who is the
    only role-holder doesn't leave the approval with nobody to ask."""
    requester = db.query(GRCUser.id).filter(
        func.lower(GRCUser.email) == _norm(ticket.raised_by)).scalar() if ticket.raised_by else None

    def usable(ids) -> List[int]:
        return sorted({i for i in ids if i and i != requester})

    ids = []
    if approval.stages and approval.current_stage is not None:  # chain stage: its named users too
        named = {_norm(e) for e in approval.stages[approval.current_stage].get("users") or [] if e}
        if named:
            ids += [u for (u,) in db.query(GRCUser.id).filter(func.lower(GRCUser.email).in_(named)).all()]
    codes = list(approval.required_role_codes or [])
    if codes:
        presets = {p for (p,) in db.query(HDRoleMap.rbac_preset)
                   .filter(HDRoleMap.tenant_id == tid, HDRoleMap.code.in_(codes)).all() if p}
        ids += _users_with_roles(db, tid, presets)
    ids = usable(ids)
    if ids:
        return ids
    ids = usable([_team_lead(db, ticket.agent_group_id)])
    if ids:
        return ids
    return usable(_users_with_roles(db, tid, ["Administrator"]))


# ─── ticket events ────────────────────────────────────────────────────────────
def ticket_assigned(db: Session, tid: int, ticket: HDTicket, *, actor: Optional[str] = None,
                    created: bool = False) -> Optional[dict]:
    """New / reassigned ticket → the assigned agent, or the team lead when only a team is set."""
    team = ticket.team.name if getattr(ticket, "team", None) else None
    if ticket.assigned_agent:
        emails, ids, to = [ticket.assigned_agent], [], "you"
    else:
        lead = _team_lead(db, ticket.agent_group_id)
        if not lead:
            return None
        emails, ids, to = [], [lead], (team or "your team")
    head = "New ticket" if created else "Ticket"
    msg = f"'{ticket.subject}'" + (f" raised by {ticket.raised_by}" if ticket.raised_by else "") + "."
    return notify_users(db, tid, subject=f"{head} #{ticket.id} assigned to {to}", message=msg,
                        emails=emails, user_ids=ids, exclude=[actor], ticket_id=ticket.id)


def customer_replied(db: Session, tid: int, ticket: HDTicket, *, sender: Optional[str] = None) -> Optional[dict]:
    """Requester reply → bell for the assigned agent (who already gets the reply email from
    mail.notify_reply_to_agents); bell + email for the team lead when nobody is assigned."""
    msg = f"{sender or 'The requester'} replied on '{ticket.subject}'."
    if ticket.assigned_agent:
        return notify_users(db, tid, subject=f"New reply on ticket #{ticket.id}", message=msg,
                            emails=[ticket.assigned_agent], exclude=[sender], ticket_id=ticket.id,
                            send_email=False)
    lead = _team_lead(db, ticket.agent_group_id)
    if not lead:
        return None
    return notify_users(db, tid, subject=f"New reply on unassigned ticket #{ticket.id}", message=msg,
                        user_ids=[lead], exclude=[sender], ticket_id=ticket.id)


def approval_requested_after_commit(db: Session, tid: int, ticket_id: int, approval_id: int) -> None:
    """Notify approvers only once the approval has COMMITTED, on a fresh session: nothing
    can roll back or block the approval's own transaction, and nobody is emailed about an
    approval that was rolled back (the re-read finds nothing → no-op)."""
    from sqlalchemy import event

    bind = db.get_bind()

    def _fire(_session) -> None:
        s = Session(bind=bind)
        try:
            ticket, approval = s.get(HDTicket, ticket_id), s.get(HDApproval, approval_id)
            if ticket is not None and approval is not None and approval.state == "pending":
                approval_requested(s, tid, ticket, approval)
                s.commit()
        except Exception:  # noqa: BLE001
            s.rollback()
            logger.warning("helpdesk.notify approval %s after-commit failed", approval_id, exc_info=True)
        finally:
            s.close()

    event.listen(db, "after_commit", _fire, once=True)


def approval_requested(db: Session, tid: int, ticket: HDTicket, approval: HDApproval) -> Optional[dict]:
    """A pending approval → its approvers (never the requester: segregation of duties).
    Called inside open_approval's transaction, so it must never raise."""
    try:
        with db.begin_nested():  # a failed query must not abort open_approval's transaction
            ids = approver_user_ids(db, tid, approval, ticket)
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk.notify approver lookup failed ticket=%s", ticket.id, exc_info=True)
        return None
    if not ids:
        return None
    what = {"cab": "Change (CAB)", "ecab": "Emergency change (ECAB)"}.get(approval.kind or "", "Request")
    msg = (f"{what} #{ticket.id} '{ticket.subject}'"
           + (f" raised by {ticket.raised_by}" if ticket.raised_by else "")
           + " is waiting for your approval.")
    if approval.stages:
        return _stage_requested(db, tid, ticket, approval, ids, msg)
    return notify_users(db, tid, subject=f"Approval needed: #{ticket.id} {ticket.subject}"[:200],
                        message=msg, user_ids=ids, exclude=[ticket.raised_by], kind="warning",
                        ticket_id=ticket.id, link_path="/helpdesk/portal/my-approvals")


def _stage_requested(db: Session, tid: int, ticket: HDTicket, approval: HDApproval,
                     ids: List[int], msg: str) -> dict:
    """A chain stage started: one bell + email per approver, each email carrying that
    approver's own single-use approve link (token in the URL fragment, so it never
    reaches server logs or Referer headers)."""
    from . import approvals  # lazy: approvals imports this module
    stage = f" (stage {approval.current_stage + 1} of {len(approval.stages)})"
    sent = 0
    for uid, email in db.query(GRCUser.id, GRCUser.email).filter(GRCUser.id.in_(ids)).all():
        if not email or _norm(email) == _norm(ticket.raised_by):
            continue
        token = approvals.issue_token(db, tid, approval, email)
        r = notify_users(db, tid, subject=f"Approval needed: #{ticket.id} {ticket.subject}"[:200],
                         message=msg[:-1] + stage + ".", user_ids=[uid], exclude=[ticket.raised_by],
                         kind="warning", ticket_id=ticket.id,
                         link_path=f"/helpdesk/portal/approve#t={token}")
        sent += r.get("in_app", 0)
    return {"in_app": sent}
