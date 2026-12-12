"""/itsm-integrations: Help Desk machine intake and outbound webhooks (P5).

Admin (helpdesk:settings:manage):
  GET/POST /itsm-integrations/api-keys          list / create (raw key returned ONCE)
  DELETE   /itsm-integrations/api-keys/{id}     revoke
  GET/POST /itsm-integrations/webhooks          list / create (generic secret returned ONCE)
  PUT/DELETE /itsm-integrations/webhooks/{id}
  POST     /itsm-integrations/webhooks/{id}/test
  GET      /itsm-integrations/meta              scopes, events, kinds, REST API objects
  GET      /itsm-integrations/service-users     r18-api: who a REST key can act as

Machine callers (header X-API-Key, plus X-Tenant-Slug unless the tenant host is used):
  POST /itsm-integrations/intake/tickets        scope tickets:create
  POST /itsm-integrations/intake/alerts         scope alerts:ingest (generic, Wazuh, Splunk, NMS: SolarWinds,
                                                PRTG, Zabbix, Nagios/Icinga, OpManager); + alerts:auto_resolve
  GET  /itsm-integrations/odata/{tenant}/...    scope reporting:read: read-only OData feed (odata.py)
  GET  /itsm-integrations/reporting-feed        (admin) the tenant + entity sets for the Power BI card
  /helpdesk/v1/...                              r18-api: the REST API (public_api.py, its own sub-app)
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, List, Literal, Optional

from datetime import datetime

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission

from grc.modules.helpdesk_native.audit import hd_audit

from . import directory_sync, dispatch, odata, service

router = APIRouter(prefix="/itsm-integrations", tags=["Help Desk Integrations"])
_can_manage = require_tenant_permission("helpdesk:settings:manage")

# shortcut: per-process, per-key limiter; with several API workers the real limit is N x this. Move to Redis if abused.
RATE_PER_MIN = 120
_hits: Dict[int, Deque[float]] = defaultdict(deque)


def _tenant(current_user: GRCUser, db: Session) -> int:
    tid = get_user_primary_tenant(current_user, db)
    if not tid:
        raise HTTPException(status_code=400, detail="User is not assigned to any tenant.")
    return tid


def _actor(u: GRCUser) -> Optional[str]:
    return getattr(u, "email", None) or getattr(u, "username", None)


def _rate(key_id: int) -> None:
    now, q = time.monotonic(), _hits[key_id]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_PER_MIN:
        raise HTTPException(status_code=429, detail="Rate limit exceeded for this API key.",
                            headers={"Retry-After": str(max(1, int(61 - (now - q[0]))))})
    q.append(now)


def _machine(db: Session, raw: Optional[str], scope: str, request: Optional[Request] = None):
    key = service.authenticate(db, raw, scope, service.client_ip(request) if request else None)
    if not key:
        raise HTTPException(status_code=401, detail="Missing, invalid or revoked API key for this action.")
    _rate(key.id)
    return key


def _call(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    scopes: Optional[List[str]] = None
    default_department_id: Optional[int] = Field(None, ge=1)  # r5-ops: where its tickets route
    default_team_id: Optional[int] = Field(None, ge=1)
    acting_as: Optional[str] = Field(None, max_length=255)   # r18-api: the service user a REST key acts as
    ip_allow: Optional[List[str]] = Field(None, max_length=service.IP_ALLOW_MAX)
    expires_at: Optional[datetime] = None


class KeyRoutingBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    default_department_id: Optional[int] = Field(None, ge=1)
    default_team_id: Optional[int] = Field(None, ge=1)


class HookBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    kind: Optional[str] = None
    secret_url: Optional[str] = None     # named so the audit trail redacts it
    events: Optional[List[str]] = None
    enabled: Optional[bool] = None


# ── admin ───────────────────────────────────────────────────────────────────

@router.get("/meta", dependencies=[Depends(_can_manage)])
def meta(current_user: GRCUser = Depends(require_auth)):
    return {"scopes": list(service.SCOPES), "events": list(dispatch.EVENTS), "kinds": list(dispatch.KINDS),
            "api_objects": {o: sorted(m) for o, m in service.API_OBJECTS.items()}}


@router.get("/service-users", dependencies=[Depends(_can_manage)])
def service_users(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """r18-api: active sign-ins a REST key can act as (the picker in New API key)."""
    _tenant(current_user, db)
    rows = (db.query(GRCUser.email, GRCUser.display_name).filter(GRCUser.is_active.is_(True), GRCUser.email.isnot(None))
            .order_by(GRCUser.email).limit(1000).all())
    return [{"email": e, "name": n or e} for e, n in rows]


@router.get("/api-keys", dependencies=[Depends(_can_manage)])
def list_keys(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return service.list_keys(db, _tenant(current_user, db))


@router.post("/api-keys", dependencies=[Depends(_can_manage)])
def create_key(body: KeyBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    row, raw = _call(lambda: service.create_key(db, tid, body.name or "", body.scopes or [], _actor(current_user),
                                                body.default_department_id, body.default_team_id,
                                                body.acting_as, body.ip_allow, body.expires_at))
    hd_audit(db, tenant_id=tid, actor_email=_actor(current_user), action="itsm.api_key_create",
             entity="itsm_api_key", entity_id=row.id,
             after={"name": row.name, "scopes": row.scopes, "default_department_id": row.default_department_id,
                    "default_team_id": row.default_team_id, "acting_as": row.acting_as,
                    "ip_allow": ", ".join(row.ip_allow or []) or None, "expires_at": row.expires_at})
    db.commit()
    return {"id": row.id, "key": raw, "note": "Copy this key now. It is not shown again."}


@router.put("/api-keys/{key_id}/routing", dependencies=[Depends(_can_manage)])
def set_key_routing(key_id: int, body: KeyRoutingBody, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    """Change where an existing key's tickets route (r5-ops); the key itself is unchanged."""
    tid = _tenant(current_user, db)
    row = _call(lambda: service.set_key_routing(db, tid, key_id, body.default_department_id, body.default_team_id))
    hd_audit(db, tenant_id=tid, actor_email=_actor(current_user), action="itsm.api_key_routing",
             entity="itsm_api_key", entity_id=key_id,
             after={"default_department_id": row.default_department_id, "default_team_id": row.default_team_id})
    db.commit()
    return {"ok": True}


