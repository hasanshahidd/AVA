import logging
import threading
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.db import open_tenant_session
from grc.models import get_db, GRCUser, IntegrationConnection, SyncHistory, IntegrationAuditLog, HostedScanRun
from grc.routers.auth_router import require_auth, get_user_primary_tenant, require_tenant_permission
from .services.sync_service import SyncService
from .services.hosted_scan import run_hosted_scan
from .services.exception_service import ExceptionService
from .services.scoring_service import ScoringService
from .services.sla_integration_service import SLAIntegrationService
from .services.analytics_service import AnalyticsService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["Integrations"])

SCANNER_TYPES = ("nessus", "tenable", "nexpose")


class ConnectionCreate(BaseModel):
    connection_name: str = Field(..., min_length=1, max_length=200)
    integration_type: str = Field(default="nexpose", max_length=50)
    console_url: str = Field(..., min_length=1, max_length=500)
    console_port: int = Field(default=3780)
    auth_method: str = Field(default="api_key", max_length=20)
    # Optional now: a form user provides the keys directly (below) and needs no
    # env-var prefix. Kept for the "dev" path that reads keys from server env.
    credential_env_prefix: Optional[str] = Field(default=None, max_length=100)
    username: Optional[str] = Field(default=None, max_length=255)
    password: Optional[str] = Field(default=None, max_length=500)
    # Keys typed straight into the form — stored ENCRYPTED, no shell/env needed.
    access_key: Optional[str] = Field(default=None, max_length=500)
    secret_key: Optional[str] = Field(default=None, max_length=500)
    api_key: Optional[str] = Field(default=None, max_length=500)
    sync_schedule: str = Field(default="0 */4 * * *", max_length=50)
    # Auto-link scanner findings to matching inventory assets. Stored in
    # provider_config; None here means "use the default" (ON for a scanner feed).
    auto_link_assets: Optional[bool] = None
    # Push GRC decisions (false positives, exceptions) to the scanner via its
    # API. Stored in provider_config; default OFF — modifying a customer's
    # scanner configuration is opt-in per connection.
    scanner_writeback: Optional[bool] = None


class ConnectionUpdate(BaseModel):
    connection_name: Optional[str] = None
    console_url: Optional[str] = None
    console_port: Optional[int] = None
    auth_method: Optional[str] = None
    credential_env_prefix: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    access_key: Optional[str] = None
    secret_key: Optional[str] = None
    api_key: Optional[str] = None
    sync_schedule: Optional[str] = None
    is_active: Optional[bool] = None
    auto_link_assets: Optional[bool] = None
    scanner_writeback: Optional[bool] = None


class ExceptionRequestCreate(BaseModel):
    vulnerability_id: int
    connection_id: int
    exception_type: str = Field(..., max_length=50)
    reason: str = Field(..., max_length=50)
    justification: str = Field(..., min_length=10, max_length=2000)
    expires_at: Optional[str] = None


class ExceptionReview(BaseModel):
    review_notes: Optional[str] = Field(default=None, max_length=1000)


