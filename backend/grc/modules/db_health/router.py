"""Database health API: list saved database logins with their latest health, run checks now,
read run history and change per-connection schedule / thresholds."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import service

router = APIRouter(prefix="/db-health", tags=["Database Health"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
# Same permission as deep inventory collection: contacting a database with saved credentials.
_require_execute = require_tenant_permission("compliance:discover:execute")


def _connection(db: Session, user: GRCUser, connection_id: int):
    from grc.models import IntegrationConnection
    c = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.integration_type.in_(service.DB_ITYPES),
        IntegrationConnection.tenant_id.in_(get_user_tenants(user, db))).first()
    if not c:
        raise HTTPException(404, "Database connection not found")
    return c


@router.get("/connections")
def list_connections(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return {"items": service.connection_rows(db, get_user_tenants(current_user, db))}


@router.get("/report.xlsx")
def report_xlsx(connection_id: Optional[int] = None, status: str = "", engine: str = "",
                db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Styled health report workbook (dashboard + filterable tables) for the current filters or one login."""
    from fastapi import Response
    from . import report
    if status and status not in report.STATUS:
        raise HTTPException(422, "Unknown status")
    if engine and engine not in service.DB_ITYPES:
        raise HTTPException(422, "Unknown engine")
    if connection_id:
        _connection(db, current_user, connection_id)   # 404 outside the user's tenants
    data = report.build(db, get_user_tenants(current_user, db), connection_id, status, engine)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="caiva-health-report.xlsx"'})


@router.get("/checks/{engine}")
def check_catalogue(engine: str):
    if engine not in service.ENGINES:
        raise HTTPException(404, "No health checks for this engine yet")
    return {"items": [{"key": k, "label": v[0], "unit": v[1], "thresholds": v[3]}
                      for k, v in service.ENGINES[engine].CHECKS.items()]}


