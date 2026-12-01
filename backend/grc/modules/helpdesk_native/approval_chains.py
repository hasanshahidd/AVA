"""Multi-step approval chains: admin CRUD (/helpdesk/admin/approval-chains) and the
approve-from-email endpoints (/helpdesk/approval-links/*).

The engine itself lives in approvals.py (chain match on open, stage progression,
token issue/verify); this module is only the HTTP surface.
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from ...models import GRCUser, HDApprovalChain, HDTicket, get_db
from ...routers.auth_router import require_auth
from . import approval_chain_rules, approvals, sla, tickets
from .audit import hd_audit
from .common import current_user_email, iso, require_settings_manage, require_settings_view, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk approval chains (native)"])


class StageIn(BaseModel):
    role_codes: List[str] = Field(default_factory=list, max_length=20)
    users: List[str] = Field(default_factory=list, max_length=50)
    quorum: int = Field(1, ge=1, le=50)

    @model_validator(mode="after")
    def _clean(self):
        self.role_codes = [r.strip()[:60] for r in self.role_codes if r and r.strip()]
        self.users = [u.strip().lower()[:255] for u in self.users if u and u.strip()]
        if not self.role_codes and not self.users:
            raise ValueError("each stage needs at least one approver role or user")
        return self


class ChainIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    process: Literal["change", "service_request"]
    change_type: Optional[str] = Field(None, max_length=20)
    request_category: Optional[str] = Field(None, max_length=100)
    stages: List[StageIn] = Field(..., min_length=1, max_length=10)
    enabled: bool = True


def _row(c: HDApprovalChain) -> dict:
    return {"id": c.id, "name": c.name, "process": c.process, "change_type": c.change_type,
            "request_category": c.request_category, "stages": c.stages,
            "enabled": c.enabled is not False, "updated_at": iso(c.updated_at)}


def _apply(c: HDApprovalChain, body: ChainIn) -> None:
    c.name, c.process, c.enabled = body.name.strip(), body.process, body.enabled
    c.change_type = (body.change_type or "").strip().lower() or None
    c.request_category = (body.request_category or "").strip() or None
    c.stages = [s.model_dump() for s in body.stages]


def _get(db: Session, tid: int, cid: int) -> HDApprovalChain:
    c = db.query(HDApprovalChain).filter(HDApprovalChain.id == cid, HDApprovalChain.tenant_id == tid).first()
    if c is None:
        raise HTTPException(status_code=404, detail="approval chain not found")
    return c


@router.get("/admin/approval-chains")
def list_chains(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    rows = (db.query(HDApprovalChain).filter(HDApprovalChain.tenant_id == tid)
            .order_by(HDApprovalChain.process, HDApprovalChain.name).all())
    return {"chains": [{**_row(c), "problem": _problem(db, tid, c)} for c in rows]}


def _problem(db: Session, tid: int, c: HDApprovalChain) -> Optional[str]:
    """Why a saved chain can't work (e.g. saved before validation existed), else None."""
    try:
        stages = [StageIn(**st).model_dump() for st in (c.stages or [])]
        if not stages:
            return "This chain has no stages."
        approval_chain_rules.validate(db, tid, stages, c.enabled is not False)
    except HTTPException as e:
        return str(e.detail).replace("This chain can't be enabled: ", "")
    except ValueError:
        return "A stage has no approvers."
    return None


@router.get("/admin/approval-chains/options")
def chain_options(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    """What the chain form's pickers offer: Governance roles and active users."""
    tid = tenant_id(db)
    return {"roles": approval_chain_rules.role_options(db, tid), "users": approval_chain_rules.user_options(db)}


@router.post("/admin/approval-chains")
def create_chain(body: ChainIn, db: Session = Depends(get_db), actor: str = Depends(current_user_email),
                 _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    approval_chain_rules.validate(db, tid, [s.model_dump() for s in body.stages], body.enabled)
    c = HDApprovalChain(tenant_id=tid)
    _apply(c, body)
    db.add(c)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="approval_chain.create", entity="approval_chain",
             entity_id=c.id, after={"process": c.process, "stages": len(c.stages)})
    db.commit()
    return {"ok": True, "chain": _row(c)}


@router.put("/admin/approval-chains/{cid}")
def update_chain(cid: int, body: ChainIn, db: Session = Depends(get_db), actor: str = Depends(current_user_email),
                 _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    c = _get(db, tid, cid)
    approval_chain_rules.validate(db, tid, [s.model_dump() for s in body.stages], body.enabled)
    before = {"process": c.process, "stages": len(c.stages or []), "enabled": c.enabled}
    _apply(c, body)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="approval_chain.update", entity="approval_chain",
             entity_id=c.id, before=before,
             after={"process": c.process, "stages": len(c.stages), "enabled": c.enabled})
    db.commit()
    return {"ok": True, "chain": _row(c)}


@router.delete("/admin/approval-chains/{cid}")
def delete_chain(cid: int, db: Session = Depends(get_db), actor: str = Depends(current_user_email),
                 _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    c = _get(db, tid, cid)
    db.delete(c)  # open approvals keep their own stage snapshot
    hd_audit(db, tenant_id=tid, actor_email=actor, action="approval_chain.delete", entity="approval_chain",
             entity_id=cid)
    db.commit()
    return {"ok": True}


# ─── approve from email ───────────────────────────────────────────────────────
# Gate = signed in (require_auth) AND the token's approver is this exact user AND
# they are still an approver for the active stage (checked again in cast_vote).
class LinkBody(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)


class LinkVoteBody(LinkBody):
    decision: Literal["approve", "reject"]
    comment: Optional[str] = Field(None, max_length=2000)


@router.post("/approval-links/lookup")
def link_lookup(body: LinkBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = tenant_id(db)
    row, ap = approvals.resolve_token(db, tid, body.token, user.email)
    t = db.query(HDTicket).filter(HDTicket.id == ap.ticket_id, HDTicket.tenant_id == tid).first()
    return {"approval_id": ap.id, "kind": ap.kind, "stage": row.stage + 1, "stages": len(ap.stages or []),
            "quorum": ap.required_quorum, "expires_at": iso(row.expires_at),
            "ticket": {"name": str(ap.ticket_id), "subject": t.subject if t else None,
                       "description": t.description if t else None, "process": t.process if t else None,
                       "requested_by": t.raised_by if t else None}}


@router.post("/approval-links/vote")
def link_vote(body: LinkVoteBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = tenant_id(db)
    ap = approvals.vote_by_token(db, tid, body.token, user.email, body.decision, body.comment)
    t = db.query(HDTicket).filter(HDTicket.id == ap.ticket_id, HDTicket.tenant_id == tid).first()
    if t is not None and ap.state in ("approved", "rejected"):
        try:
            sla.recompute(db, t, prev_status_category=t.status_category)
        except Exception:  # noqa: BLE001 — SLA resume must never fail the vote
            pass
    hd_audit(db, tenant_id=tid, actor_email=user.email, action=f"approval.email_vote.{body.decision}",
             entity="approval", entity_id=ap.id, after={"state": ap.state, "stage": ap.current_stage})
    db.commit()
    tickets.emit_change_approved(db, tid, t, "pending")  # r18-api webhook (a link only votes on an open approval)
    return {"ok": True, "state": ap.state}
