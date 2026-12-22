"""Customer AI gateway management API (/ai-gateway): monitoring overview, health, request log, keys, routes,
settings. Read with assets:ai_governance:view; keys, routes and settings change with admin:settings:edit. A key is
answered in full exactly once (the create call); afterwards only its prefix and last four characters.
Captured prompt and reply text (plan §8.24) is read, searched and deleted only with admin:settings:edit; every
read and every deletion writes an audit row (never the text itself)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.routers.admin_router import check_permission, require_permission

from . import bypass, content, refusals
from . import keys as K
from . import stats
from .health import THRESHOLDS, health as route_health
from .limits import month_usage
from .models import AiGatewayKey, AiGatewayRequest, AiGatewayRoute

VIEW = "assets:ai_governance:view"
EDIT = "admin:settings:edit"
router = APIRouter(prefix="/ai-gateway", tags=["AI gateway"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)
ROUTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
MAX_ROUTES_PER_KEY = 200
MAX_DELETE_IDS = 1000
MAX_BULK_KEYS = 500
MAX_FALLBACKS = 5              # "If it fails, try" targets per route
AUDIT_IDS = 5000               # ids listed in one deletion's audit row (the count is always exact)
ACCOUNT = r"^(caiva|own|[0-9]{1,9})$"   # CAIVA's own model, any of the organization's own accounts, or one by id


def _tenant(db: Session) -> int:
    t = K.tenant_row(db)
    if t is None:
        raise HTTPException(404, "No tenant")
    return t.id


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt is not None and dt.tzinfo else dt


def _audit(request: Request, db: Session, user, tid: int, action: str, rtype: str, rid, name: str, summary: str,
           before=None, after=None) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type=rtype, resource_id=rid,
                         resource_name=name, resource_url="/ai/gateway", summary=summary, before=before, after=after,
                         ip_address=request.client.host if request.client else None)


# ─── monitoring ──────────────────────────────────────────────────────────────

@router.get("/overview", description="Requests, errors, latency, tokens and cost over a range")
def overview(range: Literal["24h", "7d", "30d"] = "24h",
             by: Optional[Literal["key", "model", "app", "user", "account"]] = None,
             metric: Literal["requests", "tokens", "cost"] = "requests",
             account: Optional[str] = Query(None, pattern=ACCOUNT), db: Session = Depends(get_db),
             user=Depends(require_view)):
    from grc.modules.ai_models.service import ensure_caiva
    tid = _tenant(db)
    ensure_caiva(db, tid)   # CAIVA's AI is built in (case 1a): ready from the gateway's first page
    return stats.overview(db, tid, range, by, metric, account=account)


@router.get("/own-usage", description="Your own AI accounts: calls, tokens and cost per account and per CAIVA key "
                                      "on it. Billed by your provider to you; not part of CAIVA's AI usage")
def own_usage(range: Literal["24h", "7d", "30d"] = "30d", db: Session = Depends(get_db), user=Depends(require_view)):
    now = datetime.utcnow()
    return {**stats.own_usage(db, _tenant(db), now - stats.RANGES[range][0], now), "range": range}


def _since(rng: Optional[str], start: Optional[datetime]) -> Optional[datetime]:
    if start is not None:
        return _naive(start)
    return datetime.utcnow() - stats.RANGES[rng][0] if rng in stats.RANGES else None


@router.get("/health", description="Health of each route, connection and model from the last 15 minutes of traffic")
def health(db: Session = Depends(get_db), user=Depends(require_view)):
    return route_health(db, _tenant(db))


@router.get("/bypass", description="PCs and programs that reached an AI provider's API directly, not through the "
                                    "gateway (from the AI network watch)")
def bypass_view(range: Literal["24h", "7d", "30d"] = "7d", db: Session = Depends(get_db), user=Depends(require_view)):
    now = datetime.utcnow()
    return {**bypass.view(db, _tenant(db), now - stats.RANGES[range][0], now), "range": range,
            "can_edit": check_permission(user, db, EDIT)}


class BypassFindings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    range: Literal["24h", "7d", "30d"] = "7d"


@router.post("/bypass/findings", description="Raise a finding on each PC for each provider it reached around the gateway")
def bypass_findings(body: BypassFindings, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    now = datetime.utcnow()
    found = bypass.rows(db, tid, now - stats.RANGES[body.range][0], now)
    written = bypass.raise_findings(db, tid, found) if found else 0
    hosts = sorted({r["host_id"] for r in found})
    _audit(request, db, user, tid, "create", "ai_gateway_bypass", None, "AI gateway bypass findings",
           f"Raised AI gateway bypass findings on {len(hosts)} machine(s)",
           after={"range": body.range, "findings": written, "host_asset_ids": hosts[:AUDIT_IDS]})
    db.commit()
    return {"findings": written, "pcs": len(hosts)}


class RequestFilter(BaseModel):
    """The request log's filters (query string of GET /requests, or the body of a bulk delete)."""
    model_config = ConfigDict(extra="forbid")

    range: Optional[Literal["24h", "7d", "30d"]] = "24h"
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    outcome: Optional[Literal["ok", "error", "blocked"]] = None
    key_id: Optional[int] = None
    app_tag: Optional[str] = Field(None, max_length=64)
    route: Optional[str] = Field(None, max_length=100)
    model: Optional[str] = Field(None, max_length=200)
    provider: Optional[str] = Field(None, max_length=32)
    error_class: Optional[str] = Field(None, max_length=40)
    endpoint: Optional[Literal["chat", "embeddings", "models"]] = None
    guardrail: Optional[Literal["allowed", "warned", "redacted", "blocked", "observed"]] = None
    q: Optional[str] = Field(None, max_length=100)
    content_q: Optional[str] = Field(None, max_length=200)     # prompt / reply text: administrators only
    host_id: Optional[int] = None                               # the calling PC / server (inventory asset)
    account: Optional[str] = Field(None, pattern=ACCOUNT)


