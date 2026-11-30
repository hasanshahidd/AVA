"""Workflows REST API (integration, hermetic): template library + saved templates, use / delete,
duplicate, tenant isolation, and the builder's layout direction surviving save, copy and a run.
SQLite + StaticPool; auth, tenant and permission dependencies overridden."""
import os

os.environ.setdefault("SESSION_SECRET", "test-workflows-api")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401  (library + hooks)
from grc.models import WorkflowNotification, get_db
from grc.routers.auth_router import require_auth
from grc.modules.workflows import router as R
from grc.modules.workflows.models import WfApproval, WfAudit, WfEvent, WfRun, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion
from grc.modules.workflows.templates import TEMPLATES


class _User:
    def __init__(self, uid):
        self.id, self.username, self.is_active = uid, f"u{uid}", True


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WorkflowNotification):
        m.__table__.create(engine)
    Session = sessionmaker(bind=engine)
    state = {"tenant": 1}
    monkeypatch.setattr(R, "_tenant", lambda user, db: state["tenant"])
    app = FastAPI()
    app.include_router(R.router)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_auth] = lambda: _User(7)
    for dep in (R.can_view, R.can_edit, R.can_run):
        app.dependency_overrides[dep] = lambda: True
    return TestClient(app), Session, state


def _flow(direction="LR"):
    return {"direction": direction,
            "nodes": [{"id": "trigger", "type": "trigger", "label": "Trigger", "config": {}, "position": {"x": 0, "y": 0}},
                      {"id": "end", "type": "end", "label": "End", "config": {}, "position": {"x": 320, "y": 0}}],
            "edges": [{"source": "trigger", "target": "end", "label": ""}]}


def _new_wf(c, **body):
    wf = c.post("/workflows", json={"name": "Nightly check", **body}).json()
    return c.put(f"/workflows/{wf['id']}", json={"graph": _flow(), "description": "desc"}).json()


def test_library_lists_builtins_flagged_not_custom(env):
    c, _, _ = env
    ts = c.get("/workflows/templates").json()
    assert len(ts) == len(TEMPLATES)
    assert all(t["custom"] is False and t["steps"] >= 1 for t in ts)


def test_save_as_template_then_use_it(env):
    c, Session, _ = env
    wf = _new_wf(c)
    r = c.post(f"/workflows/{wf['id']}/save-as-template", json={"name": "Night flow", "category": "Ops"})
    assert r.status_code == 200
    key = r.json()["key"]
    assert key.startswith("custom-")

    mine = [t for t in c.get("/workflows/templates").json() if t["custom"]]
    assert [(t["name"], t["module"], t["steps"], t["key"]) for t in mine] == [("Night flow", "Ops", 1, key)]

    # editing the source workflow afterwards must not change the saved template (deep copy)
    c.put(f"/workflows/{wf['id']}", json={"graph": _flow("TB")})
    new = c.post(f"/workflows/templates/{key}/use").json()
    assert new["id"] != wf["id"] and new["enabled"] is False and new["name"] == "Night flow"
    assert new["graph"]["direction"] == "LR" and len(new["graph"]["nodes"]) == 2
    assert new["has_webhook_secret"] is False


def test_save_as_template_defaults_and_validation(env):
    c, _, _ = env
    wf = _new_wf(c)
    t = c.post(f"/workflows/{wf['id']}/save-as-template", json={"category": "   "}).json()
    assert t["name"] == "Nightly check" and t["category"] == "My templates"
    blank = c.post("/workflows", json={"name": "x"}).json()
    c.put(f"/workflows/{blank['id']}", json={"name": "y"})
    assert c.post(f"/workflows/{blank['id']}/save-as-template", json={"name": "   "}).json()["name"] == "y"
    assert c.post("/workflows/9999/save-as-template", json={}).status_code == 404


def test_use_unknown_or_malformed_template_is_404(env):
    c, _, _ = env
    for key in ("custom-9999", "custom-abc", "no-such-template"):
        assert c.post(f"/workflows/templates/{key}/use").status_code == 404


def test_builtin_template_use_still_works(env):
    c, _, _ = env
    key = TEMPLATES[0]["key"]
    wf = c.post(f"/workflows/templates/{key}/use").json()
    assert wf["name"] == TEMPLATES[0]["name"] and wf["enabled"] is False


def test_delete_saved_template(env):
    c, _, _ = env
    wf = _new_wf(c)
    tid = c.post(f"/workflows/{wf['id']}/save-as-template", json={}).json()["id"]
    assert c.delete(f"/workflows/templates/custom/{tid}").json() == {"ok": True}
    assert not [t for t in c.get("/workflows/templates").json() if t["custom"]]
    assert c.delete(f"/workflows/templates/custom/{tid}").status_code == 404


def test_saved_templates_are_tenant_isolated(env):
    c, _, state = env
    wf = _new_wf(c)
    t = c.post(f"/workflows/{wf['id']}/save-as-template", json={}).json()
    state["tenant"] = 2
    assert not [x for x in c.get("/workflows/templates").json() if x["custom"]]
    assert c.post(f"/workflows/templates/{t['key']}/use").status_code == 404
    assert c.delete(f"/workflows/templates/custom/{t['id']}").status_code == 404
    assert c.post(f"/workflows/{wf['id']}/duplicate").status_code == 404
    assert c.post(f"/workflows/{wf['id']}/save-as-template", json={}).status_code == 404


def test_duplicate_is_a_disabled_independent_copy_without_secret(env):
    c, Session, _ = env
    wf = _new_wf(c, trigger_type="webhook")
    c.post(f"/workflows/{wf['id']}/webhook-secret")
    s = Session()
    assert s.get(WfWorkflow, wf["id"]).webhook_secret
    s.close()
    dup = c.post(f"/workflows/{wf['id']}/duplicate").json()
    assert dup["name"] == "Nightly check (copy)" and dup["enabled"] is False
    assert dup["trigger_type"] == "webhook" and dup["has_webhook_secret"] is False
    assert dup["graph"] == c.get(f"/workflows/{wf['id']}").json()["graph"]
    c.put(f"/workflows/{dup['id']}", json={"graph": _flow("TB")})
    assert c.get(f"/workflows/{wf['id']}").json()["graph"]["direction"] == "LR"


def test_layout_direction_is_saved_validated_and_runs(env):
    c, _, _ = env
    wf = _new_wf(c)
    assert c.get(f"/workflows/{wf['id']}").json()["graph"]["direction"] == "LR"
    assert c.post(f"/workflows/{wf['id']}/validate").json()["errors"] == []
    assert c.put(f"/workflows/{wf['id']}", json={"enabled": True}).json()["enabled"] is True
    run = c.post(f"/workflows/{wf['id']}/run", json={"payload": {}}).json()
    assert c.get(f"/workflows/runs/{run['id']}").json()["status"] == "completed"
