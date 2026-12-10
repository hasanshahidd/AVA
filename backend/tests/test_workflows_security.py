"""Phase 7 security review regressions (hermetic, SQLite): run fan-out loops, hidden actions,
sub-workflows around an approval gate, who may give a go-ahead, forged decisions,
access-list side doors, everyone's approvals, and hostile import files."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-security")

import json

import pytest

from grc.modules.workflows import actions as A
from grc.modules.workflows import engine
from grc.modules.workflows.models import WfApproval, WfRun
from test_workflows_governance import ADMIN, CREATOR, EDITOR, OUTSIDER, RUNNER, api  # noqa: F401  (fixture)


def N(i, t, cfg=None):
    return {"id": i, "type": t, "label": i, "config": cfg or {}, "position": {"x": 0, "y": 0}}


def E(s, t, label=""):
    return {"source": s, "target": t, "label": label}


def _wf(nodes, edges, **kw):
    return {"trigger_type": "manual", "graph": {"nodes": nodes, "edges": edges}, **kw}


PENTEST = N("p", "action", {"action": "pentest.start_run", "params": {"asset_ids": "1"}})


# ── engine validation ──────────────────────────────────────────────────────

def test_for_each_that_loops_back_is_refused():
    errs = engine.validate(_wf([N("t", "trigger"), N("fe", "for_each", {"items": "1,2,3"})],
                               [E("t", "fe"), E("fe", "fe", "each")]))
    assert any("lead back to itself" in e for e in errs)


def test_parallel_that_loops_back_is_refused():
    errs = engine.validate(_wf([N("t", "trigger"), N("par", "parallel", {"branches": 2}), N("x", "set_vars", {"vars": [{"name": "a", "value": "1"}]})],
                               [E("t", "par"), E("par", "x", "branch_1"), E("x", "par"), E("par", "par", "branch_2")]))
    assert any("lead back to itself" in e for e in errs)


def test_a_normal_for_each_is_still_fine():
    errs = engine.validate(_wf([N("t", "trigger"), N("fe", "for_each", {"items": "1,2"}), N("e", "end")],
                               [E("t", "fe"), E("fe", "e", "each"), E("fe", "e", "done")]))
    assert not any("lead back" in e for e in errs)


def test_hidden_actions_are_only_for_built_in_workflows():
    g = ([N("t", "trigger"), N("a", "action", {"action": "ctem.approve_plan", "params": {"vulnerability_id": 1}})], [E("t", "a")])
    assert any("built-in" in e for e in engine.validate(_wf(*g)))
    assert not any("built-in" in e for e in engine.validate(_wf(*g, system=True)))


def _gated(appr_cfg):
    return _wf([N("t", "trigger"), N("ap", "approval", {"title": "go", **appr_cfg}), PENTEST, N("e", "end")],
               [E("t", "ap"), E("ap", "p", "approved"), E("ap", "e", "rejected"), E("p", "e")])


def test_gate_approval_cannot_auto_approve_or_take_approvers_from_events():
    assert any("time out" in e for e in engine.validate(_gated({"approver_user_ids": [1], "on_timeout": "approve"})))
    assert any("event data" in e for e in engine.validate(_gated({"approver_user_ids": "{{payload.approver}}"})))
    ok = engine.validate(_gated({"approver_user_ids": [1], "on_timeout": "reject"}))
    assert not any("time out" in e or "event data" in e for e in ok)


# ── runtime ────────────────────────────────────────────────────────────────

@pytest.fixture
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from grc.models import WorkflowNotification
    from grc.modules.workflows.models import WfAudit, WfEvent, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WorkflowNotification):
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_subflow_cannot_skip_the_target_approval_gate(db):
    from grc.modules.workflows.models import WfWorkflow
    target = WfWorkflow(tenant_id=1, name="Pentest", trigger_type="manual", enabled=False,
                        graph={"nodes": [N("t", "trigger"), PENTEST], "edges": [E("t", "p")]})
    db.add(target)
    db.commit()
    parent = WfWorkflow(tenant_id=1, name="Wrapper", trigger_type="manual",
                        graph={"nodes": [N("t", "trigger"), N("s", "subflow", {"workflow_id": target.id})], "edges": [E("t", "s")]})
    db.add(parent)
    db.commit()
    run = engine.start_run(db, parent, trigger_type="manual")
    db.refresh(run)
    assert run.status == "failed" and "can't run as a sub-workflow" in run.error
    assert db.query(WfRun).filter(WfRun.workflow_id == target.id).count() == 0


def test_child_run_cap(db, monkeypatch):
    from grc.modules.workflows.models import WfWorkflow
    monkeypatch.setattr(engine, "MAX_ACTIVE_CHILD_RUNS", 3)
    for _ in range(3):
        db.add(WfRun(tenant_id=1, workflow_id=99, status="waiting", parent_run_id=1, trigger_type="manual", graph={}))
    wf = WfWorkflow(tenant_id=1, name="f", trigger_type="manual", graph={
        "nodes": [N("t", "trigger"), N("fe", "for_each", {"items": "1,2"}), N("e", "end")],
        "edges": [E("t", "fe"), E("fe", "e", "each")]})
    db.add(wf)
    db.commit()
    run = engine.start_run(db, wf, trigger_type="manual")
    db.refresh(run)
    assert run.status == "failed" and "Too many sub-runs" in run.error


def test_decisions_need_the_real_decider(db):
    ctx = A.ActionContext(db, 1, 10, "wf")
    db.add(WfRun(id=10, tenant_id=1, workflow_id=1, status="running", trigger_type="manual", graph={}, parent_run_id=9))
    db.add(WfRun(id=9, tenant_id=1, workflow_id=1, status="waiting", trigger_type="manual", graph={}))
    db.add(WfApproval(tenant_id=1, run_id=9, node_id="ap", title="t", approver_user_ids=[5], status="approved", decided_by_id=5))
    db.commit()
    assert A.human_decision(ctx, 5, "approved")            # decided in the parent run
    assert not A.human_decision(ctx, 5, "rejected")        # wrong decision
    assert not A.human_decision(ctx, 6, "approved")        # someone else named as decider
    with pytest.raises(A.ActionError, match="must be the person who decided"):
        A.ACTIONS["vulnerability.decide_exception"]["fn"](ctx, {"vulnerability_id": 1, "decision": "approve", "decided_by": 6})


# ── API ────────────────────────────────────────────────────────────────────

def _new(c, graph=None, name="Flow"):
    wid = c.post("/workflows", json={"name": name}).json()["id"]
    if graph:
        assert c.put(f"/workflows/{wid}", json={"graph": graph}).status_code == 200
    return wid


TRIVIAL = {"nodes": [N("trigger", "trigger"), N("end", "end")], "edges": [E("trigger", "end")]}


def test_duplicate_and_save_as_template_need_edit_right(api):
    c, _, state = api
    wid = _new(c, TRIVIAL)
    c.put(f"/workflows/{wid}", json={"access": {"editors": [EDITOR], "runners": [RUNNER]}})
    state["user"] = OUTSIDER
    assert c.post(f"/workflows/{wid}/duplicate").status_code == 403
    assert c.post(f"/workflows/{wid}/save-as-template", json={"name": "x"}).status_code == 403
    state["user"] = EDITOR
    assert c.post(f"/workflows/{wid}/duplicate").status_code == 200


def test_subflow_to_a_workflow_you_may_not_run_is_refused(api):
    c, _, state = api
    target = _new(c, TRIVIAL, "Restricted")
    c.put(f"/workflows/{target}", json={"access": {"editors": [EDITOR], "runners": []}})
    state["user"] = OUTSIDER
    wrapper = _new(c, {"nodes": [N("trigger", "trigger"), N("s", "subflow", {"workflow_id": target}), N("end", "end")],
                       "edges": [E("trigger", "s"), E("s", "end", "done")]}, "Wrapper")
    r = c.post(f"/workflows/{wrapper}/run", json={"payload": {}})
    assert r.status_code == 400 and "aren't allowed to run" in json.dumps(r.json())
    assert c.put(f"/workflows/{wrapper}", json={"enabled": True}).status_code == 400
    state["user"] = EDITOR
    assert c.post(f"/workflows/{wrapper}/run", json={"payload": {}}).status_code in (200, 403)  # wrapper's own access


def test_everyones_approvals_are_admin_only(api):
    c, _, state = api
    state["user"] = OUTSIDER
    assert c.get("/workflows/approvals?mine=false").status_code == 403
    assert c.get("/workflows/approvals").status_code == 200
    state["user"] = ADMIN
    assert c.get("/workflows/approvals?mine=false").status_code == 200


def _export(c, wid):
    return c.get(f"/workflows/{wid}/export").json()


@pytest.mark.parametrize("mutate,code", [
    (lambda d: d["workflow"]["graph"]["nodes"].append(
        {"id": "h", "type": "action", "config": {"action": "ctem.approve_plan", "params": {}}}), 400),
    (lambda d: d["workflow"]["graph"]["nodes"].append(
        {"id": "deep", "type": "note", "config": {"text": "x", "deep": json.loads("[" * 30 + "]" * 30)}}), 400),
    (lambda d: d["workflow"]["graph"]["nodes"][0].update(position={"x": "abc", "y": [1]}), 200),
    (lambda d: d["workflow"].update(description="d" * 50_000, trigger_filter=["not", "a", "dict"]), 200),
])
def test_hostile_import_files(api, mutate, code):
    c, _, _ = api
    doc = _export(c, _new(c, TRIVIAL))
    mutate(doc)
    r = c.post("/workflows/import", content=json.dumps(doc))
    assert r.status_code == code, r.text
    if code == 200:
        assert len(r.json().get("description") or "") <= 2000
        assert isinstance(r.json()["trigger_filter"], dict)


def test_deeply_nested_json_is_a_clean_400(api):
    c, _, _ = api
    r = c.post("/workflows/import", content="[" * 100_000 + "]" * 100_000)
    assert r.status_code in (400, 413)


@pytest.mark.parametrize("slug,active", [("nobody", None), ("sleepy", None), ("Bad.Slug", "x")])
def test_webhook_for_unknown_or_inactive_tenant_opens_no_tenant_db(monkeypatch, slug, active):
    """Master-DB check first: an unknown / inactive tenant (lookup -> None) or a malformed slug is the
    same 401 as a bad signature, and no tenant engine is created."""
    import time

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from grc.modules.itsm_integrations import odata as O
    from grc.modules.workflows import router as R
    opened = []
    monkeypatch.setattr(O, "_active_slug", lambda s: active)
    monkeypatch.setattr("grc.db.open_tenant_session", lambda s: opened.append(s))
    app = FastAPI()
    app.include_router(R.router)
    r = TestClient(app).post(f"/workflows/hooks/{slug}/1", content=b"{}",
                             headers={"X-Caiva-Timestamp": str(int(time.time())), "X-Caiva-Signature": "sha256=00"})
    assert r.status_code == 401 and opened == []
