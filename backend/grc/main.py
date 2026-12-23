import os
import sys
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import Response
from .services.log_redact import install as _install_log_redaction
_install_log_redaction()  # first thing: no agent token (enr_/aak_) reaches any log line, access log included
import email_validator
# Banks often use internal mail domains (corp.local); EmailStr rejects '.local' as special-use.
if "local" in email_validator.SPECIAL_USE_DOMAIN_NAMES:
    email_validator.SPECIAL_USE_DOMAIN_NAMES.remove("local")
from .models import init_master_db
from .audit_logger import should_audit_request, parse_request_payload, write_audit_log
from . import audit_capture  # noqa: F401 — registers the before_flush field-diff listener at startup
from .services import child_follows_host  # noqa: F401 — tracked software follows its host's IP / host name
from .routers import (
    auth_router,
    tenants_router,
    evidence_router,
    risks_router,
    governance_router,
    documents_router,
    assets_router,
    dashboard_router,
    enriched_dashboard_router,
    advanced_erm_router,
    ai_risk_assessment_router,
    is_projects_router,
    tasks_router,
    sso_router,
    entra_router,
    artifacts_router,
)
from .routers import dcc_router, audit_plan_router, nca_risk_router, nca_vuln_router, nca_container_router, nca_templates_router, reference_laws_router, nca_kpi_router
# Criticality Assessments — Information System (ISCA) + Infrastructure Asset (IACA) per bank-provided templates.
from .routers import criticality_assessments_router
# Phase 9 — cross-domain power search + exception-aging analytics.
from .routers import search_router
# Teams — admin CRUD for org teams used by the asset ownership-chain dropdown.
from .routers import teams_router
# Notes / History / derived Alerts for assets + vulnerabilities.
from .routers import entity_extras_router


from .routers.admin_router import router as admin_router
# --- Ava (cybersecurity assurance): non-cyber feature modules removed ---
# Kept: vuln_management, chatbot, workflows, integrations, risk_posture,
# onboarding, asset_discovery, compliance_plugins (+ shared platform/models).
from .modules.vuln_management import vuln_management_router
from .modules.advisories.router import router as advisories_router
from .modules.advisories.automation_api import router as advisory_automation_router
from .modules.helpdesk_native.router import helpdesk_native_router as helpdesk_router
from .modules.chatbot import (
    chatbot_router,
    start_complychat_embedding_worker,
    stop_complychat_embedding_worker,
)
from .modules.workflows import workflows_router, start_runtime as start_workflows_runtime, stop_runtime as stop_workflows_runtime
from .modules.integrations import integrations_router, cloud_connectors_router
from .modules.risk_posture import risk_posture_router
from .modules.onboarding import onboarding_router
from .modules.asset_discovery import asset_discovery_router
from .modules.compliance_plugins import compliance_plugins_router
from .modules.automation import (
    automation_soc2_router,
    automation_frameworks_router,
    automation_common_router,
)
# CTEM Phase-3 scopes/cycles — the only slice of the stripped ERM module Ava keeps
# (the Vulnerabilities → CTEM Scopes board consumes it at /erm/ctem/scopes/*).
from .modules.erm import ctem_scopes_router as erm_ctem_scopes_router
from .routers.connect_wizard_router import router as connect_wizard_router
from .routers.agents_router import router as agents_router
from .routers.software_agents_router import router as software_agents_router
from .routers.admin_ai_usage_router import router as admin_ai_usage_router
from .routers.ai_recommendations_router import router as ai_recommendations_router
from .routers.reporting_router import router as reporting_router
from .middleware.subdomain import TenantMiddleware

app = FastAPI(
    title="Enterprise GRC Platform API's",
    description="Enterprise Governance, Risk, and Compliance platform",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc"
)

def _build_cors_kwargs() -> dict:
    regex = (os.getenv("ALLOWED_ORIGIN_REGEX") or "").strip()
    if regex:
        return {"allow_origin_regex": regex, "allow_origins": []}

    csv_origins = (os.getenv("ALLOWED_ORIGINS") or "").strip()
    if csv_origins:
        return {
            "allow_origins": [o.strip() for o in csv_origins.split(",") if o.strip()],
        }

    return {
        "allow_origin_regex": r"^https?://([a-z0-9-]+\.)?localhost(:[0-9]+)?$",
        "allow_origins": [],
    }


