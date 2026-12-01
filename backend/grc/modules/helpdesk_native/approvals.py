"""Approvals engine (flow #3) — ONE engine for both service-request sign-offs and
Change Advisory Board (CAB) decisions.

An HDApproval is attached to the ticket it gates; approvers cast HDApprovalVote
rows (one per approver). The approval is decided when the votes satisfy its
quorum AND every required role has approved (CAB), or immediately rejected the
moment any vote rejects (one reject fails it). On decision the ticket's
`approval_state` is bridged to 'approved' / 'rejected' so BOTH the existing change
lifecycle (change.py) and the #2 state-machine guard (guard='approved') observe
the outcome. While pending, the ticket sits in 'pending_approval' and the #2
guard blocks it from advancing — that is the "hold until quorum".

Pure data layer: no HTTP, no other tenants. The change/approval endpoints and the
CAB board UI call it.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import (
    GRCUser,
    HDApproval,
    HDApprovalChain,
    HDApprovalToken,
    HDApprovalVote,
    HDCABConfig,
    HDChangeType,
    HDChangeRiskMatrix,
    HDRequestItem,
    HDRoleMap,
    HDServiceCategory,
    HDStateTransition,
    HDTicket,
    HDTicketStatus,
    Role,
    UserRole,
)
from . import approver_resolve

# ITIL default CAB: a quorum of 3 that MUST include the Change Manager and the
# Service Owner. Overridable per call (e.g. from HDCABConfig) — these are the
# fallback when the caller passes nothing.
DEFAULT_CAB_QUORUM = 3
DEFAULT_CAB_ROLES = ("ROLE-CHGMGR", "ROLE-SVCOWN")
# names shown for the default CAB roles when Governance → Roles has no row for them
DEFAULT_ROLE_NAMES = {"ROLE-CHGMGR": "Change Manager", "ROLE-SVCOWN": "Service Owner"}

_DECISIONS = ("approve", "reject", "abstain")
TOKEN_TTL = timedelta(hours=72)  # approve-from-email link lifetime


# ─── governance wiring: CAB config quorum + role-map resolution ──────────────
def _cab_quorum(db: Session, tid: int) -> int:
    """CAB quorum from the governance CAB config (the 'Quorum' item's detail), so
    editing it in Governance → CAB config actually changes enforcement. Falls back
    to DEFAULT_CAB_QUORUM. shortcut: the detail is free text, so the first integer
    in it is the quorum — upgrade to a structured column if CAB config gains one."""
    try:
        row = (db.query(HDCABConfig)
               .filter(HDCABConfig.tenant_id == tid, HDCABConfig.item.ilike("%quorum%"))
               .order_by(HDCABConfig.sort_order.asc().nullslast(), HDCABConfig.id.asc())
               .first())
    except Exception:  # noqa: BLE001 — no CAB config table (e.g. unit-test DB)
        row = None
    if row and row.detail:
        m = re.search(r"\d+", row.detail)
        if m:
            return max(1, int(m.group()))
    return DEFAULT_CAB_QUORUM


def _user_role_codes(db: Session, tid: int, email: Optional[str]) -> set:
    """The ROLE-* codes a user truly holds = their AVA RBAC role names resolved
    through HDRoleMap.rbac_preset (Governance → Roles). Empty if unknown/unmapped."""
    if not email:
        return set()
    try:
        rbac = {n for (n,) in
                db.query(Role.name)
                .join(UserRole, UserRole.role_id == Role.id)
                .join(GRCUser, GRCUser.id == UserRole.user_id)
                .filter(UserRole.tenant_id == tid,
                        func.lower(GRCUser.email) == email.lower()).all()}
        if not rbac:
            return set()
        return {r.code for r in
                db.query(HDRoleMap)
                .filter(HDRoleMap.tenant_id == tid, HDRoleMap.rbac_preset.in_(rbac)).all()}
    except Exception:  # noqa: BLE001 — no users/role-map tables (e.g. unit-test DB)
        return set()


def role_names(db: Session, tid: int, codes) -> dict:
    """{ROLE-* code: display name} from Governance → Roles (HDRoleMap), falling back to the
    default CAB names and then to a readable form of the code ("ROLE-NET-OPS" → "Net Ops")."""
    codes = [c for c in (codes or []) if c]
    names: dict = {}
    if codes:
        try:
            names = {r.code: r.name for r in db.query(HDRoleMap)
                     .filter(HDRoleMap.tenant_id == tid, HDRoleMap.code.in_(codes)).all() if r.name}
        except Exception:  # noqa: BLE001 — no role-map table (e.g. unit-test DB)
            names = {}
    return {c: names.get(c) or DEFAULT_ROLE_NAMES.get(c)
            or c.removeprefix("ROLE-").replace("-", " ").replace("_", " ").title() for c in codes}


def _roles_held(db: Session, tid: int, approvers: list) -> set:
    """Role codes covered by these approve-votes: declared on the vote or held via RBAC."""
    have: set = set()
    for v in approvers:
        if v.approver_role:
            have.add(v.approver_role)
        have |= _user_role_codes(db, tid, v.approver)
    return have


def open_approval(db: Session, tid: int, ticket: HDTicket, *, kind: str = "request",
                  required_quorum: int = 1, required_role_codes=None,
                  opened_by: Optional[str] = None, stages=None) -> HDApproval:
    """Open a pending approval on `ticket` and park it in 'pending_approval'.
    kind: 'request' (single sign-off) | 'cab' | 'ecab'. When an admin-defined
    approval chain matches the ticket, its stages replace the single stage;
    otherwise caller-resolved `stages` (named approvers) do, when given."""
    ap = HDApproval(
        tenant_id=tid, ticket_id=ticket.id, kind=kind,
        required_quorum=max(1, int(required_quorum or 1)),
        required_role_codes=list(required_role_codes) if required_role_codes else None,
        state="pending", opened_by=opened_by, opened_at=datetime.utcnow(),
    )
    chain = _match_chain(db, tid, ticket)
    stages = [dict(st) for st in chain.stages] if chain is not None else stages
    if stages:
        ap.stages, ap.current_stage = stages, 0
        _enter_stage(ap)
    db.add(ap)
    db.flush()
    ticket.approval_state = "pending_approval"
    _park_in_waiting(db, tid, ticket)
    db.flush()
    # tell the approvers once this approval has committed (fresh session; never raises)
    from . import notify
    notify.approval_requested_after_commit(db, tid, ticket.id, ap.id)
    return ap


def cast_vote(db: Session, tid: int, approval_id: int, approver: str, decision: str,
              *, role: Optional[str] = None, comment: Optional[str] = None) -> HDApproval:
    """Record one approver's decision (one vote per approver — a re-vote updates in
    place) and re-evaluate. Votes on an already-decided approval are ignored."""
    ap = db.query(HDApproval).filter_by(id=approval_id, tenant_id=tid).first()
    if ap is None:
        raise ValueError("approval not found")
    if ap.state != "pending":
        return ap  # already decided — late votes are a no-op
    d = (decision or "").strip().lower()
    if d not in _DECISIONS:
        raise ValueError(f"decision must be one of {_DECISIONS}")
    if ap.stages and (approver or "").strip().lower() not in stage_approver_emails(db, tid, ap):
        raise HTTPException(status_code=403, detail="You are not an approver for the current stage.")
    vote = db.query(HDApprovalVote).filter_by(approval_id=ap.id, approver=approver).first()
    if vote is None:
        vote = HDApprovalVote(approval_id=ap.id, approver=approver, stage=ap.current_stage, decision=d)
        db.add(vote)
    elif vote.stage != ap.current_stage:
        # one vote per approver per approval (unique index): a stage-1 approver
        # can't also sign stage 2, so each stage is signed by different people.
        raise HTTPException(status_code=400, detail="You already voted at an earlier stage of this approval.")
    # for a role-gated (CAB) approval, stamp the voter's real role resolved from
    # RBAC via the role map when they didn't declare one, so the gate reflects
    # identity, not self-claim. SR sign-offs (no required roles) don't touch it.
    if not role and ap.required_role_codes:
        role = next(iter(sorted(_user_role_codes(db, tid, approver))), None)
    vote.approver_role = role
    vote.decision = d
    vote.comment = comment
    vote.voted_at = datetime.utcnow()
    db.flush()
    _evaluate(db, ap)
    return ap


def _evaluate(db: Session, ap: HDApproval) -> None:
    """Decide the approval from its votes: any reject fails it; otherwise it passes
    when approve-votes meet the quorum AND every required role has approved."""
    if ap.stages:
        _evaluate_stage(db, ap)
        return
    votes = db.query(HDApprovalVote).filter_by(approval_id=ap.id).all()
    if any((v.decision or "") == "reject" for v in votes):
        _decide(db, ap, "rejected")
        return
    approvers = [v for v in votes if (v.decision or "") == "approve"]
    roles_ok = True
    if ap.required_role_codes:
        # a required role is satisfied by an approver who either declared it on the
        # vote OR truly holds it (resolved from RBAC via Governance → Roles) — the
        # role map augments the self-declared role, it doesn't replace it.
        have = _roles_held(db, ap.tenant_id, approvers)
        roles_ok = all(r in have for r in ap.required_role_codes)
    if len(approvers) >= (ap.required_quorum or 1) and roles_ok:
        _decide(db, ap, "approved")


# ─── multi-step chains (wave-b) ───────────────────────────────────────────────
def _match_chain(db: Session, tid: int, ticket: HDTicket) -> Optional[HDApprovalChain]:
    """The most specific enabled chain for the ticket's process: one pinned to its
    change_type and/or request category beats a process-wide one. None = no chain,
    so the classic single-stage approval opens exactly as before."""
    return _chain_for(db, tid, ticket.process or "incident", ticket.change_type,
                      ticket.request_category, ticket.request_item_id)


def _chain_for(db: Session, tid: int, process: str, change_type: Optional[str],
               request_category: Optional[str], request_item_id: Optional[int]) -> Optional[HDApprovalChain]:
    try:
        with db.begin_nested():  # a missing table must not abort the caller's txn
            rows = (db.query(HDApprovalChain)
                    .filter(HDApprovalChain.tenant_id == tid,
                            HDApprovalChain.process == process,
                            HDApprovalChain.enabled.isnot(False)).all())
            cats = {(request_category or "").strip().lower()}
            if rows and request_item_id:  # a catalogue request matches on its service category
                name = (db.query(HDServiceCategory.name)
                        .join(HDRequestItem, HDRequestItem.category_id == HDServiceCategory.id)
                        .filter(HDRequestItem.id == request_item_id,
                                HDRequestItem.tenant_id == tid).scalar())
                cats.add((name or "").strip().lower())
    except Exception:  # noqa: BLE001 — no chain table (e.g. unit-test DB) = no chains
        return None
    ct = (change_type or "").strip().lower()
    fits = [c for c in rows
            if (not c.change_type or c.change_type.strip().lower() == ct)
            and (not c.request_category or c.request_category.strip().lower() in cats)
            and c.stages]
    if not fits:
        return None
    return max(fits, key=lambda c: (bool(c.change_type) + bool(c.request_category), -c.id))


def request_item_chain(db: Session, tid: int, item: HDRequestItem) -> Optional[HDApprovalChain]:
    """The chain a request for this catalogue item would open on submit (same match as open_approval)."""
    return _chain_for(db, tid, "service_request", None, None, item.id)


def request_item_needs_approval(db: Session, tid: int, item: HDRequestItem) -> bool:
    """Deploy 4 (B2): a request needs sign-off when its item says so OR an enabled chain covers it, so
    the portal's "Approval" line and what happens on submit come from this one rule."""
    return bool(item.approval_required) or request_item_chain(db, tid, item) is not None


