"""/admin/ai-usage/calls: CAIVA's own AI calls in depth (plan §8.25) - the request log, one call's detail, overview
trends, health per feature and per model, capture settings, and the two-level delete.

Metadata reads need what the AI usage page needs today (admin:users:view). Prompt and reply TEXT, text search,
deletion and the capture settings change need admin:settings:edit; every text view and every deletion writes an
audit row (never the text itself).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from grc.routers.admin_router import check_permission, get_tenant_db, require_permission

from . import calls, capture
from .customer import content, keys as K
from .customer.stats import RANGES
from .models import AIGuardrailEvent

VIEW = "admin:users:view"
EDIT = "admin:settings:edit"
router = APIRouter(prefix="/admin/ai-usage/calls", tags=["Administration - AI Usage"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)
MAX_DELETE_IDS = 1000
AUDIT_IDS = 5000               # ids listed in one deletion's audit row (the count is always exact)
VIEW_AUDIT_WINDOW = timedelta(minutes=5)   # re-opening the same call within this writes no second view row
Range = Literal["24h", "7d", "30d"]


def _tenant_id(db: Session) -> int:
    t = K.tenant_row(db)
    if t is None:
        raise HTTPException(404, "No tenant")
    return t.id


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt is not None and dt.tzinfo else dt


def _audit(request: Request, db: Session, user, action: str, rid, name: str, summary: str, before=None,
           after=None, rtype: str = "ai_call") -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=_tenant_id(db), user_id=user.id, action=action, resource_type=rtype,
                         resource_id=rid, resource_name=name, resource_url="/admin/ai-usage", summary=summary,
                         before=before, after=after, ip_address=request.client.host if request.client else None)


def _who(user) -> str:
    return getattr(user, "email", None) or getattr(user, "username", None) or f"user {user.id}"


# ─── filters ─────────────────────────────────────────────────────────────────

class CallFilter(BaseModel):
    """The request log's filters (query string of GET /calls, or the body of a bulk delete)."""
    model_config = ConfigDict(extra="forbid")

    range: Optional[Range] = "24h"
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    feature: Optional[str] = Field(None, max_length=80)
    module: Optional[str] = Field(None, max_length=100)
    model: Optional[str] = Field(None, max_length=150)
    user: Optional[str] = Field(None, max_length=150)
    outcome: Optional[Literal["ok", "error", "blocked"]] = None
    decision: Optional[Literal["allowed", "warned", "redacted", "blocked", "observed"]] = None
    q: Optional[str] = Field(None, max_length=100)
    content_q: Optional[str] = Field(None, max_length=200)     # prompt / reply text: administrators only


def _since(flt: CallFilter) -> Optional[datetime]:
    if flt.start is not None:
        return _naive(flt.start)
    return datetime.utcnow() - RANGES[flt.range][0] if flt.range in RANGES else None


def _where(db: Session, user, flt: CallFilter) -> list:
    f = calls.filters(since=_since(flt), until=_naive(flt.end), feature=flt.feature, module=flt.module,
                      model=flt.model, user=flt.user, outcome=flt.outcome, decision=flt.decision, q=flt.q)
    if flt.content_q and flt.content_q.strip():
        if not check_permission(user, db, EDIT):
            raise HTTPException(403, "Searching prompt and reply text is for administrators.")
        f.append(capture.search_filter(flt.content_q))
    return f


# ─── read ────────────────────────────────────────────────────────────────────

@router.get("", description="The call log (metadata; prompt and reply text only in the detail, for admins)")
def list_calls(range: Optional[Range] = "24h", start: Optional[datetime] = None, end: Optional[datetime] = None,
               feature: Optional[str] = Query(None, max_length=80), module: Optional[str] = Query(None, max_length=100),
               model: Optional[str] = Query(None, max_length=150), user: Optional[str] = Query(None, max_length=150),
               outcome: Optional[Literal["ok", "error", "blocked"]] = None,
               decision: Optional[Literal["allowed", "warned", "redacted", "blocked", "observed"]] = None,
               q: Optional[str] = Query(None, max_length=100), content_q: Optional[str] = Query(None, max_length=200),
               page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
               sort: str = Query("-occurred_at", max_length=20), db: Session = Depends(get_tenant_db),
               me=Depends(require_view)):
    flt = CallFilter(range=range, start=start, end=end, feature=feature, module=module, model=model, user=user,
                     outcome=outcome, decision=decision, q=q, content_q=content_q)
    out = calls.list_calls(db, _where(db, me, flt), page, page_size, sort)
    return {**out, "facets": calls.facets(db, _since(flt)), "capture": capture.settings_of(K.tenant_row(db))["capture"],
            "can_read_content": check_permission(me, db, EDIT)}


@router.get("/overview", description="Calls, errors, latency, tokens and cost over a range; top features, users, "
                                     "models; slowest calls and recent errors")
def overview(range: Range = "24h", metric: Literal["requests", "tokens", "cost"] = "requests",
             db: Session = Depends(get_tenant_db), me=Depends(require_view)):
    return calls.overview(db, range, metric)


@router.get("/health", description="Health of each AI feature and model from the last 15 minutes of calls")
def health(db: Session = Depends(get_tenant_db), me=Depends(require_view)):
    return calls.health(db)


# ─── settings ────────────────────────────────────────────────────────────────

class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture: StrictBool
    pii_mask: StrictBool
    payload_retention_days: int = Field(..., ge=K.PAYLOAD_RETENTION_MIN, le=K.PAYLOAD_RETENTION_MAX)
    retention_days: int = Field(K.RETENTION_DEFAULT, ge=capture.LOG_RETENTION_MIN, le=K.RETENTION_MAX)


