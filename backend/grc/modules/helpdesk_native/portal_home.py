"""Requester portal extras (rd-portal): the reads the redesigned self-service portal needs.

  * GET /helpdesk/portal/ai-status             whether "Fill with AI" can run, for a requester. The agent
    route /helpdesk/ai/status answers the same two switches; this one is gated on the portal permission and
    returns nothing else (no provider, model or key), so it widens no data access.
  * GET /helpdesk/portal/popular               the catalogue items people ask for most (last 90 days, this
    tenant): item id + a count only, never who asked.
  * GET /helpdesk/portal/my-approvals/history  the decisions the caller made, newest first.

Helpers used by portal.py: approver_label (a catalogue item's approver text in words, never a ROLE-* code)
and person_names (emails -> display names, so the portal shows names, not addresses).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Dict, Iterable, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDApproval, HDApprovalVote, HDRequestItem, HDRoleMap, HDTicket, get_db
from .approver_access import permission_or_named
from .common import current_user_email, iso, require_requester, tenant_id

router = APIRouter(prefix="/helpdesk/portal", tags=["Help Desk (requester portal home)"])

POPULAR_DAYS = 90
POPULAR_LIMIT = 6
HISTORY_LIMIT = 50
_SPLIT = re.compile(r"\s*(?:\+|,|&|/|\band\b)\s*", re.I)
_DECISION = {"approve": "Approved", "reject": "Rejected", "abstain": "Abstained"}


def person_names(db: Session, emails: Iterable[Optional[str]]) -> Dict[str, str]:
    """{lower email: display name} for the active users among `emails`; unknown people keep the part
    before the @ (never the whole address)."""
    want = {(e or "").strip().lower() for e in emails if e}
    if not want:
        return {}
    rows = db.query(GRCUser.email, GRCUser.display_name, GRCUser.username) \
        .filter(func.lower(GRCUser.email).in_(want)).all()
    out = {e: e.split("@")[0] for e in want}
    for email, display, username in rows:
        out[(email or "").strip().lower()] = display or username or out.get((email or "").lower(), "")
    return out


CANCELLED_BY_REQUESTER = "Cancelled by requester"


def can_rate(row: dict) -> bool:
    """A finished request the requester may rate: in the Resolved group (Resolved or Closed), not cancelled."""
    return ((row.get("status_category") or "") == "Resolved" and not row.get("cancelled_on")
            and (row.get("resolution_code") or "") != CANCELLED_BY_REQUESTER)


def to_rate(row: dict) -> bool:
    """Deploy 4 (B4): THE "resolved, waiting for your rating" rule, so the portal home and My Requests agree."""
    return can_rate(row) and row.get("feedback_rating") is None


def name_of(names: Dict[str, str], email: Optional[str]) -> Optional[str]:
    e = (email or "").strip().lower()
    return names.get(e) or (e.split("@")[0] if e else None)


def approver_label(db: Session, tid: int, text: Optional[str]) -> Optional[str]:
    """ "Line Manager + ROLE-SEC" -> "Line Manager, then Information Security" (role codes become their
    Governance names; the order is the approval order)."""
    parts = [p.strip() for p in _SPLIT.split(text or "") if p.strip()]
    if not parts:
        return None
    roles = {(r.code or "").strip().lower(): r.name for r in db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid)}
    words = [roles.get(p.lower()) or p for p in parts]
    return ", then ".join(words)


def popular_items(db: Session, tid: int, now: Optional[datetime] = None) -> list:
    since = (now or datetime.utcnow()) - timedelta(days=POPULAR_DAYS)
    rows = (db.query(HDTicket.request_item_id, func.count(HDTicket.id))
            .join(HDRequestItem, HDRequestItem.id == HDTicket.request_item_id)
            .filter(HDTicket.tenant_id == tid, HDRequestItem.tenant_id == tid, HDRequestItem.enabled.isnot(False),
                    HDTicket.created_at >= since)
            .group_by(HDTicket.request_item_id)
            .order_by(func.count(HDTicket.id).desc(), HDTicket.request_item_id.asc())
            .limit(POPULAR_LIMIT).all())
    return [{"id": rid, "requests": n} for rid, n in rows]


def approval_history(db: Session, tid: int, email: str) -> list:
    me = (email or "").strip().lower()
    rows = (db.query(HDApprovalVote, HDApproval, HDTicket)
            .join(HDApproval, HDApproval.id == HDApprovalVote.approval_id)
            .outerjoin(HDTicket, (HDTicket.id == HDApproval.ticket_id) & (HDTicket.tenant_id == tid))
            .filter(HDApproval.tenant_id == tid, func.lower(HDApprovalVote.approver) == me)
            .order_by(HDApprovalVote.voted_at.desc(), HDApprovalVote.id.desc())
            .limit(HISTORY_LIMIT).all())
    names = person_names(db, [t.raised_by for _, _, t in rows if t is not None])
    return [{
        "approval_id": ap.id, "kind": ap.kind, "ticket_name": str(ap.ticket_id),
        "subject": t.subject if t else None,
        "requested_by": name_of(names, t.raised_by) if t else None,
        "decision": _DECISION.get((v.decision or "").lower(), (v.decision or "").capitalize()),
        "comment": v.comment, "decided_at": iso(v.voted_at),
        "outcome": {"approved": "Approved", "rejected": "Rejected", "pending": "Waiting for others"}
        .get(ap.state or "", (ap.state or "").replace("_", " ").capitalize()),
    } for v, ap, t in rows]


@router.get("/ai-status")
def portal_ai_status(db: Session = Depends(get_db), _: bool = Depends(require_requester)):
    """Whether the portal's "Fill with AI" can run: the two switches only."""
    from .ai_assist import status
    s = status(db, tenant_id(db))
    return {"configured": bool(s.get("configured")), "form_suggestions": bool(s.get("form_suggestions"))}


@router.get("/popular")
def portal_popular(db: Session = Depends(get_db), _: bool = Depends(require_requester)):
    return {"items": popular_items(db, tenant_id(db)), "days": POPULAR_DAYS}


@router.get("/my-approvals/history")
def portal_approval_history(db: Session = Depends(get_db), email: str = Depends(current_user_email),
                            _: bool = Depends(permission_or_named("helpdesk:requests:view_own"))):
    """Only the caller's own votes, whatever their permission (a named approver sees what they decided)."""
    return {"decisions": approval_history(db, tenant_id(db), email)}
