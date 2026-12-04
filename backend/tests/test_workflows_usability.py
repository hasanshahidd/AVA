"""Phase 4 backend (hermetic): per-step validation issues, canvas notes, recent real events as test data."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-usability")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401
from grc.models import WorkflowNotification, get_db
from grc.routers.auth_router import require_auth
from grc.modules.workflows import engine
from grc.modules.workflows import router as R
from grc.modules.workflows.models import (
    WfApproval, WfAudit, WfEvent, WfRun, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion,
)

TABLES = (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WorkflowNotification)


def N(i, t, cfg=None, label=None):
    return {"id": i, "type": t, "label": label or i, "config": cfg or {}}


def E(s, t, label=""):
    return {"source": s, "target": t, "label": label}


def test_issues_point_at_the_broken_steps():
    found = engine.issues({"trigger_type": "manual", "graph": {"nodes": [
        N("t", "trigger"), N("a", "action", {"action": "notify.in_app", "params": {}}, label="Tell team"),
        N("w", "wait", {"amount": 0}), N("ok", "end")], "edges": [E("t", "a"), E("a", "w"), E("w", "ok")]}})
    by_msg = {i["message"]: i["node_ids"] for i in found}
    assert any(ids == ["a"] for m, ids in by_msg.items() if "Users" in m)
    assert any(ids == ["w"] for m, ids in by_msg.items() if "wait needs" in m)
    assert not any("ok" in ids for ids in by_msg.values())


def test_workflow_level_issues_have_no_step():
    found = engine.issues({"trigger_type": "nope", "graph": {"nodes": [N("t", "trigger")], "edges": []}})
    assert found and all(i["node_ids"] == [] for i in found)


def test_notes_never_run_and_cannot_be_connected():
    ok = {"trigger_type": "manual", "graph": {"nodes": [N("t", "trigger"), N("n", "note", {"text": "why this exists"}), N("e", "end")],
                                              "edges": [E("t", "e")]}}
    assert engine.validate(ok) == []
    bad = {**ok, "graph": {**ok["graph"], "edges": [E("t", "n")]}}
    assert any("note can't be connected" in e for e in engine.validate(bad))
    long = {**ok, "graph": {**ok["graph"], "nodes": [N("t", "trigger"), N("n", "note", {"text": "x" * 2001})]}}
    assert any("2000 characters" in e for e in engine.validate(long))


class _User:
    def __init__(self, uid):
        self.id, self.username, self.is_active, self.email = uid, f"u{uid}", True, None


@pytest.fixture
def api(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in TABLES:
        m.__table__.create(eng)
    Session = sessionmaker(bind=eng)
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


def test_sample_events_are_recent_matching_and_tenant_scoped(api):
    c, Session, state = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    c.put(f"/workflows/{wf['id']}", json={"trigger_type": "event", "trigger_event": "ticket.created"})
    s = Session()
    for i in range(30):
        s.add(WfEvent(tenant_id=1, name="ticket.created", payload={"ticket_id": i}))
    s.add(WfEvent(tenant_id=1, name="asset.created", payload={"asset_id": 1}))
    s.add(WfEvent(tenant_id=2, name="ticket.created", payload={"ticket_id": 999}))
    s.commit()
    s.close()
    ev = c.get(f"/workflows/{wf['id']}/sample-events?limit=100").json()
    assert len(ev) == 25 and ev[0]["payload"] == {"ticket_id": 29}            # newest first, capped
    assert all("ticket_id" in e["payload"] and e["payload"]["ticket_id"] != 999 for e in ev)
    c.put(f"/workflows/{wf['id']}", json={"trigger_type": "manual"})
    assert c.get(f"/workflows/{wf['id']}/sample-events").json() == []
    state["tenant"] = 2
    assert c.get(f"/workflows/{wf['id']}/sample-events").status_code == 404


def test_validate_endpoint_returns_issues_with_steps(api):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    g = {"nodes": [N("trigger", "trigger"), N("a", "action", {"action": "notify.in_app", "params": {}}, label="Bell")],
         "edges": [E("trigger", "a")]}
    c.put(f"/workflows/{wf['id']}", json={"graph": g})
    r = c.post(f"/workflows/{wf['id']}/validate").json()
    assert r["errors"] and any(i["node_ids"] == ["a"] for i in r["issues"])
