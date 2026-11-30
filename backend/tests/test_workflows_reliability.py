"""Phase 1 reliability (hermetic, SQLite): automatic retries, resume a failed run, dry run,
concurrency limit, version history + restore, and their edge cases."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-reliability")

from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401
from grc.models import WorkflowNotification, get_db
from grc.routers.auth_router import require_auth
from grc.modules.workflows import actions as A
from grc.modules.workflows import engine, runtime
from grc.modules.workflows import router as R
from grc.modules.workflows.models import (
    WfApproval, WfAudit, WfEvent, WfRun, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion,
)

TABLES = (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WorkflowNotification)


def N(i, t, cfg=None):
    return {"id": i, "type": t, "label": i, "config": cfg or {}}


def E(s, t, label=""):
    return {"source": s, "target": t, "label": label}


@pytest.fixture
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in TABLES:
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


class Flaky:
    """An action that fails the first `fails` calls, then succeeds."""
    def __init__(self, fails):
        self.fails, self.calls = fails, 0

    def __call__(self, ctx, p):
        self.calls += 1
        if self.calls <= self.fails:
            raise A.ActionError(f"network down (call {self.calls})")
        return {"ok": True}


def _action(monkeypatch, fn, key="test.flaky"):
    monkeypatch.setitem(A.ACTIONS, key, {**A.ACTIONS["notify.in_app"], "key": key, "params": [], "outputs": ["ok"], "fn": fn})
    return key


def _wf(db, nodes, edges, **kw):
    wf = WfWorkflow(tenant_id=1, name="t", trigger_type="manual", graph={"nodes": nodes, "edges": edges}, **kw)
    db.add(wf)
    db.commit()
    return wf


def _due(db, run):
    """Fast-forward a run's timer and let the runtime pick it up."""
    db.refresh(run)
    run.resume_at = datetime(2000, 1, 1)
    db.commit()
    runtime.process_due_waits(db)
    db.refresh(run)
    return run


# ── automatic retries ─────────────────────────────────────────────────────

def test_retry_waits_then_succeeds(db, monkeypatch):
    fn = Flaky(2)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key, "retry": {"attempts": 3, "delays_minutes": [5, 15]}}),
                  N("e", "end")], [E("t", "a"), E("a", "e")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "waiting" and fn.calls == 1
    step = db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "a").one()
    assert step.output["attempt"] == 1 and step.output["retry_in_minutes"] == 5 and "call 1" in step.output["last_error"]
    run = _due(db, run)
    assert run.status == "waiting" and fn.calls == 2
    assert db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "a").one().output["retry_in_minutes"] == 15
    run = _due(db, run)
    assert run.status == "completed" and fn.calls == 3
    assert run.vars["_attempts"] == {} and run.vars["a"] == {"ok": True}


def test_retry_exhausted_fails_or_takes_error_edge(db, monkeypatch):
    key = _action(monkeypatch, Flaky(99))
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key, "retry": {"attempts": 2, "delays_minutes": [1]}})],
             [E("t", "a")])
    run = _due(db, engine.start_run(db, wf, trigger_type="manual"))
    assert run.status == "failed" and "call 2" in run.error
    wf2 = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key, "retry": {"attempts": 2}}), N("h", "end")],
              [E("t", "a"), E("a", "h", "error")])
    run2 = _due(db, engine.start_run(db, wf2, trigger_type="manual"))
    assert run2.status == "completed" and "network down" in run2.vars["error"]


def test_no_retry_config_fails_at_once(db, monkeypatch):
    fn = Flaky(1)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key})], [E("t", "a")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "failed" and fn.calls == 1


@pytest.mark.parametrize("cfg,expected", [
    ({}, (1, [5, 15, 30])), ({"retry": {"attempts": 999}}, (10, [5, 15, 30])),
    ({"retry": {"attempts": "x"}}, (1, [5, 15, 30])), ({"retry": {"attempts": -3}}, (1, [5, 15, 30])),
    ({"retry": {"attempts": 3, "delays_minutes": [-1, "a", 2]}}, (3, [2.0])),
    ({"retry": {"attempts": 3, "delays_minutes": []}}, (3, [5, 15, 30])),
])
def test_retry_policy_is_clamped(cfg, expected):
    assert engine.retry_policy(cfg) == expected


def test_cancel_during_retry_wait_stops_it(db, monkeypatch):
    fn = Flaky(5)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key, "retry": {"attempts": 3}})], [E("t", "a")])
    run = engine.start_run(db, wf, trigger_type="manual")
    engine.cancel(db, run)
    run = _due(db, run)
    assert run.status == "cancelled" and fn.calls == 1


