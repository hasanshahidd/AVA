"""Phase 2 (hermetic, SQLite): parallel branches, wait-until, sub-workflows, variables/formulas,
business hours and time-zone schedules, with their edge cases."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-advanced")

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
from grc.modules.workflows import formulas as F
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


def _wf(db, nodes, edges, tenant=1, **kw):
    wf = WfWorkflow(tenant_id=tenant, name=kw.pop("name", "t"), trigger_type="manual",
                    graph={"nodes": nodes, "edges": edges}, **kw)
    db.add(wf)
    db.commit()
    return wf


def _stub(monkeypatch, key, outputs, fn):
    monkeypatch.setitem(A.ACTIONS, key, {**A.ACTIONS["notify.in_app"], "key": key, "params": [], "outputs": outputs, "fn": fn})
    return key


def _settle(db, run, rounds=20):
    """Let the runtime run queued children and joins until nothing changes."""
    for _ in range(rounds):
        runtime.process_queued(db)
        runtime.process_joins(db)
    db.refresh(run)
    return run


# ── parallel ──────────────────────────────────────────────────────────────

def test_parallel_runs_every_branch_then_continues(db, monkeypatch):
    calls = []
    key = _stub(monkeypatch, "test.mark", ["ok"], lambda ctx, p: calls.append(p.get("tag")) or {"ok": p.get("tag")})
    wf = _wf(db, [N("t", "trigger"), N("p", "parallel", {"branches": 3}),
                  N("a", "action", {"action": key, "params": {"tag": "a"}}), N("b", "action", {"action": key, "params": {"tag": "b"}}),
                  N("c", "action", {"action": key, "params": {"tag": "c"}}), N("after", "action", {"action": key, "params": {"tag": "{{vars.b.ok}}-after"}})],
             [E("t", "p"), E("p", "a", "branch_1"), E("p", "b", "branch_2"), E("p", "c", "branch_3"), E("p", "after", "done")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "waiting"
    run = _settle(db, run)
    assert run.status == "completed"
    assert sorted(calls) == ["a", "b", "b-after", "c"]      # branch outputs are usable after the join
    assert run.vars["p"]["branches"] and all(b["status"] == "completed" for b in run.vars["p"]["branches"])


def test_parallel_branch_failure_takes_error_path(db, monkeypatch):
    ok = _stub(monkeypatch, "test.ok", ["ok"], lambda ctx, p: {"ok": True})

    def boom(ctx, p):
        raise A.ActionError("branch broke")
    bad = _stub(monkeypatch, "test.bad", [], boom)
    wf = _wf(db, [N("t", "trigger"), N("p", "parallel", {"branches": 2}), N("a", "action", {"action": ok}),
                  N("b", "action", {"action": bad}), N("err", "action", {"action": ok}), N("done", "end")],
             [E("t", "p"), E("p", "a", "branch_1"), E("p", "b", "branch_2"), E("p", "err", "error"), E("p", "done", "done")])
    run = _settle(db, engine.start_run(db, wf, trigger_type="manual"))
    assert run.status == "completed"
    assert [s.node_id for s in db.query(WfStep).filter(WfStep.run_id == run.id)][-1] == "err"


def test_parallel_with_failure_and_no_error_path_fails(db, monkeypatch):
    def boom(ctx, p):
        raise A.ActionError("x")
    bad = _stub(monkeypatch, "test.bad", [], boom)
    wf = _wf(db, [N("t", "trigger"), N("p", "parallel", {"branches": 2}), N("b", "action", {"action": bad}), N("e", "end")],
             [E("t", "p"), E("p", "b", "branch_1"), E("p", "e", "done")])
    run = _settle(db, engine.start_run(db, wf, trigger_type="manual"))
    assert run.status == "failed" and "parallel branch failed: b: x" in run.error  # no error path: the run fails, like a step
    assert run.vars["p"]["branches"][0]["status"] == "failed"


def test_cancel_parent_cancels_branches(db):
    wf = _wf(db, [N("t", "trigger"), N("p", "parallel", {"branches": 2}),
                  N("w1", "wait", {"amount": 1, "unit": "hours"}), N("w2", "wait", {"amount": 1, "unit": "hours"})],
             [E("t", "p"), E("p", "w1", "branch_1"), E("p", "w2", "branch_2")])
    run = _settle(db, engine.start_run(db, wf, trigger_type="manual"))
    kids = db.query(WfRun).filter(WfRun.parent_run_id == run.id).all()
    assert all(k.status == "waiting" for k in kids)
    engine.cancel(db, run)
    assert all(db.get(WfRun, k.id).status == "cancelled" for k in kids)


@pytest.mark.parametrize("cfg,ok", [({"branches": 2}, True), ({"branches": 5}, True), ({"branches": 1}, False),
                                    ({"branches": 6}, False), ({"branches": "x"}, False)])
def test_parallel_branch_count_validation(cfg, ok):
    errs = engine.validate({"trigger_type": "manual", "graph": {"nodes": [N("t", "trigger"), N("p", "parallel", cfg)],
                                                                "edges": [E("t", "p")]}})
    assert (not any("branches" in e for e in errs)) is ok


def test_branches_may_not_rejoin_the_done_path():
    errs = engine.validate({"trigger_type": "manual", "graph": {
        "nodes": [N("t", "trigger"), N("p", "parallel", {"branches": 2}), N("a", "end"), N("x", "end")],
        "edges": [E("t", "p"), E("p", "a", "branch_1"), E("p", "x", "branch_2"), E("p", "a", "done")]}})
    assert any("branches must end on their own" in e for e in errs)


# ── wait until ────────────────────────────────────────────────────────────

def _lookup_stub(monkeypatch, statuses):
    seq = iter(statuses)

    def fn(ctx, p):
        v = next(seq)
        if isinstance(v, Exception):
            raise v
        return {"status": v}
    monkeypatch.setitem(A.ACTIONS["vulnerability.lookup"], "fn", fn)


def _wu(db, **cfg):
    c = {"check": {"action": "vulnerability.lookup", "params": {"vulnerability_id": 5}},
         "rules": [{"field": "vars.wu.status", "op": "eq", "value": "closed"}], "every_minutes": 15, "timeout_hours": 24, **cfg}
    return _wf(db, [N("t", "trigger"), N("wu", "wait_until", c), N("yes", "end"), N("no", "end")],
               [E("t", "wu"), E("wu", "yes", "met"), E("wu", "no", "timeout")])


def _tick(db, run):
    db.refresh(run)
    run.resume_at = datetime(2000, 1, 1)
    db.commit()
    runtime.process_due_waits(db)
    db.refresh(run)
    return run


def test_wait_until_polls_until_met(db, monkeypatch):
    _lookup_stub(monkeypatch, ["open", A.ActionError("db busy"), "closed"])
    run = engine.start_run(db, _wu(db), trigger_type="manual")
    assert run.status == "waiting"
    step = db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "wu").one()
    assert step.output["last_check"] == {"status": "open"}
    run = _tick(db, run)                              # the check itself failed -> just 'not yet'
    assert run.status == "waiting"
    run = _tick(db, run)
    assert run.status == "completed" and [s.edge for s in db.query(WfStep).filter(WfStep.run_id == run.id)][0] == "met"
    assert run.vars["_until"] == {}


def test_wait_until_times_out(db, monkeypatch):
    _lookup_stub(monkeypatch, ["open"] * 5)
    run = engine.start_run(db, _wu(db, timeout_hours=1), trigger_type="manual")
    db.refresh(run)
    run.vars = {**run.vars, "_until": {"wu": "2000-01-01T00:00:00"}}  # deadline already passed
    db.commit()
    run = _tick(db, run)
    assert run.status == "completed" and run.current_node_id is None
    assert db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == "wu").one().edge == "timeout"


def test_wait_until_in_dry_run_is_met_without_calling(db, monkeypatch):
    _lookup_stub(monkeypatch, [])  # calling it would raise StopIteration
    run = engine.start_run(db, _wu(db), trigger_type="manual", dry_run=True)
    assert run.status == "completed"


@pytest.mark.parametrize("cfg,needle", [
    ({"check": {"action": "helpdesk.set_status", "params": {}}}, "pick what to check"),   # writes are not allowed
    ({"rules": []}, "condition to wait for"), ({"every_minutes": 0}, "every 1 to 1440"),
    ({"timeout_hours": 9999}, "1 to 720 hours"), ({"check": {"action": "vulnerability.lookup", "params": {}}}, "required"),
])
def test_wait_until_validation(cfg, needle):
    c = {"check": {"action": "vulnerability.lookup", "params": {"vulnerability_id": 5}},
         "rules": [{"field": "x", "op": "eq", "value": 1}], "every_minutes": 15, "timeout_hours": 24, **cfg}
    errs = engine.validate({"trigger_type": "manual", "graph": {"nodes": [N("t", "trigger"), N("wu", "wait_until", c)],
                                                                "edges": [E("t", "wu")]}})
    assert any(needle in e for e in errs), errs


# ── sub-workflows ─────────────────────────────────────────────────────────

def test_subflow_runs_child_and_returns_its_outputs(db, monkeypatch):
    key = _stub(monkeypatch, "test.echo", ["got"], lambda ctx, p: {"got": p.get("v")})
    child = _wf(db, [N("t", "trigger"), N("x", "action", {"action": key, "params": {"v": "{{payload.host}}"}})], [E("t", "x")], name="child")
    parent = _wf(db, [N("t", "trigger"), N("s", "subflow", {"workflow_id": child.id, "payload": {"host": "{{payload.h}}"}}),
                      N("after", "action", {"action": key, "params": {"v": "{{vars.s.outputs.x.got}}"}})],
                 [E("t", "s"), E("s", "after", "done")], name="parent")
    run = _settle(db, engine.start_run(db, parent, trigger_type="manual", payload={"h": "web-01"}))
    assert run.status == "completed"
    assert run.vars["s"]["status"] == "completed" and run.vars["after"] == {"got": "web-01"}
    kid = db.get(WfRun, run.vars["s"]["run_id"])
    assert kid.workflow_id == child.id and kid.payload == {"host": "web-01"} and kid.trigger_type == "subflow"


def test_subflow_failure_takes_error_path(db, monkeypatch):
    def boom(ctx, p):
        raise A.ActionError("child broke")
    bad = _stub(monkeypatch, "test.bad", [], boom)
    child = _wf(db, [N("t", "trigger"), N("x", "action", {"action": bad})], [E("t", "x")])
    parent = _wf(db, [N("t", "trigger"), N("s", "subflow", {"workflow_id": child.id}), N("ok", "end"), N("err", "end")],
                 [E("t", "s"), E("s", "ok", "done"), E("s", "err", "error")])
    run = _settle(db, engine.start_run(db, parent, trigger_type="manual"))
    assert run.vars["s"]["status"] == "failed" and "child broke" in run.vars["s"]["error"]
    assert [s.node_id for s in db.query(WfStep).filter(WfStep.run_id == run.id)][-1] == "err"


def test_subflow_without_waiting_continues_at_once(db):
    child = _wf(db, [N("t", "trigger"), N("w", "wait", {"amount": 1, "unit": "days"})], [E("t", "w")])
    parent = _wf(db, [N("t", "trigger"), N("s", "subflow", {"workflow_id": child.id, "wait": False}), N("e", "end")],
                 [E("t", "s"), E("s", "e", "done")])
    assert engine.start_run(db, parent, trigger_type="manual").status == "completed"


def test_subflow_missing_or_other_tenant_workflow_fails(db):
    other = _wf(db, [N("t", "trigger")], [], tenant=2)
    for wid in (9999, other.id):
        wf = _wf(db, [N("t", "trigger"), N("s", "subflow", {"workflow_id": wid})], [E("t", "s")])
        run = engine.start_run(db, wf, trigger_type="manual")
        assert run.status == "failed" and "not found" in run.error


def test_subflow_loop_is_stopped_by_depth(db):
    a = _wf(db, [N("t", "trigger")], [], name="A")
    b = _wf(db, [N("t", "trigger"), N("s", "subflow", {"workflow_id": a.id})], [E("t", "s")], name="B")
    a.graph = {"nodes": [N("t", "trigger"), N("s", "subflow", {"workflow_id": b.id})], "edges": [E("t", "s")]}
    db.commit()
    run = _settle(db, engine.start_run(db, a, trigger_type="manual"), rounds=40)
    deepest = db.query(WfRun).filter(WfRun.status == "failed").all()
    assert any("nested more than" in (r.error or "") for r in deepest)
    assert db.query(WfRun).count() <= engine.MAX_SUBFLOW_DEPTH + 2


@pytest.mark.parametrize("wid,needle", [(None, "pick the workflow"), ("3", "pick the workflow"), (True, "pick the workflow"),
                                        (7, "can't call itself")])
def test_subflow_validation(wid, needle):
    errs = engine.validate({"id": 7, "trigger_type": "manual", "graph": {
        "nodes": [N("t", "trigger"), N("s", "subflow", {"workflow_id": wid})], "edges": [E("t", "s")]}})
    assert any(needle in e for e in errs), errs


# ── set variables ─────────────────────────────────────────────────────────

def test_set_vars_compute_and_feed_later_steps(db, monkeypatch):
    key = _stub(monkeypatch, "test.echo", ["got"], lambda ctx, p: {"got": p.get("v")})
    wf = _wf(db, [N("t", "trigger"), N("v", "set_vars", {"assignments": [
        {"name": "due", "formula": "add_days({{payload.d}}, 7)"}, {"name": "label", "formula": "concat('Due ', {{vars.var.due}})"}]}),
        N("x", "action", {"action": key, "params": {"v": "{{vars.var.label}}"}})], [E("t", "v"), E("v", "x")])
    run = engine.start_run(db, wf, trigger_type="manual", payload={"d": "2026-11-27"})
    assert run.status == "completed" and run.vars["x"]["got"] == "Due 2026-12-04T00:00:00"


def test_bad_formula_fails_the_step_with_a_clear_message(db):
    wf = _wf(db, [N("t", "trigger"), N("v", "set_vars", {"assignments": [{"name": "x", "formula": "1/0"}]})], [E("t", "v")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "failed" and "Division by zero" in run.error


@pytest.mark.parametrize("rows,needle", [
    ([], "at least one variable"), ([{"name": "1x", "formula": "1"}], "must start with a letter"),
    ([{"name": "a", "formula": "1"}, {"name": "a", "formula": "2"}], "set twice"),
    ([{"name": "a", "formula": "open('x')"}], "Unknown function"), ([{"name": "a", "formula": ""}], "empty"),
])
def test_set_vars_validation(rows, needle):
    errs = engine.validate({"trigger_type": "manual", "graph": {
        "nodes": [N("t", "trigger"), N("v", "set_vars", {"assignments": rows})], "edges": [E("t", "v")]}})
    assert any(needle in e for e in errs), errs


# ── business hours + time zones ───────────────────────────────────────────

def test_business_hours_step_waits_until_open(db, monkeypatch):
    monkeypatch.setattr(F, "in_business_hours", lambda now, bh, tz: False)
    monkeypatch.setattr(F, "next_business_start", lambda now, bh, tz: datetime(2030, 1, 7, 4, 0))
    wf = _wf(db, [N("t", "trigger"), N("bh", "business_hours"), N("e", "end")], [E("t", "bh"), E("bh", "e")],
             timezone="Asia/Karachi")
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "waiting" and run.resume_at == datetime(2030, 1, 7, 4, 0)
    engine.resume(db, run, "")
    assert run.status == "completed"
    monkeypatch.setattr(F, "in_business_hours", lambda now, bh, tz: True)
    assert engine.start_run(db, wf, trigger_type="manual").status == "completed"


def test_schedule_follows_the_workflow_time_zone():
    after = datetime(2026, 11, 30, 0, 0)
    assert engine.next_fire("0 9 * * *", after, "Asia/Karachi") == datetime(2026, 11, 30, 4, 0)
    assert engine.next_fire("0 9 * * *", after) == datetime(2026, 11, 30, 9, 0)
    # New York before / after the DST change: 09:00 local = 14:00 then 13:00 UTC
    assert engine.next_fire("0 9 * * *", datetime(2026, 3, 6, 15, 0), "America/New_York") == datetime(2026, 3, 7, 14, 0)
    assert engine.next_fire("0 9 * * *", datetime(2026, 3, 8, 15, 0), "America/New_York") == datetime(2026, 3, 9, 13, 0)


def test_schedule_only_in_business_hours_skips_but_reschedules(db, monkeypatch):
    monkeypatch.setattr(F, "in_business_hours", lambda now, bh, tz: False)
    wf = WfWorkflow(tenant_id=1, name="s", trigger_type="schedule", schedule_cron="*/5 * * * *", enabled=True,
                    next_run_at=datetime(2000, 1, 1), business_hours={**F.DEFAULT_HOURS, "schedule_only": True},
                    graph={"nodes": [N("t", "trigger")], "edges": []})
    db.add(wf)
    db.commit()
    runtime.process_schedules(db)
    db.refresh(wf)
    assert db.query(WfRun).count() == 0 and wf.next_run_at > datetime(2001, 1, 1)


# ── API: time zone, business hours, sub-workflow targets ──────────────────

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


@pytest.mark.parametrize("body,code", [
    ({"timezone": "Asia/Karachi"}, 200), ({"timezone": "UTC"}, 200), ({"timezone": "Mars/Base"}, 400),
    ({"business_hours": {"days": [1, 2], "start": "08:00", "end": "16:00", "holidays": ["2026-12-25"]}}, 200),
    ({"business_hours": {"days": [0], "start": "08:00", "end": "16:00"}}, 400),
    ({"business_hours": {"days": [1], "start": "18:00", "end": "16:00"}}, 400), ({"business_hours": None}, 200),
])
def test_timezone_and_hours_settings(api, body, code):
    c, _, _ = api
    wf = c.post("/workflows", json={"name": "x"}).json()
    r = c.put(f"/workflows/{wf['id']}", json=body)
    assert r.status_code == code, r.text
    if code == 200 and "timezone" in body:
        assert r.json()["timezone"] == body["timezone"]


def test_enabling_with_missing_or_foreign_subflow_target_is_refused(api):
    c, _, state = api
    state["tenant"] = 2
    foreign = c.post("/workflows", json={"name": "theirs"}).json()
    state["tenant"] = 1
    for wid in (foreign["id"], 9999):
        wf = c.post("/workflows", json={"name": "mine"}).json()
        g = {"nodes": [{"id": "trigger", "type": "trigger", "config": {}},
                       {"id": "s", "type": "subflow", "label": "Call", "config": {"workflow_id": wid}}],
             "edges": [{"source": "trigger", "target": "s", "label": ""}]}
        c.put(f"/workflows/{wf['id']}", json={"graph": g})
        assert any("no longer exists" in e for e in c.post(f"/workflows/{wf['id']}/validate").json()["errors"])
        assert c.put(f"/workflows/{wf['id']}", json={"enabled": True}).status_code == 400