def chain_approvers_label(db: Session, tid: int, chain: HDApprovalChain) -> Optional[str]:
    """ "Tahir Ikram, then Admin": each stage's people and roles in words, in approval order."""
    stages = chain.stages or []
    emails = {u for st in stages for u in (st.get("users") or [])}
    names = ({(e or "").lower(): (n or e) for e, n in db.query(GRCUser.email, GRCUser.display_name)
              .filter(func.lower(GRCUser.email).in_(emails)).all()} if emails else {})
    roles = {r.code: r.name for r in db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).all()}
    words = [" or ".join([names.get(u, u) for u in (st.get("users") or [])]
                         + [roles.get(c, c) for c in (st.get("role_codes") or [])])
             for st in stages]
    return ", then ".join(w for w in words if w) or None


def _enter_stage(ap: HDApproval) -> None:
    """Mirror the active stage onto the classic quorum/role fields, so the existing
    approver lookup, portal and panel read the stage that is waiting now."""
    st = ap.stages[ap.current_stage]
    ap.required_quorum = max(1, int(st.get("quorum") or 1))
    ap.required_role_codes = list(st.get("role_codes") or []) or None


def stage_approver_emails(db: Session, tid: int, ap: HDApproval) -> set:
    """Who may vote on the active stage = exactly who is asked (its users + role
    holders, with notify's fallbacks), never the requester."""
    from . import notify  # lazy, like the other cross-module calls here
    ticket = db.query(HDTicket).filter_by(id=ap.ticket_id, tenant_id=tid).first()
    if ticket is None:
        return set()
    ids = notify.approver_user_ids(db, tid, ap, ticket)
    if not ids:
        return set()
    return {e.strip().lower() for (e,) in db.query(GRCUser.email).filter(GRCUser.id.in_(ids)).all() if e}


