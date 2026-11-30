"""Phase 3 (hermetic, SQLite): audit log, per-workflow access, dashboard stats, export / import
(including hostile import files)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-governance")

import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.modules.workflows  # noqa: F401
from grc.models import GRCUser, Role, Tenant, UserRole, WorkflowNotification, get_db
from grc.routers.auth_router import require_auth
from grc.modules.workflows import router as R
from grc.modules.workflows.models import (
    WfApproval, WfAudit, WfEvent, WfRun, WfStep, WfTemplate, WfWorkflow, WfWorkflowVersion,
)

TABLES = (WfWorkflow, WfRun, WfStep, WfEvent, WfApproval, WfTemplate, WfWorkflowVersion, WfAudit, WorkflowNotification,
          GRCUser, Role, UserRole, Tenant)
CREATOR, EDITOR, RUNNER, OUTSIDER, ADMIN = 7, 8, 10, 9, 11


@pytest.fixture
def api(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in TABLES:
        m.__table__.create(eng)
    Session = sessionmaker(bind=eng)
    s = Session()
    s.add(Tenant(id=1, name="Acme", slug="acme", primary_contact_email="owner@acme.test"))
    for uid in (CREATOR, EDITOR, RUNNER, OUTSIDER, ADMIN):
        s.add(GRCUser(id=uid, username=f"u{uid}", email=f"u{uid}@acme.test"))
    s.add(Role(id=1, name="Administrator"))
    s.add(UserRole(user_id=ADMIN, role_id=1, tenant_id=1))
    s.commit()
    s.close()
    state = {"tenant": 1, "user": CREATOR}
    monkeypatch.setattr(R, "_tenant", lambda user, db: state["tenant"])
    app = FastAPI()
    app.include_router(R.router)

    def _db():
        sess = Session()
        try:
            yield sess
        finally:
            sess.close()
    app.dependency_overrides[get_db] = _db

    def _user():
        sess = Session()
        u = sess.get(GRCUser, state["user"])
        sess.expunge(u)
        sess.close()
        return u
    app.dependency_overrides[require_auth] = _user
    for dep in (R.can_view, R.can_edit, R.can_run):
        app.dependency_overrides[dep] = lambda: True
    return TestClient(app), Session, state


def _graph(extra_nodes=(), extra_edges=()):
    return {"nodes": [{"id": "trigger", "type": "trigger", "label": "T", "config": {}, "position": {"x": 0, "y": 0}},
                      {"id": "end", "type": "end", "label": "End", "config": {}, "position": {"x": 0, "y": 170}}, *extra_nodes],
            "edges": [{"source": "trigger", "target": "end", "label": ""}, *extra_edges]}


def _new(c, name="Flow"):
    wf = c.post("/workflows", json={"name": name}).json()
    c.put(f"/workflows/{wf['id']}", json={"graph": _graph()})
    return wf["id"]


# ── audit log ─────────────────────────────────────────────────────────────

def test_audit_records_who_did_what(api):
    c, _, state = api
    wid = _new(c)
    c.put(f"/workflows/{wid}", json={"enabled": True})
    c.post(f"/workflows/{wid}/run", json={"payload": {}})
    c.post(f"/workflows/{wid}/run", json={"payload": {}, "dry_run": True})
    c.put(f"/workflows/{wid}", json={"enabled": False})
    c.post(f"/workflows/{wid}/webhook-secret")
    c.delete(f"/workflows/{wid}")
    log = c.get("/workflows/audit").json()
    actions = [a["action"] for a in reversed(log)]
    assert actions == ["created", "updated", "enabled", "run", "simulated", "disabled", "webhook_secret_rotated", "deleted"]
    assert all(a["user_name"] == "u7" and a["workflow_id"] == wid for a in log)
    assert log[0]["workflow_name"] == "Flow"                      # still readable after the delete
    assert "secret" not in json.dumps([a["detail"] for a in log]).lower().replace("webhook_secret_rotated", "")


def test_audit_is_per_tenant_and_filterable(api):
    c, _, state = api
    a, b = _new(c, "A"), _new(c, "B")
    assert {x["workflow_id"] for x in c.get(f"/workflows/audit?workflow_id={a}").json()} == {a}
    state["tenant"] = 2
    assert c.get("/workflows/audit").json() == []


# ── per-workflow access ───────────────────────────────────────────────────

def test_access_lists_limit_edit_and_run(api):
    c, _, state = api
    wid = _new(c)
    r = c.put(f"/workflows/{wid}", json={"access": {"editors": [EDITOR], "runners": [RUNNER]}})
    assert r.status_code == 200 and r.json()["access"] == {"editors": [EDITOR], "runners": [RUNNER]}

    state["user"] = OUTSIDER
    assert c.put(f"/workflows/{wid}", json={"name": "hijack"}).status_code == 403
    assert c.post(f"/workflows/{wid}/run", json={"payload": {}}).status_code == 403
    assert c.delete(f"/workflows/{wid}").status_code == 403
    assert c.post(f"/workflows/{wid}/webhook-secret").status_code == 403
    assert c.post(f"/workflows/{wid}/versions/1/restore").status_code == 403
    assert c.put(f"/workflows/{wid}", json={"access": None}).status_code == 403   # can't grant itself access
    row = next(w for w in c.get("/workflows").json() if w["id"] == wid)
    assert (row["can_edit"], row["can_run"]) == (False, False)
    assert c.get(f"/workflows/{wid}").status_code == 200                         # viewing is still allowed

    state["user"] = RUNNER
    assert c.post(f"/workflows/{wid}/run", json={"payload": {}}).status_code == 200
    assert c.put(f"/workflows/{wid}", json={"name": "x"}).status_code == 403

    for who in (EDITOR, ADMIN, CREATOR):
        state["user"] = who
        assert c.put(f"/workflows/{wid}", json={"description": f"by {who}"}).status_code == 200


def test_run_level_actions_follow_the_workflow_access(api):
    c, Session, state = api
    wid = _new(c)
    run = c.post(f"/workflows/{wid}/run", json={"payload": {}}).json()
    c.put(f"/workflows/{wid}", json={"access": {"editors": [EDITOR]}})
    s = Session()
    s.query(WfRun).filter(WfRun.id == run["id"]).update({"status": "failed"})
    s.commit()
    s.close()
    state["user"] = OUTSIDER
    assert c.post(f"/workflows/runs/{run['id']}/resume", json={}).status_code == 403
    assert c.post(f"/workflows/runs/{run['id']}/cancel").status_code == 403


@pytest.mark.parametrize("access,code", [
    ({"editors": ["8"]}, 400), ({"editors": [True]}, 400), ({"editors": 8}, 400), ({"runners": [999]}, 400),
    ({"editors": [EDITOR, EDITOR]}, 200), ({"editors": [], "runners": []}, 200),
])
def test_access_validation(api, access, code):
    c, _, _ = api
    wid = _new(c)
    r = c.put(f"/workflows/{wid}", json={"access": access})
    assert r.status_code == code, r.text
    if code == 200:
        assert r.json()["access"]["editors"] == sorted(set(access.get("editors", [])))


# ── stats ─────────────────────────────────────────────────────────────────

def test_stats_summarise_recent_runs(api):
    c, Session, _ = api
    wid = _new(c, "Busy")
    s = Session()
    now = datetime.utcnow()
    for status, dry, age in [("completed", False, 0), ("completed", False, 1), ("failed", False, 1),
                             ("waiting", False, 0), ("completed", True, 0), ("completed", False, 60)]:
        s.add(WfRun(tenant_id=1, workflow_id=wid, trigger_type="manual", status=status, dry_run=dry, payload={}, vars={},
                    graph={}, created_at=now - timedelta(days=age), started_at=now - timedelta(days=age, seconds=30),
                    finished_at=now - timedelta(days=age) if status in ("completed", "failed") else None))
    s.add(WfRun(tenant_id=2, workflow_id=999, trigger_type="manual", status="failed", payload={}, vars={}, graph={},
                created_at=now))
    s.commit()
    s.close()
    st = c.get("/workflows/stats?days=30").json()
    assert (st["total_runs"], st["completed"], st["failed"], st["in_progress"], st["simulations"]) == (4, 2, 1, 1, 1)
    assert st["success_rate"] == 67 and st["avg_duration_seconds"] == 30
    assert len(st["per_day"]) == 30 and sum(d["completed"] + d["failed"] + d["other"] for d in st["per_day"]) == 4
    assert st["most_failing"][0]["name"] == "Busy" and st["most_failing"][0]["failed"] == 1
    assert c.get("/workflows/stats?days=99999").json()["days"] == 365


# ── export / import ───────────────────────────────────────────────────────

def _rich_graph(ref_wf):
    return _graph(extra_nodes=[
        {"id": "ap", "type": "approval", "label": "OK?", "config": {"approver_user_ids": [EDITOR, OUTSIDER], "title": "ok"},
         "position": {"x": 1, "y": 1}},
        {"id": "b", "type": "action", "label": "Bell", "config": {"action": "notify.in_app",
                                                                    "params": {"user_ids": "{{payload.owner}}", "title": "x"}}},
        {"id": "s", "type": "subflow", "label": "Child", "config": {"workflow_id": ref_wf}}])


def test_export_never_leaks_secrets_and_lists_people(api):
    c, _, _ = api
    child = _new(c, "Child")
    wid = _new(c, "Parent")
    c.put(f"/workflows/{wid}", json={"graph": _rich_graph(child), "trigger_type": "webhook", "timezone": "Asia/Karachi",
                                     "access": {"editors": [EDITOR]}})
    c.post(f"/workflows/{wid}/webhook-secret")
    doc = c.get(f"/workflows/{wid}/export").json()
    text = json.dumps(doc)
    assert doc["format"] == "caiva-workflow" and doc["workflow"]["timezone"] == "Asia/Karachi"
    assert "webhook_secret" not in text and "access" not in doc["workflow"]
    assert doc["people"] == {str(EDITOR): "u8@acme.test", str(OUTSIDER): "u9@acme.test"}


def test_import_maps_people_by_email_and_clears_what_cannot_map(api):
    c, Session, state = api
    child = _new(c, "Child")
    wid = _new(c, "Parent")
    c.put(f"/workflows/{wid}", json={"graph": _rich_graph(child)})
    doc = c.get(f"/workflows/{wid}/export").json()
    s = Session()                                  # in the target workspace u9 does not exist, u8 has another id
    s.query(GRCUser).filter(GRCUser.id == OUTSIDER).update({"email": "gone@elsewhere.test"})
    s.commit()
    s.close()
    r = c.post("/workflows/import", content=json.dumps(doc))
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["enabled"] is False and new["name"] == "Parent (imported)"
    nodes = {n["id"]: n for n in new["graph"]["nodes"]}
    assert nodes["ap"]["config"]["approver_user_ids"] == [EDITOR]
    assert nodes["b"]["config"]["params"]["user_ids"] == "{{payload.owner}}"       # templates untouched
    assert nodes["s"]["config"]["workflow_id"] is None
    assert any("u9@acme.test" in w for w in new["warnings"]) and any("Run workflow" in w for w in new["warnings"])
    assert [v["version"] for v in c.get(f"/workflows/{new['id']}/versions").json()] == [2, 1]


@pytest.mark.parametrize("payload,code", [
    (b"not json", 400), (b"[]", 400), (json.dumps({"format": "other", "workflow": {}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"graph": "x"}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"graph": {"nodes": [{"id": "a", "type": "shell"}], "edges": []}}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"graph": {"nodes": [
        {"id": "a", "type": "action", "config": {"action": "os.system"}}], "edges": []}}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"graph": {"nodes": [{"id": "x" * 65, "type": "end"}], "edges": []}}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"graph": {"nodes": [{"id": f"n{i}", "type": "end"} for i in range(201)],
                                                                   "edges": []}}}).encode(), 400),
    (json.dumps({"format": "caiva-workflow", "workflow": {"timezone": "Mars/Base", "graph": {"nodes": [
        {"id": "trigger", "type": "trigger"}], "edges": []}}}).encode(), 400),
    (b"{" + b" " * 1_000_001 + b"}", 413),
], ids=["not-json", "list", "wrong-format", "graph-not-object", "unknown-step-type", "unknown-action", "id-too-long",
        "too-many-steps", "bad-timezone", "over-1mb"])
def test_hostile_import_files_are_refused(api, payload, code):
    c, Session, _ = api
    before = Session().query(WfWorkflow).count()
    assert c.post("/workflows/import", content=payload).status_code == code
    assert Session().query(WfWorkflow).count() == before                       # nothing half-created


def test_import_trims_labels_and_ignores_unknown_fields(api):
    c, _, _ = api
    doc = {"format": "caiva-workflow", "workflow": {"name": "<script>alert(1)</script>", "enabled": True, "access": {"editors": [1]},
                                                    "webhook_secret": "steal", "graph": {"nodes": [
                                                        {"id": "trigger", "type": "trigger", "label": "L" * 500, "evil": 1}],
                                                        "edges": [{"source": "trigger", "target": "x", "label": "", "z": 1}]}}}
    r = c.post("/workflows/import", content=json.dumps(doc)).json()
    assert r["enabled"] is False and r["access"] == {"editors": [], "runners": []} and r["has_webhook_secret"] is False
    assert len(r["graph"]["nodes"][0]["label"]) == 200 and "evil" not in r["graph"]["nodes"][0]
    assert r["name"].startswith("<script>")   # stored as plain text; the UI renders text, never HTML
