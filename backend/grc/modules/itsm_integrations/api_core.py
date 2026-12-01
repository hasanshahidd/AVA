"""REST API plumbing shared by every module's public API (r18-api): JSON errors, API-key auth with scopes and a
service user, write auditing with the key name, Idempotency-Key replay and keyset (cursor) pagination.

A module builds its own FastAPI sub-app, calls install_errors(app), protects each route with
Depends(need("<object>:<read|write>")) (objects and their RBAC permissions live in service.API_OBJECTS) and wraps
POST bodies in idempotent(ctx, body, run). See public_api.py for the Help Desk API built on it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from grc.models import GRCUser, get_db
from grc.modules.helpdesk_native import team_scope
from grc.modules.helpdesk_native.audit import hd_audit
from grc.modules.helpdesk_native.common import tenant_id

from . import service
from .models import ItsmApiIdempotency

logger = logging.getLogger(__name__)

PAGE_DEFAULT, PAGE_MAX = 25, 100
IDEM_TTL = timedelta(hours=24)
_EPOCH = datetime(1970, 1, 1)
_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
          409: "conflict", 410: "gone", 422: "validation_error", 429: "rate_limited"}


# ── errors ──────────────────────────────────────────────────────────────────

class ApiError(HTTPException):
    def __init__(self, status: int, message: str, code: Optional[str] = None, headers: Optional[dict] = None):
        super().__init__(status_code=status, detail=message, headers=headers)
        self.code = code


def _error(status: int, code: str, message: str, headers=None, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "status": status, **extra}}, status,
                        headers=headers)


async def _http_error(request: Request, exc: HTTPException):
    detail = exc.detail
    msg = detail if isinstance(detail, str) else "The request was refused."
    extra = {} if isinstance(detail, str) or detail is None else {"details": detail}
    return _error(exc.status_code, getattr(exc, "code", None) or _CODES.get(exc.status_code, "error"), msg,
                  getattr(exc, "headers", None), **extra)


async def _validation_error(request: Request, exc: RequestValidationError):
    details = [{"field": ".".join(str(p) for p in e.get("loc", ())[1:]), "message": e.get("msg")}
               for e in exc.errors()]
    return _error(422, "validation_error", "Some fields are missing or not valid.", details=details)


async def _server_error(request: Request, exc: Exception):
    logger.exception("helpdesk api v1: unhandled error on %s %s", request.method, request.url.path)
    return _error(500, "internal_error", "Something went wrong on our side. Try again; if it keeps failing, "
                                         "contact your administrator.")


def soft(res: Any) -> Any:
    """The Help Desk's soft {ok: false, error} answers as real errors."""
    if isinstance(res, dict) and res.get("ok") is False:
        err = str(res.get("error") or "Refused.")
        raise ApiError(404 if err == "not found" else 409, "Not found." if err == "not found" else err)
    return res


# ── auth ────────────────────────────────────────────────────────────────────

@dataclass
class Ctx:
    db: Session
    tid: int
    key: Any
    user: GRCUser
    request: Request

    @property
    def actor(self) -> str:
        return self.user.email

    def has(self, scope: str) -> bool:
        return scope in (self.key.scopes or [])


_KEY_ERRORS = {"invalid_key": (401, "Missing, wrong or revoked API key."),
               "expired": (401, "This API key has expired. Create a new one."),
               "ip_not_allowed": (403, "This API key can't be used from this IP address.")}


def need(scope: Optional[str]) -> Callable[..., Ctx]:
    """Dependency: a live REST key for this tenant with `scope` (None = any REST key), whose service user
    holds the scope's permission. Binds the user's team scope for the request."""
    def dep(request: Request, db: Session = Depends(get_db),
            x_api_key: Optional[str] = Header(None, alias="X-API-Key", description="Your API key.")) -> Ctx:
        from .router import _rate  # lazy: router.py is the admin + intake surface

        key, why = service.lookup(db, x_api_key, service.client_ip(request))
        tid = tenant_id(db)
        if key is None or key.tenant_id != tid:
            status, msg = _KEY_ERRORS.get(why or "invalid_key", _KEY_ERRORS["invalid_key"])
            raise ApiError(status, msg, why or "invalid_key")
        _rate(key.id)
        if not key.acting_as:
            raise ApiError(403, "This key is for ticket or alert intake. Create a key with REST API access.")
        if scope and scope not in (key.scopes or []):
            raise ApiError(403, f"This key doesn't have the {scope} scope.", "insufficient_scope")
        user = service.active_user(db, key.acting_as)
        if user is None:
            raise ApiError(403, f"The key's service user {key.acting_as} is no longer active.")
        perm = service.scope_permission(scope) if scope else None
        if perm and not service.user_may(db, user, perm):
            raise ApiError(403, f"The key's service user no longer has {perm}.")
        team_scope.bind(db, team_scope.for_user(db, tid, user))
        return Ctx(db, tid, key, user, request)
    dep.api_scope = scope or "any REST key"  # read by the OpenAPI document (x-scope)
    return dep


