"""Who approves a catalogue request: turns the item's free-text approver ("Line
Manager", "Line Manager + Security", "ROLE-DPO") into named approval stages.

* a part naming a Governance role (code or name) -> that role's mapped users;
* a part naming a line manager -> the requester's manager from directory sync
  (grc_itsm_directory_people.manager_email), when that manager is an active user;
* anything left with nobody to act -> the ticket team's lead, else the Help Desk
  Admins, else the workspace Administrators, and the stage says so. A fallback
  approver must be able to open the ticket (workable.py: tickets view + edit), so a
  settings-only admin is skipped; when nobody qualifies the stage says who to set up.

The requester is never an approver (segregation of duties), and a stage whose
only possible approvers already sign an earlier stage is folded into that stage,
because a person votes once per approval. So every stage has someone who can act.
"""
from __future__ import annotations

import logging
import re
from typing import List, Optional, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDApproval, HDRoleMap, HDTicket, Role, Team, UserRole
from .approval_chain_rules import can_staff, role_holders
from .workable import workable

logger = logging.getLogger(__name__)
_SPLIT = re.compile(r"\s*(?:\+|,|&|/|\band\b)\s*", re.I)
_FALLBACK_ROLES = (("Help Desk Admin", "the Help Desk admins approve"),
                   ("Administrator", "the workspace administrators approve"))
NOBODY = ("nobody who can open tickets is available to approve it yet. Make a team lead, a Help Desk "
          "Admin or an Administrator able to work tickets, or name an approver role in Governance > Roles")


def _norm(s: Optional[str]) -> str:
    return (s or "").strip().lower()


def _active(db: Session, emails) -> Set[str]:
    wanted = {_norm(e) for e in emails if e}
    if not wanted:
        return set()
    return {_norm(e) for (e,) in db.query(GRCUser.email)
            .filter(func.lower(GRCUser.email).in_(wanted), GRCUser.is_active.is_(True)).all()}


def line_manager(db: Session, tid: int, requester: Optional[str]) -> Optional[str]:
    """The requester's manager email from directory sync, or None."""
    if not requester:
        return None
    try:
        from ..itsm_integrations.models import ItsmDirectoryPerson
        with db.begin_nested():  # no directory table (e.g. unit-test DB) = no manager
            mgr = (db.query(ItsmDirectoryPerson.manager_email)
                   .filter(ItsmDirectoryPerson.tenant_id == tid,
                           func.lower(ItsmDirectoryPerson.email) == _norm(requester)).scalar())
    except Exception:  # noqa: BLE001
        return None
    return _norm(mgr) or None


def _role_for(db: Session, tid: int, part: str) -> Optional[str]:
    p = _norm(re.sub(r"\(.*?\)", "", part))
    for r in db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).all():
        if p in (_norm(r.code), _norm(r.name)):
            return r.code
    return None


def fallback(db: Session, tid: int, ticket: HDTicket, exclude: Set[str]) -> tuple:
    """(emails, who) — the first non-empty of: team lead, Help Desk Admins, Administrators,
    counting only people who can work tickets (so the approver can open what they approve)."""
    if ticket.agent_group_id:
        lead = (db.query(GRCUser.email).join(Team, Team.lead_user_id == GRCUser.id)
                .filter(Team.id == ticket.agent_group_id, GRCUser.is_active.is_(True)).scalar())
        if lead and _norm(lead) not in exclude and workable(db, [_norm(lead)]):
            return [_norm(lead)], "the team lead approves"
    for role, who in _FALLBACK_ROLES:
        emails = {_norm(e) for (e,) in db.query(GRCUser.email)
                  .join(UserRole, UserRole.user_id == GRCUser.id).join(Role, Role.id == UserRole.role_id)
                  .filter(UserRole.tenant_id == tid, Role.name == role, GRCUser.is_active.is_(True)).all()}
        emails = workable(db, emails - exclude)
        if emails:
            return sorted(emails), who
    return [], None


def _people(db: Session, tid: int, st: dict) -> Set[str]:
    out = set(st["users"])
    for code in st["role_codes"]:
        out |= role_holders(db, tid, code)
    return out