app.add_middleware(
    CORSMiddleware,
    **_build_cors_kwargs(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)

# AI-usage context must be established *inside* tenant resolution so it can read
# the resolved slug off ``scope['state']``. It is a pure-ASGI middleware (unlike
# TenantMiddleware) so the ContextVars it sets survive into the threadpool that
# runs sync endpoints — a BaseHTTPMiddleware here would lose them and every
# provider attempt would be dropped for missing tenant context.
# Added before TenantMiddleware so it ends up inner to it (add_middleware mounts
# outermost).
from .services.ai_usage import AIUsageASGIMiddleware

app.add_middleware(AIUsageASGIMiddleware)

app.add_middleware(TenantMiddleware)


@app.middleware("http")
async def audit_log_middleware(request: Request, call_next):
    if not should_audit_request(request):
        return await call_next(request)

    import time
    import json as _json
    from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
    started_at = time.time()

    # Start ORM-level before/after field-diff capture for this request. The
    # before_flush listener (audit_capture) accumulates column changes on a
    # request-scoped ContextVar; write_audit_log folds them into the one row.
    try:
        from .audit_capture import begin_capture
        request.state._audit_capture_token = begin_capture()
    except Exception:
        request.state._audit_capture_token = None

    request_payload = None
    if request.method.upper() not in {"GET", "DELETE", "HEAD", "OPTIONS"}:
        # Starlette replays this cached body to the route itself; request._receive stays the server's own, so a
        # StreamingResponse's disconnect poll (AI gateway stream=True, report exports) waits for a real disconnect
        # instead of being handed the body again ("Unexpected message received: http.request").
        body = await request.body()
        request_payload = await parse_request_payload(request, body)

    try:
        response = await call_next(request)
        response_error = None
        try:
            status = getattr(response, "status_code", 200)
            ctype = response.headers.get("content-type", "") if hasattr(response, "headers") else ""
            if status >= 400 and "application/json" in ctype.lower():
                body_chunks = [chunk async for chunk in response.body_iterator]
                joined = b"".join(body_chunks)
                if len(joined) <= 16 * 1024:
                    try:
                        response_error = _json.loads(joined.decode("utf-8"))
                    except Exception:
                        response_error = {"raw": joined.decode("utf-8", errors="replace")[:2000]}
                else:
                    response_error = {"truncated": True, "size": len(joined)}
                # Re-attach the body iterator so the client still gets the response.
                response.body_iterator = iterate_in_threadpool(iter([joined]))
        except Exception:
            response_error = None

        # in a worker thread: a pool checkout on the event loop deadlocks the API under load
        await run_in_threadpool(write_audit_log, request, response, started_at, request_payload, response_error)
        return response
    except Exception:
        await run_in_threadpool(write_audit_log, request, Response(status_code=500), started_at, request_payload)
        raise

# NCA routers MUST register BEFORE risks_router and vuln_management_router
# because those expose parametric `/risks/{risk_id}` and `/vulnerabilities/{vuln_id}`
# routes that would otherwise capture `/risks/nca` and `/vulnerabilities/nca`
# and try to parse "nca" as an int (→ 422 Unprocessable Entity).
app.include_router(nca_risk_router)
app.include_router(nca_vuln_router)
app.include_router(nca_container_router)
app.include_router(nca_templates_router)
app.include_router(reference_laws_router)
app.include_router(nca_kpi_router)
app.include_router(criticality_assessments_router.router)

app.include_router(auth_router)
app.include_router(sso_router)
app.include_router(entra_router)
app.include_router(admin_router)
app.include_router(tenants_router)
app.include_router(evidence_router)
app.include_router(risks_router)
app.include_router(governance_router)
app.include_router(documents_router)
app.include_router(assets_router)
# Records behind dashboard figures without a list endpoint (interactive dashboards)
from grc.routers.idash_drills_router import router as idash_drills_router
app.include_router(idash_drills_router)

# Smart asset import (Excel/CSV mapping wizard) — isolated module: grc/modules/asset_import
from grc.modules.asset_import.router import router as asset_import_router
app.include_router(asset_import_router)
# SBP (State Bank of Pakistan) offsite IT-asset inventory — isolated module: grc/modules/sbp_inventory
from grc.modules.sbp_inventory.router import router as sbp_inventory_router
app.include_router(sbp_inventory_router)
# Software license management (entitlements vs installed software -> effective license position) — isolated module: grc/modules/license_management
from grc.modules.license_management.router import router as license_management_router
app.include_router(license_management_router)
# Contract management (customer SLAs, internal OLAs, supplier contracts) — isolated module: grc/modules/contracts
from grc.modules.contracts.router import router as contracts_router
app.include_router(contracts_router)
# Help Desk integrations: machine API keys, ticket/alert intake, outbound webhooks (P5) — grc/modules/itsm_integrations
from grc.modules.itsm_integrations.router import router as itsm_integrations_router
app.include_router(itsm_integrations_router)
# Help Desk REST API v1 (r18-api): its own sub-app (OpenAPI document + JSON errors) at /helpdesk/v1
from grc.modules.itsm_integrations.public_api import api as helpdesk_api_v1
app.mount("/helpdesk/v1", helpdesk_api_v1)
# Scheduled & emailed reports — isolated module: grc/modules/report_scheduler (timed send = Celery beat "scheduled-reports-fan-out" in celery_app.py)
from grc.modules.report_scheduler.router import router as report_scheduler_router
app.include_router(report_scheduler_router)
# Performance (exec) dashboard read-only aggregates — isolated module: grc/modules/exec_dashboard
from grc.modules.exec_dashboard.router import router as exec_dashboard_router
app.include_router(exec_dashboard_router)
# Read-only scheduled health checks on saved database logins — grc/modules/db_health
from grc.modules.db_health.router import router as db_health_router; app.include_router(db_health_router)
from grc.modules.db_health.router_data import router as db_health_data_router; app.include_router(db_health_data_router)
from grc.modules.db_health.router_ops import router as db_health_ops_router; app.include_router(db_health_ops_router)
from grc.modules.db_health.router_perf import router as db_health_perf_router; app.include_router(db_health_perf_router)
# Inventory network diagram — grc/modules/network_map
from grc.modules.network_map.router import router as network_map_router; app.include_router(network_map_router)
# Network monitoring: interface polling, traps / syslog, alarms, maintenance — grc/modules/netmon
from grc.modules.netmon.router import router as netmon_router; app.include_router(netmon_router)
# Network config backup, change detection & compliance — grc/modules/netcfg
from grc.modules.netcfg.router import router as netcfg_router; app.include_router(netcfg_router)
# Traffic analysis (NetFlow / IPFIX / sFlow) + path trace — grc/modules/netflow
from grc.modules.netflow.router import router as netflow_router; app.include_router(netflow_router)
# Business services + SLA, branch collectors (sites), network MCP — grc/modules/netsvc
from grc.modules.netsvc.router import collector_router as netsvc_collector_router, router as netsvc_router; app.include_router(netsvc_router); app.include_router(netsvc_collector_router)
from grc.modules.netsvc.assistant import router as netsvc_assistant_router; app.include_router(netsvc_assistant_router)  # "Ask about your network"
# Interactive dashboards kit: saved views (grc_ui_saved_views) - isolated module: grc/modules/interactive
from grc.modules.interactive.router import router as interactive_ui_router; app.include_router(interactive_ui_router)
# IT Asset Inventory Overview estate composition (read-only) — isolated module: grc/modules/estate_overview
from grc.modules.estate_overview.router import router as estate_overview_router; app.include_router(estate_overview_router)
# AI Pentest assessments (isolated module: grc/modules/pentest)
from grc.modules.pentest.router import router as pentest_router
app.include_router(pentest_router)
# Repo-lane "upload a folder" target (own file so it doesn't collide with the pentest router).
from grc.modules.pentest.upload_router import router as pentest_upload_router
app.include_router(pentest_upload_router)

app.include_router(dashboard_router)
app.include_router(enriched_dashboard_router)
app.include_router(advanced_erm_router)
app.include_router(ai_risk_assessment_router)
app.include_router(ai_recommendations_router)
app.include_router(reporting_router)
app.include_router(artifacts_router)
app.include_router(dcc_router)
app.include_router(audit_plan_router)
app.include_router(is_projects_router)
app.include_router(tasks_router)
app.include_router(vuln_management_router)
app.include_router(advisory_automation_router)  # before advisories_router: its /{advisory_id} would 422 "automation"
app.include_router(advisories_router)  # Advisory module (modules/advisories)
from .modules.platform_backup.router import router as platform_backup_router  # noqa: E402 - Administration → Backups
app.include_router(platform_backup_router)
from .modules.ai_inventory.router import router as ai_inventory_router, saas_router as ai_saas_router  # noqa: E402 - AI Discovery & AI Inventory
app.include_router(ai_inventory_router)
from .modules.ai_inventory.criticality import router as ai_criticality_router  # noqa: E402 - "ai" kind of Criticality Assessments
app.include_router(ai_criticality_router)
from .modules.ai_inventory.repo_webhook import webhook_router as ai_repo_webhook_router  # noqa: E402 - public, HMAC-signed
app.include_router(ai_repo_webhook_router)
app.include_router(ai_saas_router)
from .modules.software_enforce.router import router as software_enforce_router  # noqa: E402 - reject / stop software on PCs
app.include_router(software_enforce_router)
from .modules.ai_models.router import router as ai_models_router  # noqa: E402 - AI model connections (evaluations, gateway)
app.include_router(ai_models_router)
from .modules.ai_keys.router import router as ai_keys_router  # noqa: E402 - AI keys found on PCs + provider usage
app.include_router(ai_keys_router)
from .modules.api_security.router import router as api_security_router  # noqa: E402 - API catalogue + API scan lane
app.include_router(api_security_router)
from .modules.api_security.code_discovery.router import router as api_code_router  # noqa: E402 - API list from the code
app.include_router(api_code_router)
from .modules.api_security.router_sources import router as api_sources_router  # noqa: E402 - API categories, bank API map, discovery sources
app.include_router(api_sources_router)
from .modules.ai_evaluations.router import router as ai_evaluations_router  # noqa: E402 - LLM evaluations (§8.22)
app.include_router(ai_evaluations_router)
from .modules.ai_observability.router import router as ai_observability_router  # noqa: E402 - AI observability (§8.27)
app.include_router(ai_observability_router)
from .modules.ai_vendors.router import router as ai_vendors_router  # noqa: E402 - AI vendors (gap 4, its own page)
app.include_router(ai_vendors_router)
from .modules.ai_systems.router import router as ai_systems_router  # noqa: E402 - AI systems, use cases, AI risks (gap 3)
app.include_router(ai_systems_router)
from .modules.ai_observability.router_ingest import router as ai_otel_ingest_router  # noqa: E402 - OTLP ingest, key auth (/otel/v1)
app.include_router(ai_otel_ingest_router)
from .modules.data_protection.router import router as data_protection_router  # noqa: E402 - Data protection page
app.include_router(data_protection_router)
from .modules.data_protection.router_ext import router as data_protection_ext_router  # noqa: E402 - browser extension, key auth
app.include_router(data_protection_ext_router)
app.include_router(helpdesk_router)
app.include_router(chatbot_router)
# Business Continuity Management — unique /bcm prefix, order-independent.
app.include_router(workflows_router)
app.include_router(integrations_router)
# Track A / Phase 7 — Cloud connector framework. Lives at `/cloud-connectors`
# so it doesn't collide with the existing `/integrations` Nessus/Nexpose
# routes; the legacy connections page keeps working unchanged.
app.include_router(cloud_connectors_router)
# External-connector framework (Ticketing / SIEM / Pen-test / Collab /
# Transcribe). Lives at `/connectors` alongside `/cloud-connectors` and
# the legacy `/integrations` vuln-scanner routes; each surface owns its
# own provider catalogue and credential storage.
from .modules.connectors.router import router as connectors_router  # noqa: E402
app.include_router(connectors_router)
# Phase 9 — cross-domain power search + exception-aging analytics.
app.include_router(search_router)
from .modules.global_search.router import router as global_search_router  # noqa: E402
app.include_router(global_search_router)
# Teams — admin CRUD for org teams + asset owning-team dropdown.
app.include_router(teams_router)
# Notes, History, derived Alerts for assets + vulnerabilities.
app.include_router(entity_extras_router.router)

# CIS integration routers — additive only; existing routes unchanged.
app.include_router(risk_posture_router)
app.include_router(onboarding_router)
app.include_router(asset_discovery_router)
from .modules.cis_dashboard.router import router as cis_dashboard_router   # noqa: E402 - before the /{plugin_id} routes
app.include_router(cis_dashboard_router)
app.include_router(compliance_plugins_router)
# Automation control library — SOC 2 quantitative + framework-aware control
# libraries over the SCF catalog. `common` MUST be registered before the
# {framework} router so /automation/common/* matches the literal route, not the
# {framework} path param (framework="common").
app.include_router(automation_soc2_router)
app.include_router(automation_common_router)
app.include_router(automation_frameworks_router)
# CTEM scopes/cycles — mounted under /erm so the paths are /erm/ctem/scopes/*
# (matches the CTEM Scopes board's API calls). Router carries its own /ctem/scopes prefix.
app.include_router(erm_ctem_scopes_router, prefix="/erm")
app.include_router(connect_wizard_router)
app.include_router(agents_router)
app.include_router(software_agents_router)
app.include_router(admin_ai_usage_router)
from .ai_gateway.router import router as ai_guardrails_router  # noqa: E402 - AI gateway admin (settings, test, activity)
app.include_router(ai_guardrails_router)
from .ai_gateway.calls_router import router as ai_calls_router  # noqa: E402 - /admin/ai-usage/calls: CAIVA's own AI calls in depth
app.include_router(ai_calls_router)
from .ai_gateway.customer.router import router as ai_gateway_admin_router  # noqa: E402 - customer AI gateway: keys, routes, monitoring
app.include_router(ai_gateway_admin_router)
from .ai_gateway.customer.router_v1 import router as ai_gateway_v1_router  # noqa: E402 - customer AI gateway: OpenAI-compatible API (virtual keys)
app.include_router(ai_gateway_v1_router)
from .ai_gateway.customer.mcp_router import public as ai_gateway_mcp_router, router as ai_gateway_mcp_admin_router  # noqa: E402 - MCP gateway
app.include_router(ai_gateway_mcp_admin_router)
app.include_router(ai_gateway_mcp_router)
if "pytest" not in sys.modules:
    # load Presidio + NeMo in the background now (this app is mounted, so startup events do not fire here)
    from .ai_gateway.detectors import warm_up as _ai_gateway_warm_up  # noqa: E402
    _ai_gateway_warm_up()


@app.on_event("startup")
def on_startup():
    init_master_db()

    # NOTE: the Help Desk ITSM boot heal (schema self-heal + data/governance/dept
    # seed) is NOT here. grc_app is MOUNTED as a sub-app under backend/main.py and
    # Starlette does not fire startup events for mounted sub-apps, so this whole
    # handler never runs in the web process. The heal now runs from the ROOT app's
    # startup via itsm_seed.run_boot_heal(). (The other startup work below has the
    # same caveat — it only runs where this handler is invoked directly, e.g. tests
    # or a non-mounted launch.)

    # Ava: compliance schema self-heal removed along with the compliance module.

    start_workflows_runtime()  # honours DISABLE_WORKFLOWS_RUNTIME

    _disable_complychat_embedding_worker = os.getenv("DISABLE_COMPLYCHAT_EMBED_WORKER", "").strip().lower()
    _embed_worker_autostart = os.getenv("COMPLYCHAT_EMBED_WORKER_AUTOSTART", "true").strip().lower()
    if _disable_complychat_embedding_worker not in ("1", "true", "yes", "on") and _embed_worker_autostart in ("1", "true", "yes", "on"):
        start_complychat_embedding_worker()

    # Re-attach the poll+sync loop to any hosted (Flow 1) scan left in-flight when
    # we last stopped — the poll thread is in-process and dies on restart, so a
    # scan that finishes while we're down would otherwise never sync its findings.
    # Enumerate ALL active tenants so resume re-attaches in-flight scans for every tenant
    # (fwbl, jsbl, …), not just 'ava'. Registry is in the master catalog.
    try:
        from grc.db import MasterSession
        from grc.models import Tenant
        _m = MasterSession()
        try:
            _tenant_slugs = [t.slug for t in _m.query(Tenant).filter(Tenant.is_active.is_(True)).all() if t.slug]
        finally:
            _m.close()
    except Exception:  # noqa: BLE001
        import logging as _logging
        _logging.getLogger(__name__).warning("tenant enumeration for resume failed; using 'ava' only", exc_info=True)
        _tenant_slugs = [os.getenv("AVA_TENANT_SLUG", "ava")]

    for _ts in _tenant_slugs:
        try:
            from grc.modules.integrations.services.hosted_scan import resume_inflight_hosted_scans
            resume_inflight_hosted_scans(_ts)
        except Exception:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger(__name__).warning("hosted-scan resume-on-startup skipped for %s", _ts, exc_info=True)

    # Same for AVA pentest Find scans (grc_pentest_scan_jobs): their worker thread dies on restart
    # too, so re-drive nessus/openvas and fail the in-process ones with a clear reason instead of
    # leaving them stuck 'running'.
    for _ts in _tenant_slugs:
        try:
            from grc.modules.pentest.service import resume_inflight_scans
            resume_inflight_scans(_ts)
        except Exception:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger(__name__).warning("pentest resume-on-startup skipped for %s", _ts, exc_info=True)

    # Auto-start the pentest MCP fleet's PERSISTENT backends (HexStrike's :8888 server, and the
    # Greenbone/OpenVAS stack when built) so scanners are available without a manual restart — a WSL
    # restart otherwise kills them. Non-blocking (daemon thread) + fault-tolerant.
    if os.getenv("DISABLE_PENTEST_FLEET_AUTOSTART", "").strip().lower() not in ("1", "true", "yes", "on"):
        try:
            from grc.modules.pentest.fleet_lifecycle import ensure_fleet_up
            ensure_fleet_up()
        except Exception:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger(__name__).warning("pentest fleet auto-start skipped", exc_info=True)


@app.on_event("shutdown")
def on_shutdown():
    stop_workflows_runtime()
    stop_complychat_embedding_worker()


@app.get("/")
def root():
    return {
        "message": "Enterprise GRC Platform API",
        "version": "1.0.0",
        "modules": [
            "frameworks",
            "controls", 
            "evidence",
            "risks",
            "governance",
            "documents",
            "assets",
            "certifications",
            "advanced-erm",
            "erm",
            "compliance",
            "compliance-assessments",
            "control-library",
            "vuln-management",
            "vendor-risk",
            "workflows"
        ]
    }


@app.get("/health")
def health_check(response: Response):
    """Liveness + readiness. Probes the master DB and Redis broker so HA / monitoring
    actually sees a dependency failure instead of a blind 'healthy'. Returns 503 with
    per-component status when any dependency is down; stays fast with short timeouts."""
    checks: dict[str, str] = {}
    ok = True

    try:
        from sqlalchemy import text as _text
        from grc.db import MasterSession
        _m = MasterSession()
        try:
            _m.execute(_text("SELECT 1"))
            checks["database"] = "ok"
        finally:
            _m.close()
    except Exception as e:  # noqa: BLE001 — health must never raise
        checks["database"] = f"error: {type(e).__name__}"
        ok = False

    try:
        import redis as _redis
        _url = os.environ.get("REDIS_URL") or os.environ.get("CELERY_BROKER_URL") or "redis://127.0.0.1:6379/0"
        _c = _redis.Redis.from_url(_url, socket_connect_timeout=1, socket_timeout=1)
        _c.ping()
        checks["redis"] = "ok"
    except Exception as e:  # noqa: BLE001
        checks["redis"] = f"error: {type(e).__name__}"
        ok = False

    if not ok:
        response.status_code = 503
    return {"status": "healthy" if ok else "degraded", "checks": checks}
