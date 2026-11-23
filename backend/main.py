import os
from dotenv import load_dotenv

# Load environment variables from .env file FIRST
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from grc.main import app as grc_app
from grc.models import init_master_db
from grc.startup_seed import ensure_startup_seed_data
from grc.modules.workflow_engine import (
    start_workflow_engine_runtime,
    stop_workflow_engine_runtime,
)

app = FastAPI(title="ComplyVerse GRC Platform API", version="1.0.0")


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

app.mount("/grc", grc_app)

static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

uploads_dir = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(uploads_dir, exist_ok=True)


@app.on_event("startup")
def on_startup():
    init_master_db()
    ensure_startup_seed_data()
    # Help Desk ITSM boot heal (schema self-heal + data/governance/dept seed). MUST
    # run here on the ROOT app: grc_app is mounted as a sub-app and Starlette does
    # not fire startup events for mounted sub-apps, so grc/main.py's on_startup never
    # executes in the web process. Never blocks startup.
    try:
        from grc.modules.helpdesk_native.itsm_seed import run_boot_heal
        run_boot_heal()
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("grc.main").warning("helpdesk boot heal invocation failed", exc_info=True)
    # Fail any discovery run left in-flight when we last stopped - the run executes in a thread/
    # worker that dies on restart, leaving it stuck 'running' and blocking the campaign in-flight
    # guard. Mirrors the pentest resume. Per active tenant; best-effort, never blocks startup.
    try:
        from grc.db import MasterSession
        from grc.models import Tenant
        _m = MasterSession()
        try:
            _disc_slugs = [t.slug for t in _m.query(Tenant).filter(Tenant.is_active.is_(True)).all() if t.slug]
        finally:
            _m.close()
    except Exception:  # noqa: BLE001
        _disc_slugs = [os.getenv("AVA_TENANT_SLUG", "ava")]
    for _ts in _disc_slugs:
        try:
            from grc.modules.asset_discovery.services.executor import reconcile_inflight_discovery_runs
            reconcile_inflight_discovery_runs(_ts)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("grc.main").warning("discovery reconcile-on-startup skipped for %s", _ts, exc_info=True)
        try:  # same for CTEM Validate runs (in-process thread, dies with the old process)
            from grc.services.ai_control_proposals import close_interrupted_runs
            close_interrupted_runs(_ts)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("grc.main").warning("CTEM validate reconcile-on-startup skipped for %s", _ts, exc_info=True)
    if os.getenv("DISABLE_EMBEDDED_WORKFLOW_RUNTIME", "").strip().lower() not in ("1", "true", "yes", "on"):
        start_workflow_engine_runtime()


@app.on_event("shutdown")
def on_shutdown():
    stop_workflow_engine_runtime()


@app.get("/")
def root():
    return {
        "message": "ComplyVerse GRC Platform API",
        "version": "1.0.0",
        "docs": "/grc/docs",
        "health": "/grc/health"
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=4000)