@router.post("/connections/{connection_id}/run", dependencies=[Depends(_require_execute)])
def run_now(connection_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Run every check now (read-only, 5 s per query). Returns the stored run."""
    c = _connection(db, current_user, connection_id)
    if c.integration_type not in service.ENGINES:
        raise HTTPException(422, f"Health checks for {c.integration_type} are not available yet")
    if not c.is_active:
        raise HTTPException(422, "This login is inactive; activate it in Asset Discovery first")
    return service.serialise(service.run_connection(db, c, trigger="manual"))


@router.get("/connections/{connection_id}/runs")
def list_runs(connection_id: int, limit: int = Query(20, ge=1, le=200), db: Session = Depends(get_db),
              current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthRun
    c = _connection(db, current_user, connection_id)
    runs = (db.query(DbHealthRun).filter(DbHealthRun.connection_id == c.id, DbHealthRun.tenant_id == c.tenant_id)
            .order_by(DbHealthRun.id.desc()).limit(limit).all())
    return {"items": [service.serialise(r, with_results=(i == 0)) for i, r in enumerate(runs)]}


@router.get("/connections/{connection_id}/trend")
def connection_trend(connection_id: int, days: int = Query(7, ge=1, le=30), db: Session = Depends(get_db),
                     current_user: GRCUser = Depends(require_auth)):
    c = _connection(db, current_user, connection_id)
    return service.trend(db, c.id, days)


@router.get("/assets/{asset_id}")
def asset_health(asset_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return {"items": service.for_asset(db, get_user_tenants(current_user, db), asset_id)}


@router.get("/runs/{run_id}")
def get_run(run_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthRun
    r = db.query(DbHealthRun).filter(DbHealthRun.id == run_id,
                                     DbHealthRun.tenant_id.in_(get_user_tenants(current_user, db))).first()
    if not r:
        raise HTTPException(404, "Run not found")
    return service.serialise(r)


def _is_admin(db: Session, user: GRCUser) -> bool:
    """Same rule as /auth/me: the workspace's primary contact or a user with the Administrator role."""
    from grc.models import Role, Tenant, UserRole
    t = db.query(Tenant).first()
    if t and t.primary_contact_email and user.email and t.primary_contact_email.lower() == user.email.lower():
        return True
    ids = [r.role_id for r in db.query(UserRole).filter(UserRole.user_id == user.id).all()]
    return bool(ids) and db.query(Role).filter(Role.id.in_(ids), Role.name == "Administrator").count() > 0


class SettingsIn(BaseModel):
    enabled: Optional[bool] = None
    schedule: Optional[str] = None
    thresholds: Optional[Dict[str, Dict[str, float]]] = None
    notify: Optional[Dict[str, Any]] = None
    actions_enabled: Optional[bool] = None
    calculated: Optional[List[Dict[str, Any]]] = None
    perf_alerts: Optional[List[Dict[str, Any]]] = None


@router.put("/connections/{connection_id}/settings", dependencies=[Depends(_require_execute)])
def update_settings(connection_id: int, body: SettingsIn, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth)):
    c = _connection(db, current_user, connection_id)
    if c.integration_type not in service.ENGINES:
        raise HTTPException(422, f"Health checks for {c.integration_type} are not available yet")
    if body.actions_enabled is not None and not _is_admin(db, current_user):
        raise HTTPException(403, "Only a CAIVA Administrator can switch remediation actions on or off")
    from .alerts import public, unmask
    raw = body.model_dump(exclude_none=True)
    if "notify" in raw:
        raw["notify"] = unmask(raw["notify"], service.settings(c).get("notify"))
    try:
        clean = service.validate_settings(c.integration_type, raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    cfg = dict(c.provider_config or {})
    cfg["db_health"] = {**(cfg.get("db_health") or {}), **clean}
    c.provider_config = cfg            # new dict so SQLAlchemy sees the JSON change
    db.commit()
    return {"id": c.id, "settings": public(service.settings(c))}


class EndpointIn(BaseModel):
    name: str
    kind: str                      # http | tcp | ping | ftp | modbus | ipmi | zabbix | munin | checkmk
    target: str                    # URL for http, host / IP otherwise
    port: Optional[int] = None
    extra: Optional[Dict[str, Any]] = None     # non-secret options, e.g. modbus_unit, zabbix_keys, ftp_login
    ipmi_user: Optional[str] = None
    ipmi_pass: Optional[str] = None            # stored encrypted


@router.post("/endpoints", dependencies=[Depends(_require_execute)])
def create_endpoint(body: EndpointIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Add a Cicada-style availability / agent check: HTTP(S), TCP, ping, FTP, Modbus, IPMI, Zabbix, Munin, Check_MK.
    Same validation (incl. the SSRF guard) as the bulk import."""
    from grc.models import IntegrationConnection
    from grc.crypto import encrypt_secret
    from .router_ops import endpoint_row
    tids = get_user_tenants(current_user, db)
    if not tids:
        raise HTTPException(400, "Tenant context required")
    try:
        f = endpoint_row({"name": body.name, "kind": body.kind, "target": body.target, "port": body.port, **(body.extra or {})})
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    extra = dict(f["extra"])
    if f["extra"]["endpoint_kind"] == "ipmi":
        if not (body.ipmi_user and body.ipmi_pass):
            raise HTTPException(422, "An IPMI check needs the BMC user and password")
        extra["endpoint_ipmi_user"] = body.ipmi_user.strip()[:64]
        extra["endpoint_ipmi_pass"] = encrypt_secret(body.ipmi_pass)
    c = IntegrationConnection(
        tenant_id=tids[0], integration_type="endpoint_check", category="endpoint",
        connection_name=f["name"], console_url=f["host"], console_port=f["port"] or 0,
        auth_method="none", is_active=True, status="connected", created_by_user_id=current_user.id,
        credentials_extra_json=extra)
    if db.query(IntegrationConnection.id).filter(IntegrationConnection.tenant_id == tids[0],
                                                 IntegrationConnection.connection_name == f["name"]).first():
        raise HTTPException(409, f"A login named '{f['name']}' already exists; choose another name")
    db.add(c)
    try:
        db.commit()
    except IntegrityError:                      # same name saved concurrently
        db.rollback()
        raise HTTPException(409, f"A login named '{f['name']}' already exists; choose another name")
    return service.serialise(service.run_connection(db, c, trigger="manual")) | {"connection_id": c.id}


@router.delete("/endpoints/{connection_id}", dependencies=[Depends(_require_execute)])
def delete_endpoint(connection_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthRun
    c = _connection(db, current_user, connection_id)
    if c.integration_type != "endpoint_check":
        raise HTTPException(422, "Only endpoint checks can be deleted here; database logins are managed in Asset Discovery")
    from datetime import datetime
    from grc.models import Vulnerability
    from grc.modules.risk_posture.service import TERMINAL_VULN_STATUSES as CLOSED
    # Its findings would otherwise stay open forever and keep inflating the asset's risk score.
    for v in db.query(Vulnerability).filter(Vulnerability.tenant_id == c.tenant_id, Vulnerability.source == "db_health",
                                            Vulnerability.vuln_id.like(f"DBH-{c.id}-%")).all():
        if (v.status or "open") not in CLOSED:
            v.status, v.resolved_at = "closed", datetime.utcnow()
            v.resolution_notes = "Endpoint check deleted."
    from grc.models import (DbHealthAlert, DbHealthMetric, DbHealthPerf, DbHealthPlan, DbHealthQueryIo,
                            DbHealthQueryStat, DbHealthSlo, DbHealthView)
    for m in (DbHealthRun, DbHealthMetric, DbHealthQueryStat, DbHealthPlan, DbHealthSlo, DbHealthPerf,
              DbHealthAlert, DbHealthQueryIo):
        db.query(m).filter(m.connection_id == c.id).delete()
    for v in db.query(DbHealthView).filter(DbHealthView.tenant_id == c.tenant_id).all():
        keep = [x for x in (v.panels or []) if x.get("connection_id") != c.id]
        if len(keep) != len(v.panels or []):
            v.panels = keep            # custom views drop the deleted check's panels
    db.delete(c)
    db.commit()
    return {"deleted": connection_id}


class PlanIn(BaseModel):
    query_id: Optional[str] = None
    query: Optional[str] = None


@router.post("/connections/{connection_id}/plan", dependencies=[Depends(_require_execute)])
def query_plan(connection_id: int, body: PlanIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Estimated / cached plan for one statement. Never executes the statement (see explain.py)."""
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from . import explain
    c = _connection(db, current_user, connection_id)
    try:
        return explain.plan_for(c, resolve_credentials_for_connection(c), body.query_id, body.query)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:  # noqa: BLE001 - target-side error, shown to the operator
        raise HTTPException(502, f"Could not get the plan: {str(exc).strip()[:300]}")


class InvestigateIn(BaseModel):
    key: str
    ai: bool = True


@router.post("/runs/{run_id}/investigate")
def investigate_check(run_id: int, body: InvestigateIn, db: Session = Depends(get_db),
                      current_user: GRCUser = Depends(require_auth)):
    """Explain one check of a stored run: problem, likely cause, fix, evidence (AI-written when configured)."""
    from grc.models import DbHealthRun
    from .investigate import investigate
    r = db.query(DbHealthRun).filter(DbHealthRun.id == run_id,
                                     DbHealthRun.tenant_id.in_(get_user_tenants(current_user, db))).first()
    if not r:
        raise HTTPException(404, "Run not found")
    if body.key == "availability" and r.error:
        check = {"key": "availability", "label": "Reachable", "status": "crit", "value": None, "unit": "",
                 "thresholds": {}, "detail": {"note": r.error}}
    else:
        check = next((x for x in (r.results or []) if x.get("key") == body.key), None)
    if not check:
        raise HTTPException(404, "Check not in this run")
    history = service.trend(db, r.connection_id, 7)["checks"].get(body.key, [])
    from .actions import suggest
    return {**investigate(r.engine, check, history, use_ai=body.ai), "suggested_actions": suggest(r.engine, check)}



@router.get("/connections/{connection_id}/actions")
def list_actions(connection_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from .actions import available
    c = _connection(db, current_user, connection_id)
    s = service.settings(c)
    return {"enabled": bool(s.get("actions_enabled")), "available": available(c.integration_type),
            "log": s.get("action_log") or []}


class ActionIn(BaseModel):
    action: str
    target: str
    confirm: str


@router.post("/connections/{connection_id}/actions", dependencies=[Depends(_require_execute)])
def run_action(connection_id: int, body: ActionIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Change something on the target (cancel / kill / start job). Off by default, confirmed, logged."""
    from .actions import perform
    c = _connection(db, current_user, connection_id)
    try:
        return perform(db, c, body.action, body.target, body.confirm, getattr(current_user, "email", None) or str(current_user.id))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
