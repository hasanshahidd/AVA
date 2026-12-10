"""CAIVA_AI_GOVERNANCE (grc/feature_flags.py): off hides the AI Governance area (routes, beat jobs, search entity,
report datasets, workflow catalog, AI discovery); unset keeps everything. The flag is read at import, so each mode
imports the app in its own interpreter. No database."""
import json
import os
import subprocess
import sys

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROBE = r"""
import json, pytest  # pytest in sys.modules: grc.main skips the guardrail model warm-up
import grc.main as m
from grc.celery_app import celery_app
from grc.feature_flags import public_features
from grc.modules.ai_inventory.service import ai_discovery_enabled
from grc.modules.global_search.permissions import Grants
from grc.modules.global_search.schema import ENTITIES
from grc.modules.workflows.router import catalog, list_templates
from grc.routers import reporting_router as rr
cat = catalog(True)
print("@@" + json.dumps({
    "paths": sorted({getattr(r, "path", "") for r in m.app.routes}),
    "beat": sorted(celery_app.conf.beat_schedule),
    "features": public_features(),
    "discovery": ai_discovery_enabled(None, 1),
    "search_ai": Grants(True, set()).can(ENTITIES["ai_items"].permission),
    "datasets": rr.AVA_DATASET_ALLOWLIST,
    "wf_modules": sorted({x["module"] for x in cat["triggers"] + cat["actions"]}),
}))
"""

GOVERNANCE = ["/ai-inventory/overview", "/ai-inventory/saas", "/ai-models", "/ai/evaluations", "/ai-observability/sessions",
              "/otel/v1", "/ai-gateway", "/ai-gateway/v1", "/criticality-assessments/ai"]
KEPT = ["/admin/ai-usage/overview", "/admin/ai-usage/calls", "/admin/ai-guardrails/settings", "/admin/ai-provider",
        "/agents/ai-catalogue", "/erm/ai-risk-assessment", "/ai-recommendations"]
OBS_BEAT = {"ai-observability-purge-daily", "ai-observability-evals-hourly", "ai-observability-findings-sweep-hourly"}
AI_DATASETS = {"ai_inventory", "ai_usage_exposure", "ai_gateway_usage", "llm_evaluations", "ai_observability_evidence"}


@pytest.fixture(scope="module")
def modes():
    """Import the app with the flag unset and off, in parallel subprocesses."""
    procs = {}
    for mode, value in (("on", None), ("off", "Off")):
        env = {**os.environ, "SESSION_SECRET": os.environ.get("SESSION_SECRET", "test_secret_0123456789_abcdefghijklmnop")}
        env.pop("CAIVA_AI_GOVERNANCE", None)
        if value is not None:
            env["CAIVA_AI_GOVERNANCE"] = value
        procs[mode] = subprocess.Popen([sys.executable, "-c", PROBE], cwd=BACKEND, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                       errors="replace")
    out = {}
    for mode, p in procs.items():
        stdout, stderr = p.communicate(timeout=600)
        assert p.returncode == 0, f"{mode}: import failed\n{stderr[-3000:]}"
        line = next(l for l in stdout.splitlines() if l.startswith("@@"))
        out[mode] = json.loads(line[2:])
    return out


def _has(paths, prefix):
    return any(p == prefix or p.startswith(prefix + "/") for p in paths)


def test_off_hides_governance_routes_and_keeps_caiva_ai(modes):
    paths = modes["off"]["paths"]
    for p in GOVERNANCE:
        assert not _has(paths, p), p
    assert not any(p.startswith(("/ai-inventory", "/ai-gateway", "/ai-observability", "/otel/")) for p in paths)
    for p in KEPT:
        assert _has(paths, p), p
    assert "/agents/report" in paths  # an agent's AI payload still lands on a normal 200


def test_on_keeps_everything(modes):
    paths = modes["on"]["paths"]
    for p in GOVERNANCE + KEPT:
        assert _has(paths, p), p
    assert set(modes["off"]["paths"]) < set(paths)  # off only removes routes


def test_beat_schedule(modes):
    on, off = set(modes["on"]["beat"]), set(modes["off"]["beat"])
    assert OBS_BEAT <= on and not (OBS_BEAT & off)
    assert "ai-gateway-purge-daily" in off
    assert on - off == OBS_BEAT


def test_frontend_flag_discovery_search_reports_workflows(modes):
    on, off = modes["on"], modes["off"]
    assert on["features"] == {"ai_governance": True} and off["features"] == {"ai_governance": False}
    assert on["discovery"] is True and off["discovery"] is False  # no AI probe / collect / ingest when off
    assert on["search_ai"] is True and off["search_ai"] is False  # admins included
    assert AI_DATASETS <= set(on["datasets"]) and not (AI_DATASETS & set(off["datasets"]))
    assert set(on["datasets"]) - set(off["datasets"]) == AI_DATASETS
    assert {"AI Inventory", "AI Governance"} <= set(on["wf_modules"])
    assert not ({"AI Inventory", "AI Governance"} & set(off["wf_modules"]))


@pytest.mark.parametrize("value,expected", [(None, True), ("", True), ("on", True), ("1", True), ("off", False),
                                            ("OFF", False), ("0", False), ("false", False), (" No ", False)])
def test_flag_parsing(monkeypatch, value, expected):
    import importlib
    import grc.feature_flags as ff
    if value is None:
        monkeypatch.delenv("CAIVA_AI_GOVERNANCE", raising=False)
    else:
        monkeypatch.setenv("CAIVA_AI_GOVERNANCE", value)
    try:
        assert importlib.reload(ff).AI_GOVERNANCE_ENABLED is expected
    finally:
        monkeypatch.delenv("CAIVA_AI_GOVERNANCE", raising=False)
        importlib.reload(ff)