def _settings_out(db: Session, me) -> dict:
    from .customer.health import THRESHOLDS
    return {**capture.settings_of(K.tenant_row(db)), "can_edit": check_permission(me, db, EDIT),
            "fixed": {"payload_retention_min_days": K.PAYLOAD_RETENTION_MIN,
                      "payload_retention_max_days": K.PAYLOAD_RETENTION_MAX,
                      "retention_min_days": capture.LOG_RETENTION_MIN, "retention_max_days": K.RETENTION_MAX,
                      "payload_cap_kb": content.PAYLOAD_CAP // 1024, "secrets_always_masked": True,
                      "health": THRESHOLDS, "not_captured": ["Pentest (passed through without the gateway)",
                                                             "Customer AI gateway (kept on its own page, per key)"]}}


@router.get("/settings")
def get_settings(db: Session = Depends(get_tenant_db), me=Depends(require_view)):
    return _settings_out(db, me)


@router.put("/settings")
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_tenant_db), me=Depends(require_edit)):
    t = K.tenant_row(db)
    before = capture.settings_of(t)
    after = capture.save_settings(t, body.capture, body.pii_mask, body.payload_retention_days, body.retention_days)
    _audit(request, db, me, "update", None, "AI call capture settings", "Changed the AI call capture settings",
           before, after, rtype="ai_call_settings")
    db.commit()
    return _settings_out(db, me)


# ─── one call ────────────────────────────────────────────────────────────────

def _call(db: Session, row_id: int) -> AIGuardrailEvent:
    e = db.query(AIGuardrailEvent).filter(*calls.scope(), AIGuardrailEvent.id == row_id).first()
    if e is None:
        raise HTTPException(404, "AI call not found")
    return e


@router.get("/{row_id}", description="Every logged field of one AI call; prompt and reply for admins")
def call_detail(row_id: int, request: Request, db: Session = Depends(get_tenant_db), me=Depends(require_view)):
    e = _call(db, row_id)
    out = calls.call_view(e, full=True)
    if not check_permission(me, db, EDIT):
        return {**out, "content_status": "restricted", "content": None}
    p = capture.get(db, e.id)
    if p is None:
        return {**out, "content_status": "deleted" if e.content_deleted_at else "not_captured", "content": None}
    if not _viewed_recently(db, me, e.id):
        _audit(request, db, me, "view", e.id, e.request_id or f"call {e.id}",
               f"Viewed the prompt and reply of AI call {e.id} ({out['feature_label']})")
        db.commit()
    return {**out, "content_status": "available", "content": content.view(p)}


def _viewed_recently(db: Session, me, call_id: int) -> bool:
    from grc.models import AuditLog
    return db.query(AuditLog.id).filter(
        AuditLog.user_id == me.id, AuditLog.action == "view", AuditLog.resource_type == "ai_call",
        AuditLog.resource_id == call_id, AuditLog.timestamp >= datetime.utcnow() - VIEW_AUDIT_WINDOW).first() is not None


def _deleted(request: Request, db: Session, me, ids: List[int], level: str) -> dict:
    """Audit a deletion: ids are the calls actually affected (for content, only those that had text)."""
    n = len(ids)
    what = "prompt and reply" if level == "content" else "call"
    _audit(request, db, me, "delete", ids[0] if n == 1 else None, f"{n} AI call(s)",
           f"Deleted the {what} of {n} AI call(s)",
           before={"level": level, "count": n, "call_ids": ids[:AUDIT_IDS], "ids_truncated": n > AUDIT_IDS})
    db.commit()
    return {"deleted": n, "level": level}


@router.delete("/{row_id}", description="Delete one call's prompt and reply (level=content) or the whole call "
                                        "(level=request). Cannot be undone")
def delete_call(row_id: int, request: Request, level: Literal["content", "request"] = "content",
                db: Session = Depends(get_tenant_db), me=Depends(require_edit)):
    e = _call(db, row_id)
    done = capture.delete(db, [e.id], level, _who(me), calls.scope())
    if not done:
        raise HTTPException(409, "This call has no stored prompt and reply.")
    return _deleted(request, db, me, done, level)


class BulkDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["content", "request"]
    ids: Optional[List[int]] = Field(None, min_length=1, max_length=MAX_DELETE_IDS)
    filter: Optional[CallFilter] = None
    expected: Optional[int] = Field(None, ge=0)     # with a filter: the count the admin confirmed


@router.post("/delete", description="Delete prompts and replies, or whole calls, for the selected ids or for "
                                    "everything the filter matches. Cannot be undone")
def delete_calls(body: BulkDelete, request: Request, db: Session = Depends(get_tenant_db), me=Depends(require_edit)):
    if (body.ids is None) == (body.filter is None):
        raise HTTPException(422, "Send either the call ids or a filter.")
    if body.ids is not None:
        ids = sorted(set(body.ids))
    else:
        if _since(body.filter) is None and body.expected is None:     # no range and no start: unbounded in time
            raise HTTPException(422, "A delete by filter with no time range needs the expected count.")
        ids = [i for (i,) in db.query(AIGuardrailEvent.id).filter(*_where(db, me, body.filter)).all()]
        if body.expected is not None and len(ids) != body.expected:
            raise HTTPException(409, f"The filter now matches {len(ids):,} calls, not the {body.expected:,} confirmed. "
                                     "Nothing was deleted; check the list and try again.")
    if not ids:
        return {"deleted": 0, "level": body.level}
    done = capture.delete(db, ids, body.level, _who(me), calls.scope())
    if not done:
        return {"deleted": 0, "level": body.level}
    return _deleted(request, db, me, done, body.level)