@router.delete("/api-keys/{key_id}", dependencies=[Depends(_can_manage)])
def revoke_key(key_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    _call(lambda: service.revoke_key(db, tid, key_id))
    hd_audit(db, tenant_id=tid, actor_email=_actor(current_user), action="itsm.api_key_revoke",
             entity="itsm_api_key", entity_id=key_id)
    db.commit()
    return {"ok": True}


@router.get("/reporting-feed", dependencies=[Depends(_can_manage)])
def reporting_feed(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    _tenant(current_user, db)
    return {"tenant": db.info.get("tenant_slug"), "entity_sets": list(odata.SETS), "page_max": odata.PAGE_MAX,
            "fields": {n: [p.name for p in es.props] for n, es in odata.SETS.items()}}


@router.get("/webhooks", dependencies=[Depends(_can_manage)])
def list_hooks(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return dispatch.list_webhooks(db, _tenant(current_user, db))


@router.post("/webhooks", dependencies=[Depends(_can_manage)])
def create_hook(body: HookBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    view, secret = _call(lambda: dispatch.create_webhook(db, tid, body.model_dump(exclude_unset=True),
                                                         _actor(current_user)))
    return {**view, "secret": secret}


@router.put("/webhooks/{wid}", dependencies=[Depends(_can_manage)])
def update_hook(wid: int, body: HookBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return _call(lambda: dispatch.update_webhook(db, tid, wid, body.model_dump(exclude_unset=True)))


@router.delete("/webhooks/{wid}", dependencies=[Depends(_can_manage)])
def delete_hook(wid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    _call(lambda: dispatch.delete_webhook(db, tid, wid))
    return {"ok": True}


@router.post("/webhooks/{wid}/test", dependencies=[Depends(_can_manage)])
def test_hook(wid: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return _call(lambda: dispatch.send_test(db, tid, wid))


# ── machine intake ──────────────────────────────────────────────────────────

@router.post("/intake/tickets")
def intake_ticket(request: Request, body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
                  x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    key = _machine(db, x_api_key, "tickets:create", request)
    return _call(lambda: service.create_ticket(db, key.tenant_id, key, body))


@router.post("/intake/alerts")
def intake_alert(request: Request, body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
                 x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    key = _machine(db, x_api_key, "alerts:ingest", request)
    return _call(lambda: service.ingest_alert(db, key.tenant_id, key, body))


# ── directory sync (AD/LDAP -> Help Desk contacts, agents only from a mapped group) ──

class DirSettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    agent_group_dn: Optional[str] = Field(None, max_length=500)
    allow_insecure: Optional[bool] = None
    source: Optional[Literal["ldap", "entra"]] = None
    entra_connection_id: Optional[int] = None
    schedule: Optional[Literal["off", "5m", "15m", "30m", "hourly", "4h", "12h", "daily"]] = None
    bind_password: Optional[str] = Field(None, max_length=1024)  # saved encrypted, never returned; redacted in audit
    forget_bind_password: Optional[bool] = None


class DirRunBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    password: Optional[str] = Field(None, max_length=1024)  # this run only (else the saved one); redacted in audit
    dry_run: bool = True
    force: bool = False                  # confirm a run that would flag/deactivate over 20% of people


@router.get("/directory", dependencies=[Depends(_can_manage)])
def directory_settings(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return {**directory_sync.settings_view(db, _tenant(current_user, db)),
            "can_change_timer": directory_sync._is_admin(db, current_user)}


@router.put("/directory", dependencies=[Depends(_can_manage)])
def save_directory_settings(body: DirSettingsBody, db: Session = Depends(get_db),
                            current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    # Sync timers are Administrator-only (same rule as the connector auto-sync timers). Only a CHANGE of the
    # timer is refused: a non-admin's other saves may carry the current value back unchanged.
    if body.schedule is not None and body.schedule != (directory_sync.get_settings(db, tid).schedule or "off") \
            and not directory_sync._is_admin(db, current_user):
        raise HTTPException(status_code=403, detail="Only Administrators can change the sync timer.")
    return _call(lambda: directory_sync.save_settings(db, tid, body.model_dump(exclude_unset=True), _actor(current_user)))


@router.get("/directory/people", dependencies=[Depends(_can_manage)])
def directory_people(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return directory_sync.people_view(db, _tenant(current_user, db))


@router.post("/directory/sync", dependencies=[Depends(_can_manage)])
def run_directory_sync(body: DirRunBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tid = _tenant(current_user, db)
    return _call(lambda: directory_sync.run(db, tid, body.password or "", body.dry_run, _actor(current_user), force=body.force))


router.include_router(odata.router)

from . import sync_router  # noqa: E402 — two-way ITSM sync (itsm-sync)
router.include_router(sync_router.router)