def _connection_to_dict(c: IntegrationConnection) -> dict:
    return {
        "id": c.id,
        "tenant_id": c.tenant_id,
        "integration_type": c.integration_type,
        "connection_name": c.connection_name,
        "console_url": c.console_url,
        "console_port": c.console_port,
        "auth_method": c.auth_method,
        "credential_env_prefix": c.credential_env_prefix,
        "username": c.username,
        "has_password": bool(c.password),
        "has_stored_credentials": bool(c.encrypted_credentials),
        "sync_schedule": c.sync_schedule,
        "is_active": c.is_active,
        # Auto-link scanner findings to matching assets — default ON when unset.
        "auto_link_assets": (c.provider_config or {}).get("auto_link_assets", True),
        # Push GRC decisions to the scanner — default OFF when unset (opt-in).
        "scanner_writeback": bool((c.provider_config or {}).get("scanner_writeback", False)),
        "status": c.status,
        "last_sync_at": c.last_sync_at.isoformat() if c.last_sync_at else None,
        "last_sync_status": c.last_sync_status,
        "last_sync_stats": c.last_sync_stats,
        "consecutive_failures": c.consecutive_failures,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


@router.get("/connections")
def list_connections(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
    integration_type: Optional[str] = None,
    is_active: Optional[bool] = None,
    scanners_only: bool = False,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    query = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id,
    )
    if scanners_only:
        # This table holds every connector kind (native help desk/ticketing, dropped
        # Frappe, discovery/WinRM creds, siem, ...). Wizard/onboarding rows can even
        # carry the default vuln_scanner category, so match on scanner adapter type.
        query = query.filter(IntegrationConnection.integration_type.in_(SCANNER_TYPES))
    if integration_type:
        query = query.filter(IntegrationConnection.integration_type == integration_type)
    if is_active is not None:
        query = query.filter(IntegrationConnection.is_active == is_active)

    connections = query.order_by(IntegrationConnection.created_at.desc()).all()
    return {"connections": [_connection_to_dict(c) for c in connections]}


@router.post("/connections", status_code=201)
def create_connection(
    body: ConnectionCreate,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:create")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    user_id = current_user.id

    existing = db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id,
        IntegrationConnection.connection_name == body.connection_name,
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Connection name already exists for this tenant")

    connection = IntegrationConnection(
        tenant_id=tenant_id,
        integration_type=body.integration_type,
        connection_name=body.connection_name,
        console_url=body.console_url,
        console_port=body.console_port,
        auth_method=body.auth_method,
        credential_env_prefix=body.credential_env_prefix,
        username=body.username,
        password=body.password,
        sync_schedule=body.sync_schedule,
        created_by_user_id=user_id,
    )
    # Keys typed into the form are stored ENCRYPTED on the connection (no env
    # vars, no shell). The adapter reads them back at build time.
    _creds = {k: v for k, v in (
        ("access_key", body.access_key),
        ("secret_key", body.secret_key),
        ("api_key", body.api_key),
    ) if v}
    if _creds:
        from grc.services.connector_credentials import encrypt_credentials
        connection.encrypted_credentials = encrypt_credentials(_creds)
    _cfg = {}
    if body.auto_link_assets is not None:
        _cfg["auto_link_assets"] = bool(body.auto_link_assets)
    if body.scanner_writeback is not None:
        _cfg["scanner_writeback"] = bool(body.scanner_writeback)
    if _cfg:
        connection.provider_config = _cfg
    db.add(connection)
    db.commit()
    db.refresh(connection)

    SyncService._audit(db, tenant_id, "connection", connection.id, "create",
                       performed_by_user_id=user_id)

    return {"connection": _connection_to_dict(connection)}


@router.get("/connections/{connection_id}")
def get_connection(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    connection = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found")
    return {"connection": _connection_to_dict(connection)}


@router.put("/connections/{connection_id}")
def update_connection(
    connection_id: int,
    body: ConnectionUpdate,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    user_id = current_user.id

    connection = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found")

    payload = body.dict(exclude_unset=True)
    # These are not columns — they live in provider_config. Pull them out of
    # the generic setattr loop (which would raise on a non-attribute) and merge.
    auto_link = payload.pop("auto_link_assets", None)
    writeback = payload.pop("scanner_writeback", None)
    # Credential keys are not columns — pull them out of the setattr loop and
    # merge them into the encrypted blob (only overwriting keys actually sent).
    _ak = payload.pop("access_key", None)
    _sk = payload.pop("secret_key", None)
    _apik = payload.pop("api_key", None)

    changes = {}
    for field_name, val in payload.items():
        old_val = getattr(connection, field_name)
        if old_val != val:
            changes[field_name] = {"old": str(old_val), "new": str(val)}
            setattr(connection, field_name, val)

    if auto_link is not None:
        cfg = dict(connection.provider_config or {})
        if cfg.get("auto_link_assets") != bool(auto_link):
            changes["auto_link_assets"] = {"old": str(cfg.get("auto_link_assets")), "new": str(bool(auto_link))}
            cfg["auto_link_assets"] = bool(auto_link)
            connection.provider_config = cfg  # reassign so SQLAlchemy flags the JSON dirty

    if writeback is not None:
        cfg = dict(connection.provider_config or {})
        if cfg.get("scanner_writeback") != bool(writeback):
            changes["scanner_writeback"] = {"old": str(cfg.get("scanner_writeback")), "new": str(bool(writeback))}
            cfg["scanner_writeback"] = bool(writeback)
            connection.provider_config = cfg

    if any(v is not None for v in (_ak, _sk, _apik)):
        from grc.services.connector_credentials import encrypt_credentials, decrypt_credentials
        existing_creds = decrypt_credentials(connection.encrypted_credentials)
        if not isinstance(existing_creds, dict):
            existing_creds = {}
        for k, v in (("access_key", _ak), ("secret_key", _sk), ("api_key", _apik)):
            if v:  # only overwrite a key when a non-empty value is submitted
                existing_creds[k] = v
        connection.encrypted_credentials = encrypt_credentials(existing_creds)
        changes["credentials"] = {"old": "***", "new": "***"}

    connection.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(connection)

    if changes:
        SyncService._audit(db, tenant_id, "connection", connection.id, "update",
                           performed_by_user_id=user_id, details={"changes": changes})

    return {"connection": _connection_to_dict(connection)}


def _purge_connection_cascade(db, connection_id: int) -> None:
    """Delete every row that FKs to this integration connection (sync history, audit
    logs, scan records, …) in dependency order, so the connection row itself can be
    removed. Findings are handled by the caller (detached, not deleted). Generic —
    walks information_schema so a newly added child table can't silently block the
    delete the way the ORM cascade gaps did."""
    from sqlalchemy import text as _sql

    def _child_fks(table):
        return db.execute(_sql("""
            SELECT tc.table_name, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
              ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND ccu.table_name = :t AND ccu.column_name = 'id'
        """), {"t": table}).fetchall()

    def _has_id(table):
        return db.execute(_sql(
            "SELECT 1 FROM information_schema.columns WHERE table_name=:t AND column_name='id'"
        ), {"t": table}).fetchone() is not None

    def _cascade(table, ids, depth=0):
        if not ids or depth > 6:
            return
        for ctable, ccol in _child_fks(table):
            if ctable == table:
                continue
            if _has_id(ctable):
                child_ids = [r[0] for r in db.execute(
                    _sql(f'SELECT id FROM "{ctable}" WHERE "{ccol}" = ANY(:ids)'), {"ids": ids}
                ).fetchall()]
                _cascade(ctable, child_ids, depth + 1)
            db.execute(_sql(f'DELETE FROM "{ctable}" WHERE "{ccol}" = ANY(:ids)'), {"ids": ids})

    _cascade("grc_integration_connections", [connection_id])


@router.delete("/connections/{connection_id}")
def delete_connection(
    connection_id: int,
    purge: bool = False,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:delete")),
):
    from sqlalchemy import text as _sql

    tenant_id = get_user_primary_tenant(current_user, db)
    user_id = current_user.id

    connection = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found")

    if purge:
        # HARD delete — permanently remove the connection so its name is freed and it
        # stops cluttering the list. Findings are PRESERVED (detached: connection_id
        # set NULL), only connection-scoped logs are removed.
        name = connection.connection_name
        db.execute(_sql("UPDATE grc_vulnerabilities SET connection_id = NULL WHERE connection_id = :id"),
                   {"id": connection_id})
        _purge_connection_cascade(db, connection_id)
        db.execute(_sql("DELETE FROM grc_integration_connections WHERE id = :id"), {"id": connection_id})
        db.commit()
        logger.info("Hard-deleted integration connection %s (%s) for tenant %s by user %s",
                    connection_id, name, tenant_id, user_id)
        return {"message": "Connection deleted", "id": connection_id, "purged": True}

    # DEFAULT — soft deactivate (keeps config + history; the secrets go, so reactivating asks for them again).
    connection.is_active = False
    connection.status = "deactivated"
    connection.password = None
    connection.encrypted_credentials = None
    connection.oauth_tokens = None
    connection.updated_at = datetime.utcnow()
    db.commit()

    SyncService._audit(db, tenant_id, "connection", connection.id, "deactivate",
                       performed_by_user_id=user_id,
                       details={"connection_name": connection.connection_name})

    return {"message": "Connection deactivated", "id": connection.id, "purged": False}


@router.post("/connections/{connection_id}/test")
def test_connection(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    result = SyncService.test_connection(db, connection_id, tenant_id)
    return {
        "success": result.success,
        "message": result.message,
        "server_version": result.server_version,
        "details": result.details,
    }


@router.post("/connections/{connection_id}/sync")
def trigger_sync(
    connection_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    user_id = current_user.id

    # Validate the connection up front so a bad/inactive one returns an immediate,
    # clear error instead of failing silently in the background worker below.
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connection not found")
    if not conn.is_active:
        raise HTTPException(
            status_code=400,
            detail="Connection is deactivated — reactivate it before syncing.",
        )

    # A real scanner sync makes 200+ sequential API calls and can run 30-120s.
    # Holding the HTTP request open that long trips the dev/reverse-proxy gateway
    # timeout: the browser's request dies and the UI reports "Sync failed" even
    # though the sync actually COMPLETES on the server (it just can't deliver the
    # response). So we run it in a background worker with its own tenant DB
    # session and return immediately; the client polls the connection's
    # last_sync_at / status to see when it lands.
    slug = getattr(request.state, "tenant_slug", None)
    if not slug:
        # No tenant context to reopen a session with in a worker — fall back to
        # the synchronous path rather than silently doing nothing.
        try:
            return SyncService.run_full_sync(
                db, connection_id, tenant_id,
                triggered_by_user_id=user_id, sync_type="manual",
            )
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            logger.exception(f"Sync trigger failed: {e}")
            raise HTTPException(status_code=500, detail="Sync failed — check logs")

    def _run_bg():
        bg = open_tenant_session(slug)
        try:
            SyncService.run_full_sync(
                bg, connection_id, tenant_id,
                triggered_by_user_id=user_id, sync_type="manual",
            )
        except Exception:
            logger.exception("Background sync failed for connection %s", connection_id)
        finally:
            bg.close()

    threading.Thread(
        target=_run_bg, name=f"sync-conn-{connection_id}", daemon=True
    ).start()
    return {
        "status": "running",
        "connection_id": connection_id,
        "message": "Sync started — it runs in the background; the page updates when it finishes.",
    }


class HostedScanRequest(BaseModel):
    targets: str = Field(..., min_length=1, description="Comma/newline-separated hosts, CIDRs or ranges")
    scan_name: Optional[str] = None
    policy_id: Optional[str] = None
    # SCAN-LEVEL credentials (from the discovery credential store) to inject so
    # Nessus authenticates into the target hosts. Typically one winrm + one ssh
    # profile; Nessus applies the right one per host. Empty = the stored host
    # login(s) whose scope covers the targets are attached automatically
    # (hosted_scan._pick_host_profiles); a scan is unauthenticated only when
    # no active winrm/ssh profile applies.
    credential_profile_ids: Optional[List[int]] = None


def _hosted_scan_to_dict(r: HostedScanRun) -> dict:
    return {
        "id": r.id,
        "connection_id": r.connection_id,
        "targets": r.targets,
        "scan_name": r.scan_name,
        "status": r.status,
        "progress": r.progress,
        "hosts_total": r.hosts_total,
        "hosts_done": r.hosts_done,
        "vulns_new": r.vulns_new,
        "vulns_total": r.vulns_total,
        "vulns_closed": r.vulns_closed,
        "vulns_reopened": r.vulns_reopened,
        "policy_id": r.policy_id,
        "error": r.error,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


# Severity keys as Nessus names them on the host object — read directly, no
# per-host call needed (verified against the live /scans/{id} shape).
_SEV_KEYS = ("critical", "high", "medium", "low", "info")


def _nessus_live_detail(db: Session, run: HostedScanRun, tenant_id: int) -> Optional[dict]:
    """The Nessus scan view, live: per-host severity + auth, aggregate severity,
    and scan metadata (policy/scanner/timing). Read straight off Nessus's
    /scans/{id} on each poll, so the Ava panel mirrors what Nessus itself shows
    while the scan runs. Returns None (UI degrades to a simple view) on any error
    or before a Nessus scan id exists."""
    if not run.nessus_scan_id:
        return None
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == run.connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not conn:
        return None
    try:
        detail = SyncService.build_adapter(conn).get_scan_detail(str(run.nessus_scan_id))
    except Exception:
        return None
    info = detail.get("info") or {}
    agg = {k: 0 for k in _SEV_KEYS}
    hosts = []
    for h in (detail.get("hosts") or []):
        counts = {k: int(h.get(k) or 0) for k in _SEV_KEYS}
        for k in _SEV_KEYS:
            agg[k] += counts[k]
        hosts.append({
            "host": h.get("hostname") or "",
            # Nessus leaves `credential` null on an unauthenticated host and
            # populates it once a login authenticates — the real per-host Auth.
            "authenticated": bool(h.get("credential")),
            **counts,
            "total": sum(counts.values()),
        })
    # Weightiest hosts first (Nessus orders by severity, not discovery order).
    hosts.sort(key=lambda x: -(x["critical"] * 5 + x["high"] * 4 + x["medium"] * 3 + x["low"] * 2 + x["info"]))
    start = info.get("scan_start")
    end = info.get("scan_end")
    return {
        "policy": info.get("policy") or "Basic Network Scan",
        "scanner": info.get("scanner_name") or "Local Scanner",
        "status": info.get("status") or run.status,
        "severity_base": info.get("current_severity_base_display") or info.get("current_severity_base") or "CVSS v3.0",
        "start": int(start) if start else None,
        "end": int(end) if end else None,
        "host_count": info.get("hostcount"),
        "severity": agg,
        "hosts": hosts,
    }


@router.post("/connections/{connection_id}/scan-and-sync")
def trigger_hosted_scan(
    connection_id: int,
    body: HostedScanRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    user_id = current_user.id

    # Validate up front so a bad/inactive connection fails fast with a clear
    # error instead of dying silently in the background worker below.
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connection not found")
    if not conn.is_active:
        raise HTTPException(
            status_code=400,
            detail="Connection is deactivated — reactivate it before scanning.",
        )
    if (conn.integration_type or "").lower() not in ("nessus", "tenable"):
        raise HTTPException(status_code=400, detail="Hosted scan requires a nessus/tenable connection.")

    # Validate any requested scan credentials up front, with the SAME filter the
    # worker's resolver uses (active + host-login kind). Without matching it, an
    # inactive or wrong-kind id passes here but is silently dropped by
    # _resolve_credentials, downgrading an authenticated scan to unauthenticated
    # with no error — so reject it now with a clear message instead.
    if body.credential_profile_ids:
        from grc.models import CredentialProfile
        valid_ids = {
            r[0] for r in db.query(CredentialProfile.id).filter(
                CredentialProfile.tenant_id == tenant_id,
                CredentialProfile.id.in_(body.credential_profile_ids),
                CredentialProfile.is_active.is_(True),
                CredentialProfile.kind.in_(("winrm", "ssh")),
            ).all()
        }
        missing = [i for i in body.credential_profile_ids if i not in valid_ids]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Credential profile id(s) not usable for a scan (must be an active Windows/SSH login): {missing}",
            )

    slug = getattr(request.state, "tenant_slug", None)
    if not slug:
        # A hosted scan launches + polls for up to poll_timeout_s (30 min
        # default); running it synchronously would trip every gateway timeout.
        # It MUST run in a background worker, which needs the slug to reopen a
        # tenant session — so refuse rather than silently blocking.
        raise HTTPException(status_code=400, detail="Tenant context unavailable — cannot start a background scan.")

    # Create the tracking row NOW (synchronously) so the caller gets a run_id to
    # poll; the worker only updates it from here on.
    run = HostedScanRun(
        tenant_id=tenant_id,
        connection_id=connection_id,
        targets=body.targets,
        scan_name=body.scan_name or "Ava hosted scan",
        policy_id=body.policy_id,
        status="creating",
        triggered_by_user_id=user_id,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id

    cred_ids = body.credential_profile_ids
    def _run_bg():
        bg = open_tenant_session(slug)
        try:
            run_hosted_scan(bg, run_id, tenant_id, credential_profile_ids=cred_ids)
        except Exception:
            logger.exception("Hosted scan failed for connection %s (run %s)", connection_id, run_id)
        finally:
            bg.close()

    threading.Thread(
        target=_run_bg, name=f"hosted-scan-run-{run_id}", daemon=True
    ).start()
    return {
        "run_id": run_id,
        "status": "running",
        "connection_id": connection_id,
    }


@router.get("/connections/{connection_id}/hosted-scans")
def list_hosted_scans(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
    limit: int = Query(default=20, le=100),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    runs = db.query(HostedScanRun).filter(
        HostedScanRun.tenant_id == tenant_id,
        HostedScanRun.connection_id == connection_id,
    ).order_by(HostedScanRun.id.desc()).limit(limit).all()
    return {"runs": [_hosted_scan_to_dict(r) for r in runs]}


@router.get("/hosted-scans/{run_id}")
def get_hosted_scan(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    run = db.query(HostedScanRun).filter(
        HostedScanRun.id == run_id,
        HostedScanRun.tenant_id == tenant_id,
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Hosted scan run not found")
    data = _hosted_scan_to_dict(run)
    # Live Nessus mirror (per-host severity/auth + scan metadata) — single-run
    # only, so the recent-list endpoint never fans out one Nessus call per row.
    data["nessus"] = _nessus_live_detail(db, run, tenant_id)
    return data


@router.post("/hosted-scans/{run_id}/stop")
def stop_hosted_scan(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    run = db.query(HostedScanRun).filter(
        HostedScanRun.id == run_id,
        HostedScanRun.tenant_id == tenant_id,
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Hosted scan run not found")

    # Best-effort: tell Nessus to stop, then mark the row. The worker's poll loop
    # sees the terminal scan state and won't clobber this 'stopped'.
    if run.nessus_scan_id and run.status in ("creating", "running"):
        conn = db.query(IntegrationConnection).filter(
            IntegrationConnection.id == run.connection_id,
            IntegrationConnection.tenant_id == tenant_id,
        ).first()
        if conn:
            try:
                SyncService.build_adapter(conn).stop_scan(run.nessus_scan_id)
            except Exception:
                logger.exception("stop_scan failed (run=%s scan=%s)", run_id, run.nessus_scan_id)

    run.status = "stopped"
    run.finished_at = datetime.utcnow()
    db.commit()
    return {"status": "stopped"}


@router.delete("/hosted-scans/{run_id}")
def delete_hosted_scan(
    run_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    """Delete a scan session from history. Removes the Ava session row only —
    findings already filed to assets stay, and the Nessus scan definition is
    kept. A still-running scan is stopped on Nessus first so nothing keeps
    scanning untracked; its poller sees the row gone and exits (hosted_scan)."""
    tenant_id = get_user_primary_tenant(current_user, db)
    run = db.query(HostedScanRun).filter(
        HostedScanRun.id == run_id,
        HostedScanRun.tenant_id == tenant_id,
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Hosted scan run not found")

    if run.nessus_scan_id and run.status in ("creating", "running"):
        conn = db.query(IntegrationConnection).filter(
            IntegrationConnection.id == run.connection_id,
            IntegrationConnection.tenant_id == tenant_id,
        ).first()
        if conn:
            try:
                SyncService.build_adapter(conn).stop_scan(run.nessus_scan_id)
            except Exception:
                logger.exception("stop_scan before delete failed (run=%s scan=%s)", run_id, run.nessus_scan_id)

    db.delete(run)
    db.commit()
    return {"deleted": run_id}


@router.get("/connections/{connection_id}/scan-policies")
def list_scan_policies(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.tenant_id == tenant_id,
    ).first()
    if not conn:
        raise HTTPException(status_code=404, detail="Connection not found")
    # Curated built-in Nessus templates worth offering as scan profiles, mapped
    # to friendly names (the scanner ships ~20; most aren't network vuln scans).
    _TEMPLATE_LABELS = {
        "basic": "Basic Network Scan",
        "advanced": "Advanced Scan",
        "patch_audit": "Credentialed Patch Audit",
        "webapp": "Web Application Tests",
        "malware": "Malware Scan",
        "discovery": "Host Discovery",
    }
    try:
        adapter = SyncService.build_adapter(conn)
        out = []
        # Saved user policies first (a client's own tuned recipes).
        for p in (adapter.get_policies() or []):
            if p.get("id") is not None:
                out.append({"id": str(p.get("id")), "name": p.get("name"), "kind": "policy"})
        # Then the useful built-in templates, so the picker is never empty even
        # on a Nessus with zero saved policies. id = template uuid (create_scan
        # resolves it); friendly name for display.
        by_name = {str(t.get("name")): t for t in (adapter.get_scan_templates() or [])}
        for key, label in _TEMPLATE_LABELS.items():
            t = by_name.get(key)
            if t and t.get("uuid"):
                out.append({"id": str(t.get("uuid")), "name": label, "kind": "template"})
        return {"policies": out}
    except Exception:
        # Never 500 a policy picker — return empty so the UI just offers the default.
        logger.exception("scan-policies fetch failed (conn=%s)", connection_id)
        return {"policies": [], "note": "Could not fetch policies from the scanner."}


@router.get("/connections/{connection_id}/scan-credentials")
def list_scan_credentials(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
):
    """Host credential profiles (winrm/ssh) available to inject into a hosted
    scan — the picker for authenticated scanning. Reuses the discovery
    credential store; the secret/private key is NEVER returned. Never 500s."""
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        from grc.models import CredentialProfile
        profiles = db.query(CredentialProfile).filter(
            CredentialProfile.tenant_id == tenant_id,
            CredentialProfile.is_active.is_(True),
            CredentialProfile.kind.in_(("winrm", "ssh")),
        ).order_by(CredentialProfile.priority, CredentialProfile.id).all()
        return {"credentials": [
            {
                "id": p.id,
                "name": p.name,
                "kind": p.kind,
                "username": p.username,
                "applies_to_cidrs": p.applies_to_cidrs,
            }
            for p in profiles
        ]}
    except Exception:
        logger.exception("scan-credentials fetch failed (conn=%s)", connection_id)
        return {"credentials": []}


@router.get("/connections/{connection_id}/history")
def get_sync_history(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
    limit: int = Query(default=20, le=100),
    offset: int = Query(default=0, ge=0),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    records, total = SyncService.get_sync_history(db, connection_id, tenant_id, limit, offset)

    return {
        "total": total,
        "records": [
            {
                "id": r.id,
                "sync_type": r.sync_type,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                "duration_ms": r.duration_ms,
                "status": r.status,
                "assets_new": r.assets_new,
                "assets_updated": r.assets_updated,
                "vulns_new": r.vulns_new,
                "vulns_updated": r.vulns_updated,
                "vulns_closed": r.vulns_closed,
                "errors_count": r.errors_count,
            }
            for r in records
        ],
    }


@router.get("/connections/{connection_id}/audit-log")
def get_audit_log(
    connection_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
):
    tenant_id = get_user_primary_tenant(current_user, db)

    query = db.query(IntegrationAuditLog).filter(
        IntegrationAuditLog.tenant_id == tenant_id,
        IntegrationAuditLog.entity_type == "connection",
        IntegrationAuditLog.entity_id == connection_id,
    ).order_by(IntegrationAuditLog.created_at.desc())

    total = query.count()
    records = query.offset(offset).limit(limit).all()

    return {
        "total": total,
        "records": [
            {
                "id": r.id,
                "action": r.action,
                "performed_by": r.performed_by,
                "metadata_info": r.metadata_info,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in records
        ],
    }


@router.get("/exceptions")
def list_exceptions(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    status: Optional[str] = None,
    vulnerability_id: Optional[int] = None,
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    records, total = ExceptionService.list_exception_requests(
        db, tenant_id, status=status, vulnerability_id=vulnerability_id,
        limit=limit, offset=offset,
    )
    return {
        "total": total,
        "records": [
            {
                "id": r.id,
                "vulnerability_id": r.vulnerability_id,
                "connection_id": r.connection_id,
                "exception_type": r.exception_type,
                "reason": r.reason,
                "justification": r.justification[:200],
                "status": r.status,
                "requested_by_user_id": r.requested_by_user_id,
                "reviewed_by_user_id": r.reviewed_by_user_id,
                "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
                "push_status": r.push_status,
                "nexpose_exception_id": r.nexpose_exception_id,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in records
        ],
    }


@router.get("/exceptions/{exception_id}")
def get_exception(
    exception_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    req = ExceptionService.get_exception_request(db, tenant_id, exception_id)
    if not req:
        raise HTTPException(status_code=404, detail="Exception request not found")
    return {
        "id": req.id,
        "vulnerability_id": req.vulnerability_id,
        "connection_id": req.connection_id,
        "exception_type": req.exception_type,
        "reason": req.reason,
        "justification": req.justification,
        "status": req.status,
        "requested_by_user_id": req.requested_by_user_id,
        "reviewed_by_user_id": req.reviewed_by_user_id,
        "reviewed_at": req.reviewed_at.isoformat() if req.reviewed_at else None,
        "review_notes": req.review_notes,
        "push_status": req.push_status,
        "push_error": req.push_error,
        "nexpose_exception_id": req.nexpose_exception_id,
        "expires_at": req.expires_at.isoformat() if req.expires_at else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
    }


@router.post("/exceptions", status_code=201)
def create_exception(
    body: ExceptionRequestCreate,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    expires = None
    if body.expires_at:
        try:
            expires = datetime.fromisoformat(body.expires_at)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid expires_at date format")

    try:
        req = ExceptionService.create_exception_request(
            db, tenant_id,
            vulnerability_id=body.vulnerability_id,
            connection_id=body.connection_id,
            exception_type=body.exception_type,
            reason=body.reason,
            justification=body.justification,
            requested_by_user_id=current_user.id,
            expires_at=expires,
        )
        return {"id": req.id, "status": req.status}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/exceptions/{exception_id}/approve")
def approve_exception(
    exception_id: int,
    body: ExceptionReview,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        result = ExceptionService.approve_exception(
            db, tenant_id, exception_id,
            reviewed_by_user_id=current_user.id,
            review_notes=body.review_notes,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/exceptions/{exception_id}/reject")
def reject_exception(
    exception_id: int,
    body: ExceptionReview,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        result = ExceptionService.reject_exception(
            db, tenant_id, exception_id,
            reviewed_by_user_id=current_user.id,
            review_notes=body.review_notes,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class ExceptionRevoke(BaseModel):
    revoke_reason: Optional[str] = Field(default=None, max_length=1000)


@router.post("/exceptions/{exception_id}/revoke")
def revoke_exception(
    exception_id: int,
    body: ExceptionRevoke,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        result = ExceptionService.revoke_exception(
            db, tenant_id, exception_id,
            revoked_by_user_id=current_user.id,
            revoke_reason=body.revoke_reason,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/exceptions/{exception_id}/withdraw")
def withdraw_exception(
    exception_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        result = ExceptionService.withdraw_exception(
            db, tenant_id, exception_id,
            user_id=current_user.id,
        )
        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/scoring/recalculate/{vulnerability_id}")
def recalculate_score(
    vulnerability_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        return ScoringService.recalculate_vulnerability_score(db, vulnerability_id, tenant_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/scoring/batch-recalculate")
def batch_recalculate(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return ScoringService.batch_recalculate(db, tenant_id, connection_id)


@router.post("/sla/assign-deadlines")
def assign_sla_deadlines(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return SLAIntegrationService.assign_sla_for_synced_vulns(db, tenant_id, connection_id)


@router.get("/sla/breaches")
def get_sla_breaches(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return SLAIntegrationService.check_sla_breaches(db, tenant_id)


@router.post("/sla/send-notifications")
def send_sla_notifications(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return SLAIntegrationService.run_sla_notifications(db, tenant_id)


@router.get("/analytics/overview")
def analytics_overview(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_overview(db, tenant_id, connection_id)


@router.get("/analytics/findings")
def analytics_findings(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
    severity: Optional[str] = Query(default=None, max_length=60),
    state: Optional[str] = Query(default=None, max_length=10),
    search: Optional[str] = Query(default=None, max_length=120),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=0, le=500),
):
    """The scanner findings behind the dashboard tiles (same basis as /analytics/overview), with a total."""
    from .services.analytics_service import FINDING_STATES
    if state and state not in FINDING_STATES:
        raise HTTPException(status_code=400, detail=f"state must be one of {', '.join(FINDING_STATES)}")
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.list_findings(db, tenant_id, connection_id=connection_id, severity=severity,
                                          state=state, search=search, skip=skip, limit=limit)


@router.get("/analytics/trends")
def analytics_trends(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    days: int = Query(default=30, le=365),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_trends(db, tenant_id, days, connection_id)


@router.get("/analytics/mttr")
def analytics_mttr(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_mttr(db, tenant_id, connection_id)


@router.get("/analytics/sla-compliance")
def analytics_sla_compliance(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_sla_compliance(db, tenant_id, connection_id)


@router.get("/analytics/top-assets")
def analytics_top_assets(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    limit: int = Query(default=10, le=50),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_top_affected_assets(db, tenant_id, limit, connection_id)


@router.get("/analytics/scanner-coverage")
def analytics_scanner_coverage(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_scanner_coverage(db, tenant_id, connection_id)


@router.get("/analytics/connection-stats")
def analytics_connection_stats(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("admin:integrations:view")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_connection_stats(db, tenant_id)


@router.get("/analytics/exception-stats")
def analytics_exception_stats(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_exception_analytics(db, tenant_id, connection_id)


@router.get("/analytics/scoring-distribution")
def analytics_scoring_distribution(
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:view")),
    connection_id: Optional[int] = None,
):
    tenant_id = get_user_primary_tenant(current_user, db)
    return AnalyticsService.get_scoring_distribution(db, tenant_id, connection_id)


class ManualControlMapping(BaseModel):
    vulnerability_id: int
    framework_control_id: int
    compliance_impact: str = Field(default="at_risk", max_length=50)
    notes: Optional[str] = Field(default=None, max_length=500)


@router.post("/control-mapping/manual")
def manual_control_mapping(
    body: ManualControlMapping,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth),
    _perm: bool = Depends(require_tenant_permission("vulnerabilities:vulnerability_register:edit")),
):
    tenant_id = get_user_primary_tenant(current_user, db)
    from grc.models import Vulnerability, FrameworkControl, VulnerabilityControlLink

    vuln = db.query(Vulnerability).filter(
        Vulnerability.id == body.vulnerability_id,
        Vulnerability.tenant_id == tenant_id,
    ).first()
    if not vuln:
        raise HTTPException(status_code=404, detail="Vulnerability not found")

    ctrl = db.query(FrameworkControl).filter(
        FrameworkControl.id == body.framework_control_id,
        FrameworkControl.tenant_id == tenant_id,
    ).first()
    if not ctrl:
        raise HTTPException(status_code=404, detail="Framework control not found")

    existing = db.query(VulnerabilityControlLink).filter(
        VulnerabilityControlLink.vulnerability_id == body.vulnerability_id,
        VulnerabilityControlLink.framework_control_id == body.framework_control_id,
    ).first()

    if existing:
        existing.compliance_impact = body.compliance_impact
        existing.mapping_source = "manual"
        existing.confidence_score = 1.0
        existing.notes = body.notes
        existing.is_active = True
        db.commit()
        return {"status": "updated", "link_id": existing.id}

    from datetime import datetime as dt
    link = VulnerabilityControlLink(
        vulnerability_id=body.vulnerability_id,
        framework_control_id=body.framework_control_id,
        compliance_impact=body.compliance_impact,
        mapping_source="manual",
        confidence_score=1.0,
        notes=body.notes,
        is_active=True,
        created_at=dt.utcnow(),
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return {"status": "created", "link_id": link.id}
