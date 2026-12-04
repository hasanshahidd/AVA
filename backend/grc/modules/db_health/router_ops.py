"""DB & Device Health operations API: settings templates, bulk endpoint import, SLOs."""
from __future__ import annotations

import csv
import io
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import ops, service
from .engine import _SECRET

router = APIRouter(prefix="/db-health", tags=["Database Health"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_require_execute = require_tenant_permission("compliance:discover:execute")

TEMPLATE_KEYS = ("schedule", "thresholds", "notify", "calculated")
MAX_IMPORT = 500


def _tenants(db: Session, user) -> List[int]:
    tids = get_user_tenants(user, db)
    if not tids:
        raise HTTPException(400, "Tenant context required")
    return tids


def _connection(db: Session, tids: List[int], connection_id: int):
    from grc.models import IntegrationConnection
    c = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id, IntegrationConnection.integration_type.in_(service.DB_ITYPES),
        IntegrationConnection.tenant_id.in_(tids)).first()
    if not c:
        raise HTTPException(404, "Connection not found")
    return c


def clean_template_settings(engine: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Validated template / apply settings (raises ValueError)."""
    if engine not in service.ENGINES:
        raise ValueError(f"health checks for {engine} are not available")
    body = {k: v for k, v in (body or {}).items() if k in TEMPLATE_KEYS and v is not None}
    out = service.validate_settings(engine, {k: v for k, v in body.items() if k != "calculated"})
    if "calculated" in body:
        out["calculated"] = ops.validate_calculated(body["calculated"], service.ENGINES[engine].CHECKS)
    return out


# ---------------------------------------------------------------- templates
class TemplateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    engine: Optional[str] = None
    settings: Optional[Dict[str, Any]] = None
    from_connection_id: Optional[int] = None


def _tpl(t) -> Dict[str, Any]:
    from .alerts import public
    return {"id": t.id, "name": t.name, "engine": t.engine, "settings": public(t.settings or {}), "created_by": t.created_by,
            "created_at": t.created_at.isoformat() + "Z" if t.created_at else None}


@router.post("/templates", dependencies=[Depends(_require_execute)])
def create_template(body: TemplateIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthTemplate
    tids = _tenants(db, current_user)
    tenant_id = tids[0]
    if body.from_connection_id is not None:
        c = _connection(db, tids, body.from_connection_id)
        engine, raw, tenant_id = c.integration_type, service.settings(c), c.tenant_id
    else:
        if not body.engine:
            raise HTTPException(422, "Give an engine and settings, or from_connection_id")
        engine, raw = body.engine, body.settings or {}
    try:
        clean = clean_template_settings(engine, raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    name = body.name.strip()
    if db.query(DbHealthTemplate).filter(DbHealthTemplate.tenant_id == tenant_id, DbHealthTemplate.name == name).first():
        raise HTTPException(409, "A template with this name already exists")
    t = DbHealthTemplate(tenant_id=tenant_id, name=name, engine=engine, settings=clean, created_by=current_user.id)
    db.add(t)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A template with this name already exists")
    return _tpl(t)


@router.get("/templates")
def list_templates(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthTemplate
    rows = (db.query(DbHealthTemplate).filter(DbHealthTemplate.tenant_id.in_(get_user_tenants(current_user, db)))
            .order_by(DbHealthTemplate.name).all())
    return {"items": [_tpl(t) for t in rows]}


def _template(db: Session, user, template_id: int):
    from grc.models import DbHealthTemplate
    t = db.query(DbHealthTemplate).filter(DbHealthTemplate.id == template_id,
                                          DbHealthTemplate.tenant_id.in_(get_user_tenants(user, db))).first()
    if not t:
        raise HTTPException(404, "Template not found")
    return t


@router.delete("/templates/{template_id}", dependencies=[Depends(_require_execute)])
def delete_template(template_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    db.delete(_template(db, current_user, template_id))
    db.commit()
    return {"deleted": template_id}


class ApplyIn(BaseModel):
    connection_ids: List[int] = Field(..., min_length=1, max_length=MAX_IMPORT)


@router.post("/templates/{template_id}/apply", dependencies=[Depends(_require_execute)])
def apply_template(template_id: int, body: ApplyIn, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth)):
    """Merge the template's settings into each listed connection (same engine and tenant only)."""
    from grc.models import IntegrationConnection
    t = _template(db, current_user, template_id)
    try:
        clean = clean_template_settings(t.engine, t.settings or {})     # re-validated: catalogue may have changed
    except ValueError as exc:
        raise HTTPException(422, f"Template is no longer valid: {exc}")
    items = []
    for cid in dict.fromkeys(body.connection_ids):
        c = db.query(IntegrationConnection).filter(IntegrationConnection.id == cid,
                                                   IntegrationConnection.tenant_id == t.tenant_id).first()
        if not c or c.integration_type not in service.DB_ITYPES:
            items.append({"connection_id": cid, "ok": False, "error": "connection not found"})
        elif c.integration_type != t.engine:
            items.append({"connection_id": cid, "ok": False,
                          "error": f"engine mismatch: template is {t.engine}, connection is {c.integration_type}"})
        else:
            cfg = dict(c.provider_config or {})
            cfg["db_health"] = {**(cfg.get("db_health") or {}), **clean}
            c.provider_config = cfg            # new dict so SQLAlchemy sees the JSON change
            items.append({"connection_id": cid, "ok": True, "error": None})
    db.commit()
    return {"applied": sum(i["ok"] for i in items), "items": items}


# ---------------------------------------------------------------- bulk endpoint import
KINDS = ("http", "tcp", "ping", "ftp", "modbus", "ipmi", "zabbix", "munin", "checkmk")
DEFAULT_PORT = {"ftp": 21, "modbus": 502, "ipmi": 623, "zabbix": 10050, "munin": 4949, "checkmk": 6556}
_CORE = {"name", "kind", "target", "port"}
_EXTRA_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def endpoint_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Validate one import row with router.create_endpoint's rules; return connection fields or raise ValueError."""
    from urllib.parse import urlparse
    from .netguard import BlockedAddress, check_host
    if not isinstance(row, dict):
        raise ValueError("row must be an object")
    kind = str(row.get("kind") or "").lower().strip()
    target = str(row.get("target") or "").strip()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    raw_port = row.get("port")
    try:
        port = int(raw_port) if raw_port not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("port must be a number") from None
    if kind == "http":
        u = urlparse(target)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("Enter a full http:// or https:// URL")
        if u.username or u.password:
            raise ValueError("Do not put credentials in the URL; they would be stored in clear text")
        try:
            host, port = u.hostname, u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            raise ValueError("URL port must be between 1 and 65535") from None
    else:
        if not target or "/" in target or " " in target:
            raise ValueError("Enter a host name or IP address")
        host, port = target, port or DEFAULT_PORT.get(kind)
        if kind == "tcp" and not port:
            raise ValueError("A TCP check needs a port between 1 and 65535")
    if port is not None and not 0 < port < 65536:
        raise ValueError("port must be between 1 and 65535")
    extra: Dict[str, Any] = {}
    for k, v in row.items():
        if k in _CORE or v in (None, ""):
            continue
        k = str(k).strip().lower()
        if _SECRET.search(k) or k in ("user", "username", "community"):
            raise ValueError(f"'{k}' looks like a credential; add credentials in Asset Discovery, not in an import")
        name = k if k.startswith("endpoint_") else f"endpoint_{k}"
        if not _EXTRA_KEY.match(k) or name in ("endpoint_host", "endpoint_port", "endpoint_kind", "endpoint_url"):
            raise ValueError(f"unsupported column '{k}'")
        extra[name] = v if isinstance(v, (int, float, bool)) else str(v)[:200]
    if "endpoint_zabbix_keys" in extra:
        from .endpoint_checks import zabbix_keys
        extra["endpoint_zabbix_keys"] = ";".join(zabbix_keys(extra["endpoint_zabbix_keys"]))
    try:
        check_host(host, allow_private=True)
    except BlockedAddress as exc:
        raise ValueError(str(exc)) from None
    return {"name": (str(row.get("name") or "").strip() or target)[:200], "host": host, "port": port,
            "extra": {**extra, "endpoint_host": host, "endpoint_port": port, "endpoint_kind": kind,
                      "endpoint_url": target if kind == "http" else None}}


class ImportIn(BaseModel):
    csv: Optional[str] = Field(None, max_length=512_000)
    rows: Optional[List[Dict[str, Any]]] = None
    dry_run: bool = False


@router.post("/import", dependencies=[Depends(_require_execute)])
def import_endpoints(body: ImportIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Bulk-add endpoint checks. All-or-nothing: rows are created only when every row is valid.
    Checks are not run here; they run on the default schedule."""
    from grc.models import IntegrationConnection
    tids = _tenants(db, current_user)
    if body.csv:
        rows: List[Any] = list(csv.DictReader(io.StringIO(body.csv.strip())))
        rows = [{(k or "").strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in r.items() if k}
                for r in rows]
    else:
        rows = body.rows or []
    if not rows:
        raise HTTPException(422, "Nothing to import: send csv text or rows")
    if len(rows) > MAX_IMPORT:
        raise HTTPException(422, f"At most {MAX_IMPORT} rows per import")
    items, valid = [], []
    taken = {n for (n,) in db.query(IntegrationConnection.connection_name)
             .filter(IntegrationConnection.tenant_id == tids[0]).all()}
    for i, r in enumerate(rows, start=1):
        try:
            v = endpoint_row(r)
            if v["name"] in taken:                 # names are unique per workspace (also within the file)
                raise ValueError(f"a login named '{v['name']}' already exists")
            taken.add(v["name"])
            valid.append((i, v))
            items.append({"row": i, "ok": True, "error": None, "connection_id": None})
        except ValueError as exc:
            items.append({"row": i, "ok": False, "error": str(exc)[:300], "connection_id": None})
    failed = sum(not x["ok"] for x in items)
    if body.dry_run or failed:
        return {"dry_run": body.dry_run, "created": 0, "failed": failed, "items": items}
    conns = []
    for i, v in valid:
        c = IntegrationConnection(
            tenant_id=tids[0], integration_type="endpoint_check", category="endpoint", connection_name=v["name"],
            console_url=v["host"], console_port=v["port"] or 0, auth_method="none", is_active=True,
            status="connected", created_by_user_id=current_user.id, credentials_extra_json=v["extra"])
        db.add(c)
        conns.append((i, c))
    db.commit()
    for i, c in conns:
        items[i - 1]["connection_id"] = c.id
    return {"dry_run": False, "created": len(conns), "failed": 0, "items": items}


# ---------------------------------------------------------------- SLOs
class SloIn(BaseModel):
    connection_id: int
    name: str = Field(..., min_length=1, max_length=200)
    kind: str = "availability"
    check_key: Optional[str] = Field(None, max_length=80)
    target_pct: float = Field(99.9, gt=0, lt=100)
    threshold: Optional[float] = Field(None, ge=0)
    window_days: int = Field(30, ge=1, le=service.RETENTION_DAYS)


def _slo(s) -> Dict[str, Any]:
    return {"id": s.id, "connection_id": s.connection_id, "name": s.name, "kind": s.kind, "check_key": s.check_key,
            "target_pct": s.target_pct, "threshold": s.threshold, "window_days": s.window_days,
            "created_by": s.created_by, "created_at": s.created_at.isoformat() + "Z" if s.created_at else None}


@router.post("/slos", dependencies=[Depends(_require_execute)])
def create_slo(body: SloIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthSlo
    c = _connection(db, _tenants(db, current_user), body.connection_id)
    if body.kind not in ("availability", "latency"):
        raise HTTPException(422, "kind must be availability or latency")
    if body.kind == "latency" and (not body.check_key or body.threshold is None):
        raise HTTPException(422, "A latency SLO needs check_key (e.g. response_time) and threshold (ms)")
    s = DbHealthSlo(tenant_id=c.tenant_id, connection_id=c.id, name=body.name.strip(), kind=body.kind,
                    check_key=body.check_key, target_pct=body.target_pct,
                    threshold=body.threshold if body.kind == "latency" else None,
                    window_days=body.window_days, created_by=current_user.id)
    db.add(s)
    db.commit()
    return _slo(s)


@router.get("/slos")
def list_slos(connection_id: Optional[int] = None, db: Session = Depends(get_db),
              current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthSlo
    q = db.query(DbHealthSlo).filter(DbHealthSlo.tenant_id.in_(get_user_tenants(current_user, db)))
    if connection_id is not None:
        q = q.filter(DbHealthSlo.connection_id == connection_id)
    out = []
    for s in q.order_by(DbHealthSlo.id).all():
        st = ops.slo_status(db, s)
        out.append({**_slo(s), **{k: st[k] for k in ("status", "achieved_pct", "budget_remaining_pct", "burn_rate")}})
    return {"items": out}


def _get_slo(db: Session, user, slo_id: int):
    from grc.models import DbHealthSlo
    s = db.query(DbHealthSlo).filter(DbHealthSlo.id == slo_id,
                                     DbHealthSlo.tenant_id.in_(get_user_tenants(user, db))).first()
    if not s:
        raise HTTPException(404, "SLO not found")
    return s


@router.get("/slos/{slo_id}")
def get_slo(slo_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    s = _get_slo(db, current_user, slo_id)
    return {**_slo(s), **ops.slo_status(db, s)}


@router.delete("/slos/{slo_id}", dependencies=[Depends(_require_execute)])
def delete_slo(slo_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    db.delete(_get_slo(db, current_user, slo_id))
    db.commit()
    return {"deleted": slo_id}