def _evaluate_stage(db: Session, ap: HDApproval) -> None:
    """Chain: a reject at any stage rejects the whole approval; reaching the stage
    quorum starts the next stage (its approvers are told after commit) or, on the
    last stage, approves."""
    votes = db.query(HDApprovalVote).filter_by(approval_id=ap.id, stage=ap.current_stage).all()
    if any((v.decision or "") == "reject" for v in votes):
        _decide(db, ap, "rejected")
        return
    if sum(1 for v in votes if (v.decision or "") == "approve") < (ap.required_quorum or 1):
        return
    if ap.current_stage + 1 >= len(ap.stages):
        _decide(db, ap, "approved")
        return
    ap.current_stage += 1
    _enter_stage(ap)
    db.flush()
    from . import notify
    notify.approval_requested_after_commit(db, ap.tenant_id, ap.ticket_id, ap.id)


# ─── approve-from-email links (wave-b) ────────────────────────────────────────
def _token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def issue_token(db: Session, tid: int, ap: HDApproval, email: str) -> str:
    """A random 256-bit link token for one approver on the active stage; only its
    hash is stored. Single-use, expires after TOKEN_TTL."""
    token = secrets.token_urlsafe(32)
    db.add(HDApprovalToken(tenant_id=tid, approval_id=ap.id, stage=ap.current_stage or 0,
                           approver_email=email.strip().lower(), token_hash=_token_hash(token),
                           expires_at=datetime.utcnow() + TOKEN_TTL))
    db.flush()
    return token


