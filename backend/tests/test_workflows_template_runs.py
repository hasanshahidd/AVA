"""Every template RUNS end to end through the real engine (hermetic, SQLite).

Actions are stubbed to return believable outputs (so no other CAIVA module is touched); the
engine, conditions, switches, waits, approvals, for-each children and {{templates}} are real.
Each template runs twice: approvals approved, then approvals rejected. Every run must finish
'completed', no step may fail, and every for-each child run must complete too."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.workflows  # noqa: F401  (library + hooks)
from grc.models import WorkflowNotification
from grc.modules.workflows import actions as A
from grc.modules.workflows import engine, runtime
from grc.modules.workflows.models import WfApproval, WfEvent, WfRun, WfStep, WfWorkflow
from grc.modules.workflows.templates import TEMPLATES
from grc.modules.workflows.triggers import TRIGGERS

FIELDS = {t["event"]: t["fields"] for t in TRIGGERS}


def _sample(name):
    """A plausible value for an action output or payload field, by its name."""
    if name == "ids" or name.endswith("_ids"):
        return [11, 12]
    if name in ("count", "rows", "fetched", "created", "updated", "advisories", "total_assets", "level") or name.endswith("_count"):
        return 2
    if name in ("found", "ok", "sent", "started", "is_open", "created", "already_pending", "internet_facing", "kev_flag"):
        return True
    if name.endswith("_score") or name == "pass_rate":
        return 7.5
    if name.endswith("_id") or name in ("id", "assigned_to", "owner_id", "requested_by", "decided_by"):
        return 7
    return "x"


def _stub(spec):
    outs = {o: _sample(o) for o in spec["outputs"]}
    return lambda ctx, params: dict(outs)


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    for m in (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WorkflowNotification):
        m.__table__.create(eng)
    for key, spec in A.ACTIONS.items():
        monkeypatch.setitem(spec, "fn", _stub(spec))
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _payload(t):
    fields = FIELDS.get(t["trigger_event"], []) if t["trigger_type"] == "event" else []
    p = {f: _sample(f) for f in fields}
    # values the templates route on, so the main path is taken
    p.update({"severity": "critical", "cve_id": "CVE-2026-0001", "ticket_id": 7, "asset_id": 3, "vulnerability_id": 5,
              "user_id": 2, "ci_id": 4, "subject": "s", "host": "h", "title": "t", "ip_address": "10.0.0.1"})
    return p


def _graph_with_people(graph):
    """What the user does at setup: pick approvers / recipients."""
    import copy
    g = copy.deepcopy(graph)
    for n in g["nodes"]:
        if n["type"] == "approval" and not n["config"].get("approver_user_ids"):
            n["config"]["approver_user_ids"] = [1]
    return g


def _drive(db, run, approve):
    """Play the run to the end: decide approvals, fast-forward waits, finish joins. A 'Wait until'
    is met on the approved pass and times out on the rejected pass, so both of its paths run."""
    import copy
    for _ in range(100):
        db.refresh(run)
        for child in db.query(WfRun).filter(WfRun.status == "queued").all():
            engine.advance(db, child)
        if run.status == "running":
            engine.advance(db, run)
            continue
        if run.status != "waiting":
            break
        if (run.vars or {}).get("_join"):
            runtime.process_joins(db)
            continue
        node = next((n for n in (run.graph or {}).get("nodes", []) if n["id"] == run.current_node_id), None)
        if node and node["type"] == "wait_until":
            if approve:   # make the check match now
                g = copy.deepcopy(run.graph)
                next(n for n in g["nodes"] if n["id"] == node["id"])["config"]["rules"] = []
                run.graph = g
            else:         # let it run out of time
                run.vars = {**(run.vars or {}), "_until": {node["id"]: "2000-01-01T00:00:00"}}
            db.commit()
            engine.resume(db, run, "")
            continue
        appr = db.query(WfApproval).filter(WfApproval.run_id == run.id, WfApproval.status == "pending").first()
        if appr:
            engine.decide_approval(db, appr, approve=approve, user_id=1)
        else:
            engine.resume(db, run, "")   # a Wait node: fast-forward
    return run


@pytest.mark.parametrize("approve", [True, False], ids=["approved", "rejected"])
@pytest.mark.parametrize("tpl", TEMPLATES, ids=[t["key"] for t in TEMPLATES])
def test_every_template_runs_to_completion(db, tpl, approve):
    graph = _graph_with_people(tpl["graph"])
    subs = [n for n in graph["nodes"] if n["type"] == "subflow"]
    if subs:   # what the user does at setup: pick the workflow a 'Run workflow' step calls
        target = WfWorkflow(tenant_id=1, name="shared", trigger_type="manual", graph={
            "nodes": [{"id": "t", "type": "trigger", "config": {}}, {"id": "e", "type": "end", "config": {}}],
            "edges": [{"source": "t", "target": "e"}]})
        db.add(target)
        db.commit()
        for n in subs:
            n["config"]["workflow_id"] = target.id
    wf = WfWorkflow(tenant_id=1, name=tpl["name"], trigger_type=tpl["trigger_type"], trigger_event=tpl["trigger_event"],
                    graph=graph)
    db.add(wf)
    db.commit()
    run = engine.start_run(db, wf, trigger_type="manual", payload=_payload(tpl))
    run = _drive(db, run, approve)
    failed = [(s.node_id, s.error) for s in db.query(WfStep).filter(WfStep.status == "failed").all()]
    assert failed == [], failed
    assert run.status == "completed", (run.status, run.error)
    kids = db.query(WfRun).filter(WfRun.parent_run_id == run.id).all()
    assert all(k.status == "completed" for k in kids), [(k.id, k.status, k.error) for k in kids]
    assert db.query(WfStep).filter(WfStep.run_id == run.id).count() >= 1
