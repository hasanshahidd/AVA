"""CAIVA Workflows engine — hermetic (SQLite): templates, rules, validation, branching,
error edges, waits, loop guard, cron."""
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.modules.workflows import actions as A
from grc.modules.workflows import engine
from grc.models import WorkflowNotification as WfNotification
from grc.modules.workflows.models import WfApproval, WfEvent, WfRun, WfStep, WfWorkflow


@pytest.fixture
def db():
    eng = create_engine("sqlite://")
    for m in (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfNotification):
        m.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def N(i, t, cfg=None):
    return {"id": i, "type": t, "label": i, "config": cfg or {}}


def E(s, t, label=""):
    return {"source": s, "target": t, "label": label}


def _wf(db, nodes, edges, **kw):
    wf = WfWorkflow(tenant_id=1, name="t", trigger_type="manual", graph={"nodes": nodes, "edges": edges}, **kw)
    db.add(wf)
    db.commit()
    return wf


def _path(db, run):
    return [s.node_id for s in db.query(WfStep).filter(WfStep.run_id == run.id).order_by(WfStep.id)]


def test_templates_keep_types_and_interpolate():
    scope = {"payload": {"n": 5, "ids": [1, 2], "cve": "CVE-1"}, "vars": {"a": {"x": True}}}
    assert engine.resolve("{{payload.n}}", scope) == 5
    assert engine.resolve("{{ payload.ids }}", scope) == [1, 2]
    assert engine.resolve("Fix {{payload.cve}} now", scope) == "Fix CVE-1 now"
    assert engine.resolve("ids: {{payload.ids}}", scope) == "ids: 1, 2"     # list in text: joined, not ['..']
    assert engine.resolve({"k": ["{{vars.a.x}}", "{{missing.y}}"]}, scope) == {"k": [True, None]}


@pytest.mark.parametrize("op,left,right,expected", [
    ("eq", "Critical", "critical", True), ("eq", 5, "5", True), ("eq", True, "true", True),
    ("ne", "high", "low", True), ("gt", 9.8, "7", True), ("lte", "3", 3, True), ("gt", None, 1, False),
    ("in", "high", "critical, high", True), ("not_in", "low", ["high"], True),
    ("contains", "OpenSSL RCE", "ssl", True), ("exists", "", None, False), ("not_exists", None, None, True),
])
def test_operators(op, left, right, expected):
    assert engine._cmp(op, left, right) is expected


def test_rules_default_to_payload_and_any_all():
    scope = {"payload": {"severity": "high", "kev_flag": False}}
    rules = [{"field": "severity", "op": "eq", "value": "high"}, {"field": "kev_flag", "op": "eq", "value": True}]
    assert engine.eval_rules({"match": "all", "rules": rules}, scope) is False
    assert engine.eval_rules({"match": "any", "rules": rules}, scope) is True
    assert engine.eval_rules({}, scope) is True


def test_validate_catches_broken_graphs():
    errs = engine.validate({"trigger_type": "event", "trigger_event": "nope",
                            "graph": {"nodes": [N("a", "action", {"action": "notify.in_app", "params": {}})],
                                      "edges": [E("a", "zz")]}})
    text = " | ".join(errs)
    assert "trigger event" in text and "exactly one trigger" in text and "missing node" in text
    assert "'Users' is required" in text
    ok = engine.validate({"trigger_type": "manual", "graph": {"nodes": [N("t", "trigger")], "edges": []}})
    assert ok == []


def test_condition_switch_and_end(db):
    wf = _wf(db, [N("t", "trigger"), N("c", "condition", {"rules": [{"field": "sev", "op": "eq", "value": "critical"}]}),
                  N("s", "switch", {"value": "{{payload.host}}", "cases": ["web", "db"]}), N("e", "end"), N("x", "end")],
             [E("t", "c"), E("c", "s", "true"), E("c", "x", "false"), E("s", "e", "db")])
    run = engine.start_run(db, wf, trigger_type="manual", payload={"sev": "Critical", "host": "DB"})
    assert run.status == "completed" and _path(db, run) == ["c", "s", "e"]
    run2 = engine.start_run(db, wf, trigger_type="manual", payload={"sev": "low"})
    assert _path(db, run2) == ["c", "x"]


def test_failing_action_follows_error_edge_or_fails_run(db, monkeypatch):
    def boom(ctx, p):
        raise A.ActionError("nope")
    monkeypatch.setitem(A.ACTIONS, "test.boom", {**A.ACTIONS["notify.in_app"], "key": "test.boom", "params": [], "fn": boom})
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": "test.boom"}), N("h", "end")], [E("t", "a"), E("a", "h", "error")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "completed" and run.vars["error"] == "nope"
    wf2 = _wf(db, [N("t", "trigger"), N("a", "action", {"action": "test.boom"})], [E("t", "a")])
    run2 = engine.start_run(db, wf2, trigger_type="manual")
    assert run2.status == "failed" and "nope" in run2.error
    # only the run that actually failed emits workflow.run_failed (for monitoring workflows)
    assert db.query(WfEvent).filter(WfEvent.name == "workflow.run_failed").count() == 1