# ── resume a failed run ───────────────────────────────────────────────────

def test_resume_failed_run_from_the_failed_step(db, monkeypatch):
    fn = Flaky(1)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key}), N("e", "end")], [E("t", "a"), E("a", "e")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "failed"
    run = engine.resume_failed(db, run)
    assert run.status == "completed" and run.error is None and fn.calls == 2
    with pytest.raises(ValueError):
        engine.resume_failed(db, run)  # completed runs can't be resumed


def test_resume_with_skip_carries_on_after_the_step(db, monkeypatch):
    fn = Flaky(99)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key}), N("w", "wait", {"amount": 1, "unit": "hours"})],
             [E("t", "a"), E("a", "w")])
    run = engine.start_run(db, wf, trigger_type="manual")
    run = engine.resume_failed(db, run, skip=True)
    assert run.status == "waiting" and run.current_node_id == "w" and fn.calls == 1
    step = db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "a").one()
    assert step.output["resumed"] == "skipped"


def test_resume_skip_of_last_step_completes(db, monkeypatch):
    key = _action(monkeypatch, Flaky(99))
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key})], [E("t", "a")])
    run = engine.resume_failed(db, engine.start_run(db, wf, trigger_type="manual"), skip=True)
    assert run.status == "completed"


def test_resume_twice_is_refused(db, monkeypatch):
    """Two people click Resume at once: the second, holding a stale 'failed' run, loses the compare-and-set."""
    key = _action(monkeypatch, Flaky(99))
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key})], [E("t", "a")])
    run = engine.start_run(db, wf, trigger_type="manual")
    other = sessionmaker(bind=db.get_bind())()
    other.query(WfRun).filter(WfRun.id == run.id).update({"status": "running"})  # the first click won
    other.commit()
    other.close()
    assert run.status == "failed"                      # this session still sees the old state
    with pytest.raises(ValueError, match="already resumed"):
        engine.resume_failed(db, run)


def test_resume_without_failed_step_is_refused(db):
    wf = _wf(db, [N("t", "trigger")], [])
    run = WfRun(tenant_id=1, workflow_id=wf.id, trigger_type="manual", status="failed", graph=wf.graph, payload={}, vars={})
    db.add(run)
    db.commit()
    with pytest.raises(ValueError):
        engine.resume_failed(db, run)


# ── dry run ───────────────────────────────────────────────────────────────

def test_dry_run_touches_nothing(db, monkeypatch):
    fn = Flaky(0)
    key = _action(monkeypatch, fn)
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": key, "params": {}}),
                  N("w", "wait", {"amount": 3, "unit": "days"}),
                  N("ap", "approval", {"approver_user_ids": [1], "title": "ok?"}),
                  N("b", "action", {"action": "notify.in_app", "params": {"user_ids": [1], "title": "x"}}),
                  N("loop", "for_each", {"items": "{{payload.ids}}"}), N("c", "action", {"action": key}), N("e", "end")],
             [E("t", "a"), E("a", "w"), E("w", "ap"), E("ap", "b", "approved"), E("b", "loop"),
              E("loop", "c", "each"), E("loop", "e", "done")])
    run = engine.start_run(db, wf, trigger_type="manual", payload={"ids": [1, 2]}, dry_run=True)
    for child in db.query(WfRun).filter(WfRun.parent_run_id == run.id).all():
        engine.advance(db, child)
    assert run.status == "completed" and run.dry_run is True
    assert fn.calls == 0                                   # no real action ran
    assert db.query(WfApproval).count() == 0               # no one was asked
    assert db.query(WorkflowNotification).count() == 0     # no one was notified
    kids = db.query(WfRun).filter(WfRun.parent_run_id == run.id).all()
    assert len(kids) == 2 and all(k.dry_run and k.status == "completed" for k in kids)
    outs = {s.node_id: s.output for s in db.query(WfStep).filter(WfStep.run_id == run.id)}
    assert outs["a"]["simulated"] and outs["w"]["simulated"] and outs["ap"]["decision"] == "approved"