def _where(db: Session, user, tid: int, flt: RequestFilter) -> list:
    since = _since(flt.range, flt.start)
    f = stats.request_filters(tid, since=since, until=_naive(flt.end), outcome=flt.outcome, key_id=flt.key_id,
                              app_tag=flt.app_tag, route=flt.route, model=flt.model, provider=flt.provider,
                              error_class=flt.error_class, endpoint=flt.endpoint, guardrail=flt.guardrail, q=flt.q,
                              host_id=flt.host_id, account=flt.account)
    if flt.content_q and flt.content_q.strip():
        if not check_permission(user, db, EDIT):
            raise HTTPException(403, "Searching prompt and reply text is for administrators.")
        f.append(content.search_filter(tid, flt.content_q))
    return f


@router.get("/requests", description="The request log (metadata; prompt and reply text only in the detail, admins)")
def requests(range: Optional[Literal["24h", "7d", "30d"]] = "24h", start: Optional[datetime] = None,
             end: Optional[datetime] = None, outcome: Optional[Literal["ok", "error", "blocked"]] = None,
             key_id: Optional[int] = None, app_tag: Optional[str] = Query(None, max_length=64),
             route: Optional[str] = Query(None, max_length=100), model: Optional[str] = Query(None, max_length=200),
             provider: Optional[str] = Query(None, max_length=32), error_class: Optional[str] = Query(None, max_length=40),
             endpoint: Optional[Literal["chat", "embeddings", "models"]] = None,
             guardrail: Optional[Literal["allowed", "warned", "redacted", "blocked", "observed"]] = None,
             q: Optional[str] = Query(None, max_length=100), content_q: Optional[str] = Query(None, max_length=200),
             host_id: Optional[int] = None, account: Optional[str] = Query(None, pattern=ACCOUNT),
             page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
             sort: str = Query("-created_at", max_length=20), db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    flt = RequestFilter(range=range, start=start, end=end, outcome=outcome, key_id=key_id, app_tag=app_tag, route=route,
                        model=model, provider=provider, error_class=error_class, endpoint=endpoint, guardrail=guardrail,
                        q=q, content_q=content_q, host_id=host_id, account=account)
    out = stats.list_requests(db, _where(db, user, tid, flt), page, page_size, sort, tid)
    cfg = K.settings_of(K.tenant_row(db))
    # The filter choices depend on the range only: sent with the first page (a new filter starts there), not when paging.
    facets = stats.facets(db, tid, _since(range, start)) if page == 1 else None
    return {**out, "facets": facets, "capture": cfg["capture"], "can_read_content": check_permission(user, db, EDIT)}


@router.get("/refusals", description="Calls refused before a route: bad, unknown, revoked or expired key, or a blocked "
                                     "PC. One row per PC, key prefix and reason per minute, with its count")
def refused(range: Optional[Literal["24h", "7d", "30d"]] = "24h", reason: Optional[Literal[tuple(refusals.REASONS)]] = None,
            key_id: Optional[int] = None, host_id: Optional[int] = None, q: Optional[str] = Query(None, max_length=100),
            page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), db: Session = Depends(get_db),
            user=Depends(require_view)):
    tid = _tenant(db)
    return {**refusals.listed(db, tid, _since(range, None), page, page_size, reason, key_id, host_id, q),
            "can_edit": check_permission(user, db, EDIT)}