def request_stages(db: Session, tid: int, ticket: HDTicket, approver_text: Optional[str]) -> List[dict]:
    """Approval stages for a catalogue request, each with someone able to act."""
    requester = _norm(ticket.raised_by)
    parts = [p for p in _SPLIT.split(approver_text or "") if p.strip()] or ["Approver"]
    stages: List[dict] = []
    pools: List[Set[str]] = []
    for part in parts:
        st = {"label": part.strip()[:80], "role_codes": [], "users": [], "quorum": 1}
        if not (approver_text or "").strip():
            st["note"] = "No approver is named on the catalogue item"
        code = _role_for(db, tid, part)
        if code:
            st["role_codes"] = [code]
        elif ("line" in _norm(part) and "manager" in _norm(part)) or _norm(part) in ("manager", "sponsor"):
            mgr = line_manager(db, tid, requester)
            if mgr and mgr != requester and _active(db, [mgr]):
                st["users"], st["note"] = [mgr], "The requester's line manager (from the directory)"
            else:
                st["note"] = "No line manager is recorded for the requester in the directory"
        pool = _people(db, tid, st) - {requester}
        if not pool:
            st["role_codes"] = []  # nobody holds it: the fallback approver acts instead
            users, who = fallback(db, tid, ticket, {requester})
            st["users"] = users
            st["note"] = (st.get("note", f"Nobody is mapped to “{st['label']}”")
                          + (f", so {who} instead" if who else f", and {NOBODY}"))
            pool = set(users)
        if pools and not can_staff(pools + [pool], [1] * (len(pools) + 1)):
            # only people who already sign an earlier stage could sign this one: fold it in
            prev = stages[-1]
            prev["label"] = f"{prev['label']} + {st['label']}"
            prev.setdefault("note", "")
            prev["note"] = (prev["note"] + "; " if prev["note"] else "") + f"also covers {st['label']}"
            continue
        stages.append(st)
        pools.append(pool)
    return stages


def heal_pending(db: Session, tid: int) -> int:
    """Boot heal: a pending request approval opened before named approvers existed
    (required role = free text such as "Line Manager", which no vote can satisfy)
    gets resolved stages, so it stops waiting forever. Returns how many changed."""
    known = {c for (c,) in db.query(HDRoleMap.code).filter(HDRoleMap.tenant_id == tid).all()}
    healed = 0
    for ap in (db.query(HDApproval).filter(HDApproval.tenant_id == tid, HDApproval.state == "pending",
                                           HDApproval.kind == "request").all()):
        codes = list(ap.required_role_codes or [])
        if ap.stages or not codes or all(c in known for c in codes):  # (JSON null vs SQL NULL: test in Python)
            continue
        ticket = db.query(HDTicket).filter(HDTicket.id == ap.ticket_id, HDTicket.tenant_id == tid).first()
        if ticket is None:
            continue
        ap.stages, ap.current_stage = request_stages(db, tid, ticket, " + ".join(codes)), 0
        st = ap.stages[0]
        ap.required_quorum, ap.required_role_codes = 1, list(st["role_codes"]) or None
        healed += 1
    db.commit()
    return healed


def waiting_on(db: Session, tid: int, ap: HDApproval) -> List[dict]:
    """Named people the pending approval (its active stage) is waiting on."""
    if ap is None or ap.state != "pending":
        return []
    from . import notify  # lazy: notify imports approvals
    ticket = db.query(HDTicket).filter(HDTicket.id == ap.ticket_id, HDTicket.tenant_id == tid).first()
    if ticket is None:
        return []
    try:
        with db.begin_nested():  # a read-only display aid: never break the page that shows it
            ids = notify.approver_user_ids(db, tid, ap, ticket)
            rows = db.query(GRCUser).filter(GRCUser.id.in_(ids)).all() if ids else []
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk approver lookup failed approval=%s", ap.id, exc_info=True)
        return []
    return sorted(({"email": _norm(u.email), "name": u.display_name or u.username or u.email} for u in rows),
                  key=lambda r: r["name"].lower())