def test_failed_dry_run_does_not_alert_monitoring(db):
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": "no.such.action"})], [E("t", "a")])
    run = engine.start_run(db, wf, trigger_type="manual", dry_run=True)
    assert run.status == "failed"
    assert db.query(WfEvent).filter(WfEvent.name == "workflow.run_failed").count() == 0


# ── concurrency limit ─────────────────────────────────────────────────────

def test_concurrency_limit_queues_then_releases(db):
    wf = _wf(db, [N("t", "trigger"), N("w", "wait", {"amount": 1, "unit": "hours"}), N("e", "end")],
             [E("t", "w"), E("w", "e")], max_concurrent_runs=1)
    r1 = engine.start_run(db, wf, trigger_type="manual")
    r2 = engine.start_run(db, wf, trigger_type="manual")
    r3 = engine.start_run(db, wf, trigger_type="manual")
    assert (r1.status, r2.status, r3.status) == ("waiting", "queued", "queued")
    runtime.process_queued(db)
    db.refresh(r2)
    assert r2.status == "queued"                          # still full
    _due(db, r1)
    assert r1.status == "completed"
    runtime.process_queued(db)
    db.refresh(r2), db.refresh(r3)
    assert (r2.status, r3.status) == ("waiting", "queued")  # one slot -> the oldest goes first


def test_no_limit_means_unlimited(db):
    wf = _wf(db, [N("t", "trigger"), N("w", "wait", {"amount": 1, "unit": "hours"})], [E("t", "w")])
    runs = [engine.start_run(db, wf, trigger_type="manual") for _ in range(5)]
    assert all(r.status == "waiting" for r in runs)


def test_children_of_a_loop_ignore_the_limit(db, monkeypatch):
    key = _action(monkeypatch, Flaky(0))
    wf = _wf(db, [N("t", "trigger"), N("loop", "for_each", {"items": "{{payload.ids}}"}), N("c", "action", {"action": key})],
             [E("t", "loop"), E("loop", "c", "each")], max_concurrent_runs=1)
    run = engine.start_run(db, wf, trigger_type="manual", payload={"ids": [1, 2, 3]})
    runtime.process_queued(db)
    kids = db.query(WfRun).filter(WfRun.parent_run_id == run.id).all()
    assert len(kids) == 3 and all(k.status == "completed" for k in kids)


# ── API: versions, resume, dry run, limits ────────────────────────────────

class _User:
    def __init__(self, uid):
        self.id, self.username, self.is_active = uid, f"u{uid}", True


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


def _graph(label="End"):
    return {"nodes": [{"id": "trigger", "type": "trigger", "label": "T", "config": {}, "position": {"x": 0, "y": 0}},
                      {"id": "end", "type": "end", "label": label, "config": {}, "position": {"x": 0, "y": 170}}],
            "edges": [{"source": "trigger", "target": "end", "label": ""}]}


def test_versions_are_recorded_listed_and_restored(api):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "Patch flow"}).json()
    assert [v["version"] for v in c.get(f"/workflows/{wf['id']}/versions").json()] == [1]
    c.put(f"/workflows/{wf['id']}", json={"graph": _graph("A")})
    c.put(f"/workflows/{wf['id']}", json={"name": "Patch flow v2"})
    c.put(f"/workflows/{wf['id']}", json={"name": "Patch flow v2"})            # no change -> no new version
    c.put(f"/workflows/{wf['id']}", json={"max_concurrent_runs": 3})           # a setting, not the definition
    vs = c.get(f"/workflows/{wf['id']}/versions").json()
    assert [v["version"] for v in vs] == [3, 2, 1] and vs[0]["name"] == "Patch flow v2"
    v2 = c.get(f"/workflows/{wf['id']}/versions/2").json()
    assert v2["graph"]["nodes"][1]["label"] == "A" and v2["name"] == "Patch flow"
    r = c.post(f"/workflows/{wf['id']}/versions/1/restore").json()
    assert r["restored_from"] == 1 and r["version"] == 4 and r["name"] == "Patch flow" and r["disabled"] is False
    assert c.get(f"/workflows/{wf['id']}").json()["graph"]["nodes"] == c.get(f"/workflows/{wf['id']}/versions/1").json()["graph"]["nodes"]
    assert c.get(f"/workflows/{wf['id']}/versions/99").status_code == 404