def resolve_token(db: Session, tid: int, token: str, email: str):
    """(token row, approval) when `token` is a live link for the SIGNED-IN `email`
    on a still-open stage; else HTTPException. Never an auth bypass: the caller is
    already authenticated, the token only says which approval."""
    row = (db.query(HDApprovalToken)
           .filter(HDApprovalToken.tenant_id == tid,
                   HDApprovalToken.token_hash == _token_hash(token)).first())
    if row is None or row.approver_email != (email or "").strip().lower():
        raise HTTPException(status_code=404, detail="This approval link is not valid for your account.")
    if row.used_at is not None:
        raise HTTPException(status_code=410, detail="This approval link has already been used.")
    if row.expires_at < datetime.utcnow():
        raise HTTPException(status_code=410, detail="This approval link has expired.")
    ap = db.query(HDApproval).filter_by(id=row.approval_id, tenant_id=tid).first()
    if ap is None or ap.state != "pending" or ap.current_stage != row.stage:
        raise HTTPException(status_code=410, detail="This approval stage is no longer open.")
    return row, ap


def vote_by_token(db: Session, tid: int, token: str, email: str, decision: str,
                  comment: Optional[str] = None) -> HDApproval:
    """Cast the signed-in approver's vote via an email link, burning the link
    atomically (a second concurrent click finds it already used)."""
    if decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision must be approve or reject")
    row, ap = resolve_token(db, tid, token, email)
    burned = (db.query(HDApprovalToken)
              .filter(HDApprovalToken.id == row.id, HDApprovalToken.used_at.is_(None))
              .update({HDApprovalToken.used_at: datetime.utcnow()}, synchronize_session=False))
    if not burned:
        raise HTTPException(status_code=410, detail="This approval link has already been used.")
    return cast_vote(db, tid, ap.id, email.strip().lower(), decision, comment=comment)