@router.get("/blocked-pcs", description="PCs whose gateway calls are refused")
def blocked_pcs(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return {"items": refusals.blocked_list(db, tid), "can_edit": check_permission(user, db, EDIT)}


class BlockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_ip: Optional[str] = Field(None, max_length=45)
    host_id: Optional[int] = None
    note: Optional[str] = Field(None, max_length=300)


@router.post("/blocked-pcs", status_code=201, description="Block a PC (its address, and the inventory asset that has it)")
def block_pc(body: BlockIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        row = refusals.block(db, K.tenant_row(db).slug, tid, body.client_ip, body.host_id, body.note, _who(user))
    except ValueError as e:
        raise HTTPException(422, str(e))
    what = row.label or row.client_ip or f"asset {row.host_asset_id}"
    _audit(request, db, user, tid, "create", "ai_gateway_blocked_pc", row.id, what[:200],
           f"Blocked AI gateway calls from {what}", after={"client_ip": row.client_ip, "host_asset_id": row.host_asset_id,
                                                           "note": row.note})
    db.commit()
    return {"id": row.id}


@router.delete("/blocked-pcs/{block_id}", description="Unblock a PC")
def unblock_pc(block_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from .models import AiGatewayBlockedHost as B
    tid = _tenant(db)
    row = db.query(B).filter(B.tenant_id == tid, B.id == block_id).first()
    if row is None:
        raise HTTPException(404, "Not blocked")
    what = row.label or row.client_ip or f"asset {row.host_asset_id}"
    _audit(request, db, user, tid, "delete", "ai_gateway_blocked_pc", row.id, what[:200],
           f"Unblocked AI gateway calls from {what}", before={"client_ip": row.client_ip, "host_asset_id": row.host_asset_id})
    db.delete(row)
    db.commit()
    return {"deleted": 1}


def _request(db: Session, tid: int, row_id: int) -> AiGatewayRequest:
    r = db.query(AiGatewayRequest).filter(AiGatewayRequest.tenant_id == tid, AiGatewayRequest.id == row_id).first()
    if r is None:
        raise HTTPException(404, "Request not found")
    return r


@router.get("/requests/{row_id}", description="Every logged field of one request; prompt and reply for admins")
def request_detail(row_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    r = _request(db, tid, row_id)
    out = stats.request_view(r, full=True, hosts=stats.host_names(db, tid, [r.host_asset_id]),
                             accounts=stats.accounts(db, tid))
    if not check_permission(user, db, EDIT):
        return {**out, "content_status": "restricted", "content": None}
    p = content.get(db, tid, r.id)
    if p is None:
        return {**out, "content_status": "deleted" if r.content_deleted_at else "not_captured", "content": None}
    _audit(request, db, user, tid, "view", "ai_gateway_request", r.id, r.request_id,
           f"Viewed the prompt and reply of AI gateway request {r.request_id}")
    db.commit()
    return {**out, "content_status": "available", "content": content.view(p)}


def _who(user) -> str:
    return getattr(user, "email", None) or getattr(user, "username", None) or f"user {user.id}"


def _deleted(request: Request, db: Session, user, tid: int, ids: List[int], level: str) -> dict:
    """Audit what was actually removed: ids is what content.delete returned, not what was asked for."""
    n = len(ids)
    what = "prompt and reply" if level == "content" else "request"
    _audit(request, db, user, tid, "delete", "ai_gateway_request", ids[0] if n == 1 else None,
           f"{n} AI gateway request(s)", f"Deleted the {what} of {n} AI gateway request(s)",
           before={"level": level, "count": n, "request_ids": ids[:AUDIT_IDS], "ids_truncated": n > AUDIT_IDS})
    db.commit()
    return {"deleted": n, "level": level}


@router.delete("/requests/{row_id}", description="Delete one request's prompt and reply (level=content) or the "
                                                 "whole request (level=request). Cannot be undone")
def delete_request(row_id: int, request: Request, level: Literal["content", "request"] = "content",
                   db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    r = _request(db, tid, row_id)
    done = content.delete(db, tid, [r.id], level, _who(user))
    if not done:
        raise HTTPException(409, "This request has no stored prompt and reply.")
    return _deleted(request, db, user, tid, done, level)


class BulkDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["content", "request"]
    ids: Optional[List[int]] = Field(None, min_length=1, max_length=MAX_DELETE_IDS)
    filter: Optional[RequestFilter] = None
    expected: Optional[int] = Field(None, ge=0)     # with a filter: the count the admin confirmed


def _bounded(flt: RequestFilter) -> bool:
    """A filter that names its time window: a range sent explicitly (not the default) or a start."""
    return flt.start is not None or ("range" in flt.model_fields_set and flt.range is not None)


@router.post("/requests/delete", description="Delete prompts and replies, or whole requests, for the selected ids "
                                             "or for everything the filter matches. Cannot be undone")
def delete_requests(body: BulkDelete, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    if (body.ids is None) == (body.filter is None):
        raise HTTPException(422, "Send either the request ids or a filter.")
    if body.ids is not None:
        ids = sorted(set(body.ids))
    else:
        if not _bounded(body.filter) and body.expected is None:
            raise HTTPException(422, "A delete by filter needs a time range (range or start), or the expected count.")
        ids = [i for (i,) in db.query(AiGatewayRequest.id).filter(*_where(db, user, tid, body.filter)).all()]
        if body.expected is not None and len(ids) != body.expected:
            raise HTTPException(409, f"The filter now matches {len(ids):,} requests, not the {body.expected:,} confirmed. "
                                     "Nothing was deleted; check the list and try again.")
    if not ids:
        return {"deleted": 0, "level": body.level}
    return _deleted(request, db, user, tid, content.delete(db, tid, ids, body.level, _who(user)), body.level)


# ─── keys ────────────────────────────────────────────────────────────────────

class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    owner: Optional[str] = Field(None, max_length=200)            # the owner's name
    owner_type: Optional[Literal["person", "team", "app"]] = None
    owner_email: Optional[str] = Field(None, max_length=200)
    owner_team: Optional[str] = Field(None, max_length=120)
    owner_user_id: Optional[int] = None   # a person from Users: their name and e-mail are taken from their account
    app_tag: Optional[str] = Field(None, max_length=64)
    allowed_routes: Optional[List[str]] = Field(None, max_length=MAX_ROUTES_PER_KEY)   # null: every route of its account
    connection_id: Optional[int] = None  # its account: CAIVA's own model (1A) or one of yours (1B); null: from the routes
    budget_tokens: Optional[int] = Field(None, ge=1, le=10**13)
    budget_usd: Optional[float] = Field(None, gt=0, le=10**9)
    budget_mode: Literal["block", "alert"] = "block"
    rpm_limit: Optional[int] = Field(None, ge=1, le=1_000_000)
    tpm_limit: Optional[int] = Field(None, ge=1, le=10**10)
    max_concurrent: Optional[int] = Field(None, ge=1, le=10_000)
    max_output_tokens: Optional[int] = Field(None, ge=1, le=10**7)
    expires_at: Optional[datetime] = None
    capture: StrictBool = True           # store this key's prompts and replies (when the tenant captures)


EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email(v: Optional[str]) -> Optional[str]:
    v = (v or "").strip()
    if v and not EMAIL.match(v):
        raise HTTPException(422, f"'{v[:80]}' is not an e-mail address.")
    return v or None


def _account(db: Session, tid: int, conn_id: Optional[int], routes: Optional[List[str]]) -> Optional[int]:
    """The one AI account a key is bound to (owner 2026-12-14). Named: it must be this tenant's and every allowed
    route must be on it ("every model" then means every model of that account). Not named: the account of the
    routes when they share one; a key for every route with no account named stays unbound, as older keys are."""
    from grc.modules.ai_models.service import get as get_connection
    on = dict(db.query(AiGatewayRoute.name, AiGatewayRoute.connection_id).filter(AiGatewayRoute.tenant_id == tid))
    if conn_id is not None:
        if get_connection(db, tid, conn_id) is None:
            raise HTTPException(422, "Choose CAIVA's own model or one of your AI accounts.")
        other = [r for r in routes or [] if on.get(r) != conn_id]
        if other:
            raise HTTPException(422, f"The model '{other[0]}' is on another AI account. A key uses one account: "
                                     "make a separate key for the other one.")
        return conn_id
    found = {on.get(r) for r in routes or []}
    if len(found) > 1:
        raise HTTPException(422, "These models are on two AI accounts. A key uses one account: pick one.")
    return found.pop() if found else None


def _owner_user(db: Session, user_id: Optional[int]):
    """The active CAIVA user a key belongs to, or None. Raises 422 when the id is not one."""
    if user_id is None:
        return None
    from grc.models import GRCUser
    u = db.query(GRCUser).filter(GRCUser.id == user_id, GRCUser.is_active.isnot(False)).first()
    if u is None:
        raise HTTPException(422, "That owner is not an active user of this organization.")
    return u


def _clean(body: "KeyIn", db: Session, tid: int, current: Optional[int] = None) -> dict:
    """current: the key's account now (a change that names none keeps it)."""
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Name the key.")
    routes = None
    if body.allowed_routes is not None:
        routes = sorted({r.strip() for r in body.allowed_routes if r and r.strip()})
        known = {n for (n,) in db.query(AiGatewayRoute.name).filter(AiGatewayRoute.tenant_id == tid)}
        unknown = [r for r in routes if r not in known]
        if unknown:
            raise HTTPException(422, f"There is no route named '{unknown[0]}'.")
    conn_id = _account(db, tid, body.connection_id if body.connection_id is not None else current, routes)
    u = _owner_user(db, body.owner_user_id)
    owner = (u.display_name or u.username or u.email) if u else ((body.owner or "").strip() or None)
    return {"connection_id": conn_id, "name": name, "owner": owner, "owner_type": "person" if u else body.owner_type,
            "owner_email": (u.email if u else None) or _email(body.owner_email), "owner_user_id": u.id if u else None,
            "owner_team": (body.owner_team or "").strip() or (getattr(u, "department", None) if u else None) or None,
            "app_tag": (body.app_tag or "").strip() or None,
            "allowed_routes": routes, "budget_tokens": body.budget_tokens, "budget_usd": body.budget_usd,
            "budget_mode": body.budget_mode, "rpm_limit": body.rpm_limit, "tpm_limit": body.tpm_limit,
            "max_concurrent": body.max_concurrent, "max_output_tokens": body.max_output_tokens,
            "expires_at": _naive(body.expires_at), "capture": body.capture}


def _audited(k: AiGatewayKey) -> dict:
    return {f: (getattr(k, f).isoformat() if isinstance(getattr(k, f), datetime) else getattr(k, f))
            for f in ("name", "owner", "owner_type", "owner_email", "owner_team", "owner_user_id", "app_tag", "allowed_routes", "connection_id",
                      "budget_tokens", "budget_usd", "budget_mode",
                      "rpm_limit", "tpm_limit", "max_concurrent", "max_output_tokens", "expires_at", "key_prefix",
                      "capture")}


def _key(db: Session, tid: int, key_id: int) -> AiGatewayKey:
    k = db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid, AiGatewayKey.id == key_id).first()
    if k is None:
        raise HTTPException(404, "Key not found")
    return k


@router.get("/keys")
def list_keys(db: Session = Depends(get_db), user=Depends(require_view)):
    from grc.modules.ai_models.service import ensure_caiva
    tid = _tenant(db)
    ensure_caiva(db, tid)   # so the first key can already be given the built-in route
    return {"keys": stats.keys_listed(db, tid), "can_edit": check_permission(user, db, EDIT)}


def _issue(request: Request, db: Session, user, tid: int, slug: str, fields: dict) -> dict:
    """Make one key and its audit row (not committed). The answer holds the key, once; only its digest is stored."""
    if fields["expires_at"] is not None and fields["expires_at"] <= datetime.utcnow():
        raise HTTPException(422, "The expiry date must be in the future.")
    raw = K.new_key(slug)
    prefix, last4 = K.display(raw)
    k = AiGatewayKey(tenant_id=tid, key_hash=K.digest(raw), key_prefix=prefix, key_last4=last4, created_by=user.id,
                     **fields)
    db.add(k)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_gateway_key", k.id, k.name, f"Created the AI gateway key {k.name}",
           after=_audited(k))
    return {**stats.key_view(k, accts=stats.accounts(db, tid)), "key": raw}


@router.post("/keys", status_code=201, description="Create a key. The answer holds the key once; it is not stored")
def create_key(body: KeyIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    out = _issue(request, db, user, tid, K.tenant_row(db).slug, _clean(body, db, tid))
    db.commit()
    return out


class Owner(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    email: Optional[str] = Field(None, max_length=200)
    team: Optional[str] = Field(None, max_length=120)
    owner_type: Literal["person", "team", "app"] = "person"


class BulkKeys(BaseModel):
    """One key per owner, all with the same routes, monthly budget, rate limits, expiry and capture."""
    model_config = ConfigDict(extra="forbid")
    owners: List[Owner] = Field(..., min_length=1, max_length=MAX_BULK_KEYS)
    app_tag: Optional[str] = Field(None, max_length=64)
    allowed_routes: Optional[List[str]] = Field(None, max_length=MAX_ROUTES_PER_KEY)
    connection_id: Optional[int] = None
    budget_tokens: Optional[int] = Field(None, ge=1, le=10**13)
    budget_usd: Optional[float] = Field(None, gt=0, le=10**9)
    budget_mode: Literal["block", "alert"] = "block"
    rpm_limit: Optional[int] = Field(None, ge=1, le=1_000_000)
    tpm_limit: Optional[int] = Field(None, ge=1, le=10**10)
    max_concurrent: Optional[int] = Field(None, ge=1, le=10_000)
    max_output_tokens: Optional[int] = Field(None, ge=1, le=10**7)
    expires_at: Optional[datetime] = None
    capture: StrictBool = True


@router.post("/keys/bulk", status_code=201, description="Issue one key per person, team or app with shared settings. "
                                                        "The answer holds each key once; they are not stored")
def bulk_keys(body: BulkKeys, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    shared = body.model_dump(exclude={"owners"})
    slug = K.tenant_row(db).slug
    # every line is checked before any key is made: one bad line issues none
    rows = [_clean(KeyIn(name=o.name, owner=o.name, owner_type=o.owner_type, owner_email=o.email, owner_team=o.team,
                         **shared), db, tid) for o in body.owners]
    out = [_issue(request, db, user, tid, slug, fields) for fields in rows]
    db.commit()
    return {"keys": out, "count": len(out)}


@router.put("/keys/{key_id}")
def update_key(key_id: int, body: KeyIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    k = _key(db, tid, key_id)
    if k.revoked_at is not None:
        raise HTTPException(409, "A revoked key cannot be changed.")
    before = _audited(k)
    for f, v in _clean(body, db, tid, k.connection_id).items():
        setattr(k, f, v)
    _audit(request, db, user, tid, "update", "ai_gateway_key", k.id, k.name, f"Changed the AI gateway key {k.name}",
           before, _audited(k))
    db.commit()
    return stats.key_view(k, month_usage(db, tid, [k.id]).get(k.id), accts=stats.accounts(db, tid))


@router.post("/keys/{key_id}/revoke", description="Revoke a key at once (cannot be undone)")
def revoke_key(key_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    k = _key(db, tid, key_id)
    if k.revoked_at is None:
        k.revoked_at, k.revoked_by = datetime.utcnow(), user.id
        _audit(request, db, user, tid, "revoke", "ai_gateway_key", k.id, k.name, f"Revoked the AI gateway key {k.name}",
               before=_audited(k))
        db.commit()
    return stats.key_view(k, accts=stats.accounts(db, tid))


@router.delete("/keys/{key_id}", description="Delete a revoked key from the list (its calls stay in the request log)")
def delete_key(key_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from .models import AiGatewayKeyUsage, AiGatewayReservation
    tid = _tenant(db)
    k = _key(db, tid, key_id)
    if k.revoked_at is None:   # a live key is revoked first, so no app loses it by a slip
        raise HTTPException(409, "Revoke the key before deleting it.")
    for M in (AiGatewayKeyUsage, AiGatewayReservation):
        db.query(M).filter(M.key_id == k.id).delete(synchronize_session=False)
    _audit(request, db, user, tid, "delete", "ai_gateway_key", k.id, k.name, f"Deleted the AI gateway key {k.name}",
           before=_audited(k))
    db.delete(k)
    db.commit()
    return {"deleted": key_id}


# ─── routes ──────────────────────────────────────────────────────────────────

class RouteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., max_length=100)
    connection_id: int
    model: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=300)
    max_output_tokens: Optional[int] = Field(None, ge=1, le=10**7)
    enabled: StrictBool = True


def _route_fields(body: RouteIn, db: Session, tid: int) -> dict:
    from grc.modules.ai_models.service import get as get_connection
    name, model = body.name.strip(), body.model.strip()
    if not ROUTE_NAME.match(name):
        raise HTTPException(422, "A route name starts with a letter or digit and uses letters, digits and . _ : / - "
                                 "(up to 100 characters).")
    if not model or any(ch.isspace() for ch in model):
        raise HTTPException(422, "Enter the model name (no spaces).")
    if get_connection(db, tid, body.connection_id) is None:
        raise HTTPException(422, "Choose one of your AI provider accounts.")
    return {"name": name, "connection_id": body.connection_id, "model": model,
            "description": (body.description or "").strip() or None, "max_output_tokens": body.max_output_tokens,
            "enabled": body.enabled}


def _route(db: Session, tid: int, route_id: int) -> AiGatewayRoute:
    r = db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.id == route_id).first()
    if r is None:
        raise HTTPException(404, "Route not found")
    return r


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another route already has this name.")


def _route_out(db: Session, tid: int, route_id: int) -> dict:
    return next(r for r in stats.routes_listed(db, tid) if r["id"] == route_id)


@router.get("/routes")
def list_routes(db: Session = Depends(get_db), user=Depends(require_view)):
    from grc.modules.ai_models.adapters import PROVIDERS
    from grc.modules.ai_models.service import ensure_caiva, listed
    tid = _tenant(db)
    ensure_caiva(db, tid)   # CAIVA's AI is built in (case 1a): its route is there before anyone adds one
    return {"routes": stats.routes_listed(db, tid), "can_edit": check_permission(user, db, EDIT),
            "connections": [{"id": c.id, "name": c.name, "provider": c.provider,
                             "provider_label": PROVIDERS.get(c.provider, c.provider), "models": list(c.models or []), "source": c.source}
                            for c in listed(db, tid)]}


@router.post("/routes", status_code=201)
def create_route(body: RouteIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    fields = _route_fields(body, db, tid)
    if db.query(AiGatewayRoute.id).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.name == fields["name"]).first():
        raise HTTPException(409, "Another route already has this name.")
    r = AiGatewayRoute(tenant_id=tid, created_by=user.id, **fields)
    db.add(r)
    db.flush()
    _audit(request, db, user, tid, "create", "ai_gateway_route", r.id, r.name, f"Added the AI gateway route {r.name}",
           after=fields)
    _commit(db)
    return _route_out(db, tid, r.id)


@router.put("/routes/{route_id}")
def update_route(route_id: int, body: RouteIn, request: Request, db: Session = Depends(get_db),
                 user=Depends(require_edit)):
    tid = _tenant(db)
    r = _route(db, tid, route_id)
    fields = _route_fields(body, db, tid)
    before = {f: getattr(r, f) for f in fields}
    if fields["name"] != r.name:
        if db.query(AiGatewayRoute.id).filter(AiGatewayRoute.tenant_id == tid, AiGatewayRoute.name == fields["name"]).first():
            raise HTTPException(409, "Another route already has this name.")
        for k in db.query(AiGatewayKey).filter(AiGatewayKey.tenant_id == tid, AiGatewayKey.allowed_routes.isnot(None)):
            if r.name in (k.allowed_routes or []):     # keys keep access under the new name
                k.allowed_routes = sorted({fields["name"] if n == r.name else n for n in k.allowed_routes})
    if r.fallbacks and _side(db, tid, fields["connection_id"]) != _side(db, tid, r.connection_id):
        raise HTTPException(422, "This route has backups on the other side (CAIVA's own model or your own AI "
                                 "accounts). Clear its 'If it fails, try' list first.")
    for f, v in fields.items():
        setattr(r, f, v)
    _audit(request, db, user, tid, "update", "ai_gateway_route", r.id, r.name, f"Changed the AI gateway route {r.name}",
           before, fields)
    _commit(db)
    return _route_out(db, tid, r.id)


class FallbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_id: int
    model: str = Field(..., min_length=1, max_length=200)


class FallbacksIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targets: List[FallbackIn] = Field(default_factory=list, max_length=MAX_FALLBACKS)
    balance: Optional[Literal["off", "even", "fastest"]] = None   # None: leave as it is


def _side(db: Session, tid: int, conn_id: Optional[int]) -> Optional[str]:
    """caiva (CAIVA's own model) | own (one of the organization's accounts) | None (no such account)."""
    from grc.modules.ai_models.models import CAIVA_SOURCE
    from grc.modules.ai_models.service import get as get_connection
    c = get_connection(db, tid, conn_id) if conn_id is not None else None
    return None if c is None else "caiva" if c.source == CAIVA_SOURCE else "own"


def _fallbacks(db: Session, tid: int, r: AiGatewayRoute, targets: List[FallbackIn]) -> Optional[List[dict]]:
    """The route's "If it fails, try" list, checked: each an account + model of one of the tenant's routes, on the
    same side as the route (owner rule: CAIVA's own model and your own AI accounts never mix, failover included),
    not the route's own model, no repeats. The proxy checks the side again on every call (proxy._backups)."""
    side = _side(db, tid, r.connection_id)
    routed = set(db.query(AiGatewayRoute.connection_id, AiGatewayRoute.model).filter(AiGatewayRoute.tenant_id == tid))
    out: List[dict] = []
    for t in targets:
        model = t.model.strip()
        if (t.connection_id, model) == (r.connection_id, r.model):
            raise HTTPException(422, f"'{model}' is this route's own model: choose another model as its backup.")
        if any((o["connection_id"], o["model"]) == (t.connection_id, model) for o in out):
            raise HTTPException(422, f"'{model}' is in the list twice.")
        other = _side(db, tid, t.connection_id)
        if other is None:
            raise HTTPException(422, "Choose CAIVA's own model or one of your AI accounts.")
        if other != side:
            raise HTTPException(422, "CAIVA's own model can only fall back to CAIVA's own model, and your own AI "
                                     "accounts only to your own AI accounts.")
        if (t.connection_id, model) not in routed:
            raise HTTPException(422, f"'{model}' is not a model of that account: tick it in the account first.")
        out.append({"connection_id": t.connection_id, "model": model})
    return out or None


@router.put("/routes/{route_id}/fallbacks", description="Set the route's 'If it fails, try' list: backup account + "
                                                        "model pairs, in order, on the same side as the route")
def put_fallbacks(route_id: int, body: FallbacksIn, request: Request, db: Session = Depends(get_db),
                  user=Depends(require_edit)):
    tid = _tenant(db)
    r = _route(db, tid, route_id)
    before = {"fallbacks": r.fallbacks, "balance": r.balance}
    r.fallbacks = _fallbacks(db, tid, r, body.targets)
    if body.balance is not None:
        r.balance = None if body.balance == "off" else body.balance
    if not r.fallbacks:
        r.balance = None          # nothing to spread over
    _audit(request, db, user, tid, "update", "ai_gateway_route", r.id, r.name,
           f"Changed what the AI gateway route {r.name} tries if it fails", before,
           {"fallbacks": r.fallbacks, "balance": r.balance})
    db.commit()
    return _route_out(db, tid, r.id)


@router.delete("/routes/{route_id}")
def delete_route(route_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    r = _route(db, tid, route_id)
    _audit(request, db, user, tid, "delete", "ai_gateway_route", r.id, r.name, f"Deleted the AI gateway route {r.name}",
           before={"name": r.name, "connection_id": r.connection_id, "model": r.model})
    db.delete(r)
    db.commit()
    return {"deleted": route_id}


@router.post("/routes/{route_id}/test", description="One real 1-token request to the route's model")
def test_route(route_id: int, db: Session = Depends(get_db), user=Depends(require_edit)):
    from grc.modules.ai_models.service import get as get_connection, test
    tid = _tenant(db)
    r = _route(db, tid, route_id)
    c = get_connection(db, tid, r.connection_id)
    if c is None:
        return {"ok": False, "message": "The route's model connection no longer exists.", "model": r.model,
                "latency_ms": None}
    return test(c, r.model)


# ─── settings ────────────────────────────────────────────────────────────────

class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture: StrictBool
    pii_mask: StrictBool
    retention_days: int = Field(..., ge=K.RETENTION_MIN, le=K.RETENTION_MAX)
    payload_retention_days: int = Field(..., ge=K.PAYLOAD_RETENTION_MIN, le=K.PAYLOAD_RETENTION_MAX)


class AlertsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_pcts: List[int]
    spike_min_calls: int
    spike_error_pct: int
    spike_window_min: int
    health_degraded_pct: int
    health_down_pct: int


def _settings_out(db: Session, user) -> dict:
    return {**K.settings_of(K.tenant_row(db)), "can_edit": check_permission(user, db, EDIT),
            "alerts": K.alerts_of(K.tenant_row(db)), "alert_defaults": K.ALERT_DEFAULTS,
            "fixed": {"retention_min_days": K.RETENTION_MIN, "retention_max_days": K.RETENTION_MAX,
                      "payload_retention_min_days": K.PAYLOAD_RETENTION_MIN,
                      "payload_retention_max_days": K.PAYLOAD_RETENTION_MAX,
                      "payload_cap_kb": content.PAYLOAD_CAP // 1024, "secrets_always_masked": True,
                      "health": THRESHOLDS, "budget_alert_thresholds": list(K.BUDGET_THRESHOLDS),
                      "budget_period": "calendar month (UTC)",
                      "error_spike": {"min_requests": K.SPIKE_MIN_REQUESTS, "error_rate": K.SPIKE_ERROR_RATE,
                                      "window_minutes": K.SPIKE_WINDOW_MIN, "cooldown_minutes": K.SPIKE_COOLDOWN_MIN},
                      "guardrail_feature": "customer_gateway"}}


@router.put("/settings/alerts")
def put_alerts(body: AlertsIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    t = K.tenant_row(db)
    before = K.alerts_of(t)
    try:
        after = K.save_alerts(t, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))
    _audit(request, db, user, tid, "update", "ai_gateway_settings", None, "AI gateway alert rules",
           "Changed the AI gateway alert and health rules", before, after)
    db.commit()
    return _settings_out(db, user)


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user=Depends(require_view)):
    return _settings_out(db, user)


@router.put("/settings")
def put_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    t = K.tenant_row(db)
    before = K.settings_of(t)
    after = K.save_settings(t, body.capture, body.pii_mask, body.retention_days, body.payload_retention_days)
    _audit(request, db, user, tid, "update", "ai_gateway_settings", None, "AI gateway settings",
           "Changed the AI gateway settings", before, after)
    db.commit()
    return _settings_out(db, user)