def test_restoring_an_invalid_version_switches_the_workflow_off(api):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()          # v1: trigger only, manual (valid)
    c.put(f"/workflows/{wf['id']}", json={"graph": _graph()})
    c.put(f"/workflows/{wf['id']}", json={"trigger_type": "event", "trigger_event": "ticket.created"})
    assert c.put(f"/workflows/{wf['id']}", json={"enabled": True}).json()["enabled"] is True
    bad = {"nodes": [{"id": "trigger", "type": "trigger", "config": {}},
                     {"id": "a", "type": "action", "label": "a", "config": {"action": "notify.in_app", "params": {}}}],
           "edges": [{"source": "trigger", "target": "a", "label": ""}]}
    c.put(f"/workflows/{wf['id']}", json={"enabled": False})
    c.put(f"/workflows/{wf['id']}", json={"graph": bad})          # invalid (no users) but disabled: allowed
    v_bad = c.get(f"/workflows/{wf['id']}").json()["version"]
    c.put(f"/workflows/{wf['id']}", json={"graph": _graph()})
    c.put(f"/workflows/{wf['id']}", json={"enabled": True})
    r = c.post(f"/workflows/{wf['id']}/versions/{v_bad}/restore").json()
    assert r["disabled"] is True and r["enabled"] is False


def test_version_history_is_capped_and_deleted_with_the_workflow(api, monkeypatch):
    c, Session, _ = api
    monkeypatch.setattr(R, "MAX_VERSIONS", 3)
    wf = c.post("/workflows", json={"name": "n0"}).json()
    for i in range(1, 6):
        c.put(f"/workflows/{wf['id']}", json={"name": f"n{i}"})
    assert [v["version"] for v in c.get(f"/workflows/{wf['id']}/versions").json()] == [6, 5, 4]
    c.delete(f"/workflows/{wf['id']}")
    s = Session()
    assert s.query(WfWorkflowVersion).count() == 0
    s.close()


def test_versions_and_resume_are_tenant_isolated(api, monkeypatch):
    c, Session, state = api
    wf = c.post("/workflows", json={"name": "mine"}).json()
    s = Session()
    run = WfRun(tenant_id=1, workflow_id=wf["id"], trigger_type="manual", status="failed", graph={}, payload={}, vars={})
    s.add(run)
    s.commit()
    rid = run.id
    s.close()
    state["tenant"] = 2
    assert c.get(f"/workflows/{wf['id']}/versions").status_code == 404
    assert c.post(f"/workflows/{wf['id']}/versions/1/restore").status_code == 404
    assert c.post(f"/workflows/runs/{rid}/resume", json={}).status_code == 404


def test_resume_endpoint_refuses_runs_that_did_not_fail(api):
    c, Session, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    run = c.post(f"/workflows/{wf['id']}/run", json={"payload": {}}).json()
    assert c.post(f"/workflows/runs/{run['id']}/resume", json={}).status_code == 409


def test_dry_run_via_api_is_flagged(api):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    run = c.post(f"/workflows/{wf['id']}/run", json={"payload": {}, "dry_run": True}).json()
    assert run["dry_run"] is True and c.get(f"/workflows/runs/{run['id']}").json()["dry_run"] is True


@pytest.mark.parametrize("value,code", [(0, 400), (1001, 400), (-1, 400), (1, 200), (1000, 200), (None, 200)])
def test_concurrency_limit_validation(api, value, code):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    r = c.put(f"/workflows/{wf['id']}", json={"max_concurrent_runs": value})
    assert r.status_code == code
    if code == 200:
        assert r.json()["max_concurrent_runs"] == value