def withdraw_pending(db: Session, tid: int, ticket: HDTicket, actor_email: Optional[str] = None) -> int:
    """r13 (prod #14): the ticket was cancelled while its approval was pending. Withdraw the approval
    (nothing is left "Waiting on ...") and tell the approvers there is nothing to decide. Returns n."""
    from . import notify  # lazy, like the other cross-module calls here
    aps = db.query(HDApproval).filter_by(tenant_id=tid, ticket_id=ticket.id, state="pending").all()
    for ap in aps:
        try:
            with db.begin_nested():
                ids = notify.approver_user_ids(db, tid, ap, ticket)
        except Exception:  # noqa: BLE001 — a failed lookup must not block the cancel
            ids = []
        ap.state, ap.decided_at = "withdrawn", datetime.utcnow()
        if ids:
            notify.notify_users(db, tid, subject=f"Approval withdrawn: #{ticket.id} {ticket.subject}"[:200],
                                message=f"#{ticket.id} '{ticket.subject}' was cancelled"
                                        + (f" by {actor_email}" if actor_email else "")
                                        + ", so its approval request is withdrawn. Nothing to decide.",
                                user_ids=ids, exclude=[actor_email], ticket_id=ticket.id)
    if (ticket.approval_state or "") in ("pending", "pending_approval"):
        ticket.approval_state = ended_state(ticket)
    db.flush()
    return len(aps)


def ended_state(ticket) -> str:
    """The final approval_state of a ticket that ended while its approval was pending. A change
    shows its own end (Cancelled / Closed); any other ticket's approval is simply withdrawn."""
    if (ticket.process or "") != "change":
        return "withdrawn"
    cancelled = ticket.cancelled_on is not None or "cancel" in (ticket.resolution_code or "").lower()
    return "cancelled" if cancelled else "closed"


def heal_ended_pending(db: Session, tid: int) -> int:
    """Boot heal (deploy 4, prod #96): a ticket closed before the pending-approval gate still read
    "Waiting for approval" and counted as awaiting approval. Give it its final state and withdraw
    its pending approvals. Silent (no approver mail for old records), idempotent. Returns tickets."""
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.status_category == "Resolved",
                    HDTicket.approval_state.in_(("pending", "pending_approval")))
            .all())
    for t in rows:
        t.approval_state = ended_state(t)
    ended = db.query(HDTicket.id).filter(HDTicket.tenant_id == tid, HDTicket.status_category == "Resolved")
    (db.query(HDApproval)
     .filter(HDApproval.tenant_id == tid, HDApproval.state == "pending", HDApproval.ticket_id.in_(ended))
     .update({"state": "withdrawn", "decided_at": datetime.utcnow()}, synchronize_session=False))
    db.commit()
    return len(rows)


def _decide(db: Session, ap: HDApproval, state: str) -> None:
    ap.state = state
    ap.decided_at = datetime.utcnow()
    ticket = db.query(HDTicket).filter_by(id=ap.ticket_id, tenant_id=ap.tenant_id).first()
    if ticket is not None:
        ticket.approval_state = "approved" if state == "approved" else "rejected"
        _release_from_waiting(db, ap.tenant_id, ticket, approved=(state == "approved"))
    db.flush()


# ─── status ↔ approval bridge (flow #3): keep the ticket STATUS in step with the
# approval outcome, using ONLY the seeded state machine so behaviour tracks the
# tenant's authored workflow and un-seeded tenants are unchanged. ──────────────
def _park_in_waiting(db: Session, tid: int, ticket: HDTicket) -> None:
    """Opening an approval parks the ticket in its process's approval-waiting
    status — the Paused status reachable from where it sits (service_request
    Submitted→Pending Approval). No-op when the process has no such transition
    (e.g. change at 'Draft', whose approval lifecycle is approval_state-driven),
    so this never disturbs the change flow."""
    from . import tickets  # lazy: tickets does not import approvals
    cur = ticket.status
    if cur is None:
        return
    waiting = _seeded_target(db, tid, ticket, cur.id, category="Paused")
    if waiting is not None:
        ok, _ = tickets.transition_allowed(db, tid, ticket, waiting)
        if ok:
            tickets._apply_status_change(db, tid, ticket, waiting)