def audit(ctx: Ctx, action: str, entity: str, entity_id: Any, **after) -> None:
    hd_audit(ctx.db, tenant_id=ctx.tid, actor_email=ctx.actor, action=f"api.{action}", entity=entity,
             entity_id=entity_id, request=ctx.request,
             after={"key_name": ctx.key.name, "key_id": ctx.key.id,  # not "api_key": hd_audit redacts that
                    "ip": service.client_ip(ctx.request), **after})
    ctx.db.commit()


# ── idempotency ─────────────────────────────────────────────────────────────

def idempotent(ctx: Ctx, body: Any, run: Callable[[], Tuple[int, Any]]) -> JSONResponse:
    """Run a POST once per (key, Idempotency-Key): a retry with the same body replays the stored answer."""
    k = (ctx.request.headers.get("idempotency-key") or "").strip()
    if not k:
        status, payload = run()
        return JSONResponse(jsonable_encoder(payload), status)
    if len(k) > 255:
        raise ApiError(400, "Idempotency-Key is at most 255 characters.")
    db, M = ctx.db, ItsmApiIdempotency
    h = hashlib.sha256(f"{ctx.request.method} {ctx.request.url.path}\n"
                       f"{json.dumps(body, sort_keys=True, default=str)}".encode()).hexdigest()
    db.query(M).filter(M.key_id == ctx.key.id, M.created_at < datetime.utcnow() - IDEM_TTL).delete()
    row = M(tenant_id=ctx.tid, key_id=ctx.key.id, idem_key=k, request_hash=h)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        prev = db.query(M).filter(M.key_id == ctx.key.id, M.idem_key == k).first()
        if prev is None or prev.request_hash != h:
            raise ApiError(422, "This Idempotency-Key was already used with a different request.",
                           "idempotency_key_reused")
        if prev.status_code is None:
            raise ApiError(409, "A request with this Idempotency-Key is still running.", "idempotency_in_progress")
        return JSONResponse(prev.response, prev.status_code, headers={"Idempotent-Replayed": "true"})
    rid = row.id
    try:
        status, payload = run()
        payload = jsonable_encoder(payload)
    except Exception:
        db.rollback()
        db.query(M).filter(M.id == rid).delete()  # a failed request may be retried with the same key
        db.commit()
        raise
    db.query(M).filter(M.id == rid).update({M.status_code: status, M.response: payload})
    db.commit()
    return JSONResponse(payload, status)


# ── cursor pagination ───────────────────────────────────────────────────────

def _enc(sort: str, value: Any, rid: int) -> str:
    v = value.isoformat() if isinstance(value, datetime) else value
    return base64.urlsafe_b64encode(json.dumps([sort, v, rid]).encode()).decode().rstrip("=")


def _dec(cursor: str, sort: str) -> Tuple[Any, int]:
    try:
        s, v, rid = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if s != sort:
            raise ValueError
        return v, int(rid)
    except Exception:  # noqa: BLE001 — any malformed cursor is the caller's error
        raise ApiError(400, "That cursor isn't valid for this list and sort. Start again without a cursor.")


def page(q, model, sort: str, cursor: Optional[str], limit: int, fields: Dict[str, Any]) -> Tuple[list, Optional[str]]:
    """Keyset page over (sort field, id). `fields` maps the sortable names to columns."""
    name = sort.lstrip("-")
    if name not in fields:
        raise ApiError(400, f"sort must be one of {', '.join(sorted(fields))}, optionally with a leading '-'.")
    desc, col = sort.startswith("-"), fields[name]
    expr = col if name == "id" else func.coalesce(col, _EPOCH)
    if cursor:
        v, rid = _dec(cursor, sort)
        if name != "id":
            v = datetime.fromisoformat(v) if isinstance(v, str) else _EPOCH
        q = q.filter(or_(expr < v, and_(expr == v, model.id < rid)) if desc
                     else or_(expr > v, and_(expr == v, model.id > rid)))
    q = q.order_by(expr.desc() if desc else expr.asc(), model.id.desc() if desc else model.id.asc())
    rows = q.limit(limit + 1).all()
    if len(rows) <= limit:
        return rows, None
    rows, last = rows[:limit], rows[limit - 1]
    value = last.id if name == "id" else (getattr(last, col.key) or _EPOCH)
    return rows, _enc(sort, value, last.id)


def listing(data: list, nxt: Optional[str]) -> dict:
    return {"data": data, "next_cursor": nxt, "has_more": nxt is not None}


Limit = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX, description="Page size (1-100).")
Cursor = Query(None, max_length=500, description="next_cursor from the previous page.")


def when(v: Optional[str], name: str) -> Optional[datetime]:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise ApiError(400, f"{name} must be an ISO 8601 date-time, e.g. 2026-12-01T09:00:00Z.")


def install_errors(app: FastAPI) -> None:
    """Every error from this app as {"error": {"code", "message", "status"}}."""
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _server_error)