def test_wait_then_resume(db):
    wf = _wf(db, [N("t", "trigger"), N("w", "wait", {"amount": 1, "unit": "hours"}), N("e", "end")], [E("t", "w"), E("w", "e")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "waiting" and run.resume_at > datetime.utcnow()
    engine.resume(db, run, "")
    assert run.status == "completed" and _path(db, run) == ["w", "e"]


def test_cycle_is_stopped(db, monkeypatch):
    monkeypatch.setattr(engine, "MAX_STEPS_PER_RUN", 20)
    wf = _wf(db, [N("t", "trigger"), N("c", "condition", {"rules": [{"field": "x", "op": "not_exists"}]})],
             [E("t", "c"), E("c", "c", "true")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "failed" and "loop" in run.error


def test_next_fire_is_utc_and_after():
    nxt = engine.next_fire("0 8 * * 1", datetime(2026, 11, 24, 9, 0))  # Tue -> next Monday 08:00
    assert nxt == datetime(2026, 11, 30, 8, 0)
    assert engine.next_fire("30 6 * * 1-5", datetime(2026, 11, 28, 0, 0)) == datetime(2026, 11, 30, 6, 30)  # Sat -> Mon
    assert engine.next_fire("0 0 * * 0", datetime(2026, 11, 24)) == datetime(2026, 11, 29)  # Sunday
    assert engine.next_fire("0 0 * * 7", datetime(2026, 11, 24)) == datetime(2026, 11, 29)  # 7 = Sunday too
    with pytest.raises(Exception):
        engine.next_fire("not a cron", datetime.utcnow())


def test_cron_day_ranges_starting_sunday():
    after = datetime(2026, 11, 28, 9, 0)  # Saturday after 08:00
    assert engine.next_fire("0 8 * * 0-6", after) == datetime(2026, 11, 29, 8, 0)   # every day -> Sunday
    assert engine.next_fire("0 8 * * 0-4", after) == datetime(2026, 11, 29, 8, 0)   # Sun-Thu work week
    assert engine.next_fire("0 8 * * 1-5/2", after) == datetime(2026, 11, 30, 8, 0)  # mon,wed,fri
    with pytest.raises(Exception):
        engine.next_fire("0 8 * * 5-1", after)


def test_long_pass_is_requeued_then_loop_guard_fails_it(db, monkeypatch):
    from grc.modules.workflows import runtime
    monkeypatch.setattr(engine, "MAX_STEPS_PER_ADVANCE", 5)
    monkeypatch.setattr(engine, "MAX_STEPS_PER_RUN", 12)
    wf = _wf(db, [N("t", "trigger"), N("c", "condition", {"rules": [{"field": "x", "op": "not_exists"}]})],
             [E("t", "c"), E("c", "c", "true")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "queued"  # budget used up -> handed back to the runtime, not stuck in 'running'
    for _ in range(5):
        runtime.process_queued(db)
    db.refresh(run)
    assert run.status == "failed" and "loop" in run.error


def test_engine_crash_fails_run_instead_of_sticking(db):
    wf = _wf(db, [N("t", "trigger"), N("w", "wait", {"amount": 1, "unit": "weeks"}), N("e", "end")],
             [E("t", "w"), E("w", "e")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "failed" and "Engine error" in run.error


def _approval_run(db, **cfg):
    wf = _wf(db, [N("t", "trigger"), N("a", "approval", {"approver_user_ids": [7], "title": "ok?", **cfg}),
                  N("y", "end"), N("n", "end")], [E("t", "a"), E("a", "y", "approved"), E("a", "n", "rejected")])
    run = engine.start_run(db, wf, trigger_type="manual")
    return run, db.query(WfApproval).filter(WfApproval.run_id == run.id).one()


def test_approval_can_only_be_decided_once(db):
    run, appr = _approval_run(db)
    engine.decide_approval(db, appr, approve=True, user_id=7)
    assert run.status == "completed" and _path(db, run) == ["a", "y"]
    with pytest.raises(ValueError):
        engine.decide_approval(db, appr, approve=False, user_id=7)


def test_timeout_after_decision_does_not_resume_again(db):
    from datetime import timedelta
    from grc.modules.workflows import runtime
    run, appr = _approval_run(db, timeout_hours=1)
    run.resume_at = datetime.utcnow() - timedelta(minutes=1)  # deadline already passed...
    db.commit()
    stale = db.query(WfApproval).get(appr.id)
    db.execute(WfApproval.__table__.update().where(WfApproval.id == appr.id).values(status="approved"))
    db.commit()  # ...but a person decided first (the timeout path must not also resume)
    assert runtime.process_due_waits(db) == 0
    db.refresh(run)
    assert run.status == "waiting" and stale is not None


def test_cancel_from_elsewhere_stops_the_pass(db, monkeypatch):
    def cancel_meanwhile(ctx, p):  # another request cancels the run while this action executes
        ctx.db.execute(WfRun.__table__.update().where(WfRun.id == ctx.run_id).values(status="cancelled"))
        return {}
    monkeypatch.setitem(A.ACTIONS, "test.cancel", {"fn": cancel_meanwhile, "params": []})
    wf = _wf(db, [N("t", "trigger"), N("a", "action", {"action": "test.cancel"}),
                  N("b", "action", {"action": "test.cancel"}), N("e", "end")], [E("t", "a"), E("a", "b"), E("b", "e")])
    run = engine.start_run(db, wf, trigger_type="manual")
    assert run.status == "cancelled" and _path(db, run) == ["a"]


def test_approval_timeout_takes_on_timeout_edge(db):
    from datetime import timedelta
    from grc.modules.workflows import runtime
    run, appr = _approval_run(db, timeout_hours=1, on_timeout="reject")
    run.resume_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert runtime.process_due_waits(db) == 1
    db.refresh(run)
    db.refresh(appr)
    assert run.status == "completed" and _path(db, run) == ["a", "n"] and appr.status == "expired"