def _release_from_waiting(db: Session, tid: int, ticket: HDTicket, *, approved: bool) -> None:
    """Deciding an approval releases a ticket PARKED in a waiting (Paused) status
    to the next workflow status: approved → the forward Open status (Pending
    Approval→Approved), rejected → the 'Rejected' status. Gated on the ticket
    actually sitting in a Paused status, so a change (status still Open) is never
    auto-moved — its status close stays an explicit agent action."""
    from . import tickets  # lazy
    cur = ticket.status
    if cur is None or (cur.category or "") != "Paused":
        return
    if approved:
        target = _seeded_target(db, tid, ticket, cur.id, category="Open")
    else:
        target = _seeded_target(db, tid, ticket, cur.id, category="Resolved", label="Rejected")
    if target is not None:
        ok, _ = tickets.transition_allowed(db, tid, ticket, target)
        if ok:
            tickets._apply_status_change(db, tid, ticket, target)


def _seeded_target(db: Session, tid: int, ticket: HDTicket, from_status_id: int,
                   *, category: str, label: Optional[str] = None) -> Optional[HDTicketStatus]:
    """Lowest-order status of `category` reachable from `from_status_id` via a
    seeded transition for this ticket's process (optionally pinned to one label)."""
    q = (db.query(HDTicketStatus)
         .join(HDStateTransition, HDStateTransition.to_status_id == HDTicketStatus.id)
         .filter(HDStateTransition.tenant_id == tid,
                 HDStateTransition.process == (ticket.process or "incident"),
                 HDStateTransition.from_status_id == from_status_id,
                 HDTicketStatus.tenant_id == tid,
                 HDTicketStatus.category == category))
    if label is not None:
        q = q.filter(HDTicketStatus.label_agent == label)
    return q.order_by(HDTicketStatus.order.asc()).first()


def requirements_for_change(db: Session, tid: int, ticket: HDTicket) -> Optional[dict]:
    """Decide whether a change needs CAB, and the quorum/roles/kind, from the
    tenant's seeded change_type + risk matrix. Returns None when NO approval is
    needed (a Standard / pre-authorised change), else the kwargs for open_approval.

    A Standard change with auto_approve skips CAB; a Normal/Major needs it; an
    Emergency needs an ECAB. A risk level flagged cab_required forces CAB even when
    the change type alone would not.

    Exposure-aware escalation (phase-2 §4): a change that would otherwise
    auto-approve is forced to CAB when its affected CI — or any CI contained under
    it (a domain's endpoints) — is internet-facing or PCI, and the reason is
    returned as `escalation_reason` so the caller can persist + surface it."""
    ct_code = (ticket.change_type or "").strip().lower()
    ct = (db.query(HDChangeType).filter_by(tenant_id=tid, code=ct_code).first()
          if ct_code else None)
    needs = True
    if ct is not None:
        if ct.auto_approve and not ct.requires_cab:
            needs = False
        else:
            needs = bool(ct.requires_cab)
    risk = (ticket.change_risk or "").strip().lower()
    if risk:
        rm = (db.query(HDChangeRiskMatrix)
              .filter(HDChangeRiskMatrix.tenant_id == tid,
                      func.lower(HDChangeRiskMatrix.risk_level) == risk)
              .first())
        if rm is not None and rm.cab_required:
            needs = True

    # A would-be-auto-approved change on an exposed CI escalates to CAB. The
    # exposure is unioned over EVERY impacted CI (primary ci_id + the Batch 4
    # grc_hd_ticket_ci bridge), so a change escalates when ANY impacted CI — or a
    # CI contained under it — is internet-facing / PCI, even if the primary is not.
    escalation_reason = None
    if not needs:
        from . import ticket_cis  # lazy: avoid import cycle
        flags = ticket_cis.impacted_exposure(db, tid, ticket)
        if flags and (flags["internet_facing"] or flags["pci"]):
            needs = True
            escalation_reason = _exposure_escalation_reason(flags)

    if not needs:
        return None
    kind = "ecab" if ct_code == "emergency" else "cab"
    return {"kind": kind, "required_quorum": _cab_quorum(db, tid),
            "required_role_codes": list(DEFAULT_CAB_ROLES),
            "escalation_reason": escalation_reason}


def _exposure_escalation_reason(flags: dict) -> str:
    """Human-readable CAB escalation reason from the exposure flags, e.g.
    "CAB required: CI is internet-facing + PCI"."""
    bits = []
    if flags.get("internet_facing"):
        bits.append("internet-facing")
    if flags.get("pci"):
        bits.append("PCI")
    return ("CAB required: a downstream CI is " if flags.get("downstream") else "CAB required: CI is ") + " + ".join(bits)


def approval_detail(db: Session, tid: int, ticket_id: int,
                    kind: Optional[str] = None) -> Optional[dict]:
    """Full approval + vote tally for a ticket — the agent CAB read surface.

    Returns None when the ticket has no approval. Unlike the portal's
    `_approval_summary` (which hides voter identities from the requester), this
    lists every vote (who, decision, role, comment) plus quorum progress and the
    required CAB roles, so the agent ticket-detail view can show the board's
    state instead of just Approve/Reject buttons (flow #4).

    kind=None → the latest GATING approval (a change's closure sign-off is
    excluded so it never hides the CAB record); kind='closure' → that sign-off."""
    q = db.query(HDApproval).filter(HDApproval.tenant_id == tid, HDApproval.ticket_id == ticket_id)
    q = q.filter(HDApproval.kind == kind) if kind else q.filter(HDApproval.kind != "closure")
    ap = q.order_by(HDApproval.id.desc()).first()
    if ap is None:
        return None
    votes = db.query(HDApprovalVote).filter_by(approval_id=ap.id).all()
    # a chain's headline tally is the ACTIVE stage's (its quorum is mirrored on ap)
    live = [v for v in votes if not ap.stages or v.stage == ap.current_stage]
    approve_count = sum(1 for v in live if (v.decision or "") == "approve")
    reject_count = sum(1 for v in live if (v.decision or "") == "reject")
    codes = list(ap.required_role_codes or [])
    names = role_names(db, tid, codes + [v.approver_role for v in votes]
                       + [c for st in (ap.stages or []) for c in (st.get("role_codes") or [])])
    held = _roles_held(db, tid, [v for v in live if (v.decision or "") == "approve"]) if codes else set()
    # r12: a vote shows the approver's name, the email only when the account has none
    voters = {(v.approver or "").lower() for v in votes if v.approver}
    who = {(u.email or "").lower(): u.display_name or u.username for u in
           db.query(GRCUser).filter(func.lower(GRCUser.email).in_(voters)).all()} if voters else {}
    return {
        "id": ap.id, "kind": ap.kind, "state": ap.state,
        "current_stage": ap.current_stage,
        "stages": ([{**st, "role_names": [names[c] for c in st["role_codes"]]}
                    for st in _stage_progress(ap, votes)] if ap.stages else None),
        "required_quorum": ap.required_quorum,
        "required_role_codes": ap.required_role_codes,
        # the panel shows roles by name and ticks each one an approver has covered
        "required_roles": [{"code": c, "name": names[c], "met": c in held} for c in codes],
        "approve_count": approve_count, "reject_count": reject_count,
        "waiting_on": approver_resolve.waiting_on(db, tid, ap),
        "waiting_note": (ap.stages[ap.current_stage or 0].get("note") if ap.stages else None),
        "opened_at": ap.opened_at.isoformat() if ap.opened_at else None,
        "decided_at": ap.decided_at.isoformat() if ap.decided_at else None,
        "votes": [{
            "approver": v.approver,
            "approver_name": who.get((v.approver or "").lower()) or v.approver,
            "role": v.approver_role,
            "role_name": names.get(v.approver_role) if v.approver_role else None,
            "decision": v.decision,
            "comment": v.comment,
            "stage": v.stage,
            "at": v.created_at.isoformat() if getattr(v, "created_at", None) else None,
        } for v in votes],
    }


def _stage_progress(ap: HDApproval, votes: list) -> list:
    """Per-stage status for the panel: approved / pending / rejected / waiting."""
    cur, out = ap.current_stage or 0, []
    for i, st in enumerate(ap.stages):
        if i < cur or (i == cur and ap.state == "approved"):
            status = "approved"
        elif i == cur:
            status = ap.state  # pending | rejected | cancelled
        else:
            status = "waiting"
        out.append({
            "index": i, "role_codes": st.get("role_codes") or [], "users": st.get("users") or [],
            "label": st.get("label"), "note": st.get("note"),
            "quorum": max(1, int(st.get("quorum") or 1)), "status": status,
            "approve_count": sum(1 for v in votes if v.stage == i and v.decision == "approve"),
        })
    return out
