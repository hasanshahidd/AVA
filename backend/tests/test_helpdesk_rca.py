"""Help Desk AI root cause analysis (ported from Avacom), wired into CAIVA: a run on a Problem with linked
incidents stores an RCA drafted from their notes and timeline; a secret never reaches the AI; no AI key gives a
clean error; approving writes the Problem's root cause (audited); the memory recalls a similar resolved ticket;
fixes need approval and are refused while the tenant switch is off; the incident report renders with the actions
taken. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")

import datetime
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDBusinessService, HDCIRelationship, HDCommunication, HDConfigurationItem, HDRcaAnalysis, HDRcaAudit,
    HDRcaDelivery, HDRcaEpisode, HDRcaFix, HDRcaHint, HDRcaIncidentReport, HDRcaPendingReanalysis, HDRcaPlaybook,
    HDRcaRoute, HDRcaSettings, HDTicket, HDTicketActivity, HDTicketCI, HDTicketComment, HDTicketPriority,
    HDTicketStatus, HDTicketWorklog, IntegrationConnection, ITAsset, SyncHistory, Tenant, get_db,
)
from grc.modules.helpdesk_native import common
from grc.modules.helpdesk_native.rca import router as rca_router
from grc.modules.helpdesk_native.rca.ai import client as ai_client
from grc.modules.helpdesk_native.rca.rca import analysis
from grc.modules.itsm_integrations.models import ItsmAlertLink

SECRET = "AKIAIOSFODNN7EXAMPLE"  # an AWS access key id: redaction masks it
NOW = datetime.datetime.utcnow().replace(microsecond=0)
AGENT = "analyst@bank.local"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicketPriority, HDTicket, HDTicketActivity, HDTicketComment, HDCommunication, HDTicketWorklog,
              HDTicketCI, HDBusinessService, HDConfigurationItem, HDCIRelationship, ITAsset, AuditLog,
              IntegrationConnection, SyncHistory, ItsmAlertLink, HDRcaAnalysis, HDRcaEpisode, HDRcaPlaybook, HDRcaFix,
              HDRcaIncidentReport, HDRcaHint, HDRcaPendingReanalysis, HDRcaRoute, HDRcaDelivery, HDRcaAudit,
              HDRcaSettings, HDTicketStatus):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    s.commit()
    yield s
    s.close()


class FakeClient:
    """An OpenAI client that answers one RCA, and keeps what it was sent."""

    def __init__(self, answer: dict):
        self.calls, self.answer = [], answer
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps(self.answer), refusal=None, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], model="gpt-test",
                               usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))


def _answer() -> dict:
    return {"title": "Certificate rotation broke the payment gateway", "category": "configuration",
            "component": "pay-gw-01",
            "summary": "A certificate change on pay-gw-01 failed TLS handshakes for card payments.",
            "probable_cause": {"statement": "The rotated certificate on pay-gw-01 lacks the intermediate chain.",
                               "confidence": "high", "confidence_reason": "the notes and timeline agree",
                               "citations": ["A1"]},
            "timeline": [], "findings": [{"claim": "card payments fail", "citations": ["A2"]}],
            "impact": "Card payments failed.",
            "fix_steps": [{"action": "Restart the gateway service", "kind": "command",
                           "command": "systemctl restart pay-gw", "host": "pay-gw-01", "risk": "low",
                           "citations": ["A1"]}],
            "owner": {"team": "Payments", "reason": "gateway"}, "related_incidents": [], "gaps": []}


@pytest.fixture
def ai(monkeypatch):
    """The platform AI is configured; every request goes to a fake client."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-" + "x" * 24)
    monkeypatch.setenv("AVACOM_RCA_DRILLDOWN", "false")
    fake = FakeClient(_answer())
    monkeypatch.setattr(ai_client, "for_tenant",
                        lambda tenant_id, model=None, **options: ai_client.Connection(fake, "gpt-test", "server"))
    return fake


@pytest.fixture(autouse=True)
def _inline(monkeypatch):
    """Background work runs at once, in the request (no threads to wait for)."""
    run_now = SimpleNamespace(submit=lambda fn, *args: fn(*args))
    monkeypatch.setattr(analysis, "_executor", run_now)
    from grc.modules.helpdesk_native.rca.memory import episodes
    from grc.modules.helpdesk_native.rca.rca import fix
    monkeypatch.setattr(episodes, "_executor", run_now)
    monkeypatch.setattr(fix, "_executor", run_now)


@pytest.fixture
def tenant(monkeypatch):
    cur = {"tid": 1}
    monkeypatch.setattr(rca_router, "tenant_id", lambda db: cur["tid"])
    return cur


@pytest.fixture
def client(db, tenant):
    app = FastAPI()
    app.include_router(rca_router.router)
    app.dependency_overrides[get_db] = lambda: db
    for gate in (common.require_view, common.require_edit, common.require_processes_manage,
                 common.require_settings_view, common.require_settings_manage, common.require_view_or_admin):
        app.dependency_overrides[gate] = lambda: True
    app.dependency_overrides[common.current_user_email] = lambda: AGENT
    return TestClient(app)


def _ticket(db, tid=1, **fields) -> HDTicket:
    t = HDTicket(tenant_id=tid, subject=fields.pop("subject", "Card payments failing"),
                 process=fields.pop("process", "incident"),
                 raised_by="teller@bank.local", created_at=NOW - datetime.timedelta(hours=2),
                 updated_at=NOW - datetime.timedelta(minutes=30), **fields)
    db.add(t)
    db.commit()
    return t


def _problem(db) -> HDTicket:
    ci = HDConfigurationItem(tenant_id=1, code="CI-1", name="pay-gw-01", environment="prod")
    db.add(ci)
    db.commit()
    first = _ticket(db, ci_id=ci.id, description=f"Gateway returns TLS errors; key {SECRET} in the log")
    second = _ticket(db, subject="POS terminals declined", ci_id=ci.id)
    db.add_all([HDTicketActivity(tenant_id=1, ticket_id=first.id, action="status changed to In Progress",
                                 created_at=NOW - datetime.timedelta(hours=1)),
                HDTicketWorklog(tenant_id=1, ticket_id=first.id, agent=AGENT, minutes=30, note="rolled back cert",
                                work_date=NOW.date(), created_at=NOW - datetime.timedelta(minutes=50))])
    problem = _ticket(db, subject="Recurring card payment failures", process="problem", ci_id=ci.id,
                      symptom="Card payments fail with TLS handshake errors", workaround="Route to the backup gateway",
                      linked_incident_ids=json.dumps([first.id, second.id]))
    return problem


def test_rca_on_a_problem_with_linked_incidents_is_stored_as_a_draft_from_their_record(db, client, ai):
    problem = _problem(db)

    started = client.post(f"/helpdesk/tickets/{problem.id}/rca")
    assert started.status_code == 202, started.text

    got = client.get(f"/helpdesk/tickets/{problem.id}/rca").json()
    run = got["analysis"]
    assert run["status"] == "done" and run["report"]["probable_cause"]["statement"].startswith("The rotated")
    assert run["approved_at"] is None  # a draft until an analyst approves it
    alerts = run["evidence"]["alerts"]
    assert len(alerts) == 3 and any("TLS handshake" in a["description"] for a in alerts)  # the symptom is in
    sources = {s["provider_id"]: s for s in run["evidence"]["sources"]}
    assert sources["helpdesk"]["status"] == "ok" and sources["helpdesk"]["records"] >= 3  # notes, activity, worklog
    audits = db.query(AuditLog).filter(AuditLog.action == "rca.analysis_start").all()
    assert [a.resource_id for a in audits] == [problem.id]


def test_a_secret_in_a_linked_incident_never_reaches_the_ai(db, client, ai):
    problem = _problem(db)
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    [call] = ai.calls
    sent = json.dumps(call["messages"])
    assert SECRET not in sent and "TLS errors" in sent


def test_without_an_ai_key_the_run_is_refused_cleanly(db, client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AI_INTEGRATIONS_OPENAI_API_KEY", raising=False)
    problem = _problem(db)
    r = client.post(f"/helpdesk/tickets/{problem.id}/rca")
    assert r.status_code == 503 and "AI is not configured" in r.json()["detail"]
    assert db.query(HDRcaAnalysis).count() == 0


def test_rca_runs_on_problems_and_incidents_of_the_tenant(db, client, ai, tenant):
    # owner 30 Nov: every incident runs the full RCA itself; a service request never does
    request = _ticket(db, process="service_request")
    assert client.post(f"/helpdesk/tickets/{request.id}/rca").status_code == 400
    assert client.post(f"/helpdesk/tickets/{_ticket(db).id}/rca").status_code < 300, "a plain incident runs it"
    problem = _problem(db)
    tenant["tid"] = 2
    assert client.get(f"/helpdesk/tickets/{problem.id}/rca").status_code == 404


def test_approving_the_rca_writes_the_problems_root_cause_and_audits_it(db, client, ai):
    problem = _problem(db)
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    run = client.get(f"/helpdesk/tickets/{problem.id}/rca").json()["analysis"]

    r = client.post(f"/helpdesk/tickets/{problem.id}/rca/{run['id']}/approve",
                    json={"root_cause": "Missing intermediate certificate on pay-gw-01"})
    assert r.status_code == 200, r.text
    assert r.json()["approved_by"] == AGENT
    db.expire_all()
    assert db.get(HDTicket, problem.id).root_cause == "Missing intermediate certificate on pay-gw-01"
    assert db.query(AuditLog).filter(AuditLog.action == "rca.approve").count() == 1
    again = client.post(f"/helpdesk/tickets/{problem.id}/rca/{run['id']}/approve", json={"root_cause": "x"})
    assert again.status_code == 409


def test_the_memory_recalls_a_similar_resolved_ticket(db, client, ai):
    past = _ticket(db, subject="Card payments failing after certificate rotation on the gateway",
                   description="TLS handshake errors on the payment gateway", status_category="Resolved",
                   resolution_date=NOW - datetime.timedelta(days=3))
    _ticket(db, subject="Printer jammed on floor 3", status_category="Resolved")
    problem = _problem(db)
    items = client.get(f"/helpdesk/tickets/{problem.id}/rca/similar").json()["items"]
    assert items and items[0]["incident_id"] == str(past.id)


def test_a_fix_is_refused_while_the_tenant_switch_is_off_and_runs_only_after_approval(db, client, ai):
    problem = _problem(db)
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    r = client.post(f"/helpdesk/tickets/{problem.id}/rca/fix")
    assert r.status_code == 403 and "turned off" in r.json()["detail"]

    assert client.put("/helpdesk/rca/settings", json={"rca_fixes": True}).json()["rca_fixes"] is True
    fix = client.post(f"/helpdesk/tickets/{problem.id}/rca/fix").json()
    assert fix["status"] == "proposed"
    [step] = fix["steps"]
    assert step["status"] == "pending" and step["runner"] is None  # no runner: nothing is executed on a host

    approved = client.post(f"/helpdesk/tickets/{problem.id}/rca/fix/{fix['id']}/approve",
                           json={"revision": fix["revision"]})
    assert approved.status_code == 409  # four eyes: who prepared it may not approve it
    assert db.query(HDRcaAudit).filter(HDRcaAudit.action == "Incident fix").count() >= 1


def test_the_incident_report_renders_with_the_actions_taken(db, client, ai):
    problem = _problem(db)
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    started = client.post(f"/helpdesk/tickets/{problem.id}/rca/report", json={"template": "pir"})
    assert started.status_code == 201, started.text
    events = [e["event"] for e in started.json()["facts"]["timeline"]]
    assert any("Work logged" in e for e in events) and any("In Progress" in e for e in events)

    html = client.get(f"/helpdesk/tickets/{problem.id}/rca/report/1/export?format=html")
    assert html.status_code == 200 and "Recurring card payment failures" in html.text
    assert "prepared with CAIVA" in html.text and "AVACOM" not in html.text.upper()  # RFP row 48
    docx = client.get(f"/helpdesk/tickets/{problem.id}/rca/report/1/export?format=docx")
    assert docx.status_code == 200 and docx.content[:2] == b"PK"


def test_the_report_says_the_tickets_real_status_not_resolved(db, client, ai):
    st = HDTicketStatus(tenant_id=1, label_agent="Cancelled", category="Resolved", process="shared", enabled=True)
    db.add(st)
    db.commit()
    problem = _problem(db)
    problem.status_id, problem.status_category = st.id, "Resolved"
    db.commit()
    started = client.post(f"/helpdesk/tickets/{problem.id}/rca/report", json={"template": "pir"})
    assert started.status_code == 201, started.text
    assert started.json()["facts"]["incident"]["status"] == "Cancelled"  # r9: was "resolved"


def test_the_panels_other_reads_answer_after_a_run(db, client, ai):
    problem = _problem(db)
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    base = f"/helpdesk/tickets/{problem.id}/rca"
    assert len(client.get(f"{base}/runs").json()["runs"]) == 1
    hint = client.post(f"{base}/hints", json={"text": "We rotated the gateway certificate on Monday"})
    assert hint.status_code == 201 and client.get(f"{base}/hints").json()[0]["text"].startswith("We rotated")
    assert client.get(f"{base}/resolution").json()["options"]["verdicts"]
    fault_map = client.get(f"{base}/fault-map")
    assert fault_map.status_code == 200, fault_map.text
    assert client.get("/helpdesk/rca/settings").json()["rca_fixes"] is False  # off by default


def test_a_declared_major_incident_is_analysed_only_when_the_tenant_turned_auto_rca_on(db, client, ai):
    from grc.modules.helpdesk_native.rca import service
    major = _ticket(db, is_major=True)
    service.on_ticket_event(db, 1, "major_incident_declared", major)
    assert db.query(HDRcaAnalysis).count() == 0  # off by default
    client.put("/helpdesk/rca/settings", json={"rca_auto_major": True})
    service.on_ticket_event(db, 1, "major_incident_declared", major)
    [run] = db.query(HDRcaAnalysis).all()
    assert run.incident_id == major.id and run.trigger == "incident_created" and run.status == "done"


def test_every_incident_gets_the_incident_report_drafted_by_ai_and_masked(db, client, ai):
    """round 3: an ordinary incident (no Problem, not major) writes the same report; its RCA stays refused."""
    from grc.modules.helpdesk_native.rca.incident_report import templates
    plain = _ticket(db, description=f"VPN drops every hour; key {SECRET} pasted by the user")
    base = f"/helpdesk/tickets/{plain.id}/rca"
    got = client.get(f"{base}/report")
    assert got.status_code == 200 and got.json()["latest"] is None and got.json()["templates"]

    started = client.post(f"{base}/report", json={"template": "pir"})
    assert started.status_code == 201, started.text
    keys = templates.ai_fields(templates.get("pir"))
    ai.answer = {k: f"Drafted {k} for the VPN outage." for k in keys}
    drafted = client.post(f"{base}/report/1/draft", json={"revision": started.json()["revision"]})
    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["fields"][keys[0]]["origin"] == "ai"
    sent = json.dumps(ai.calls[-1]["messages"])
    assert SECRET not in sent and "VPN drops" in sent

    assert client.get(f"{base}/report/1/export?format=docx").content[:2] == b"PK"
    assert client.get(f"{base}/report/1/export?format=html").status_code == 200


def test_the_incident_report_is_refused_on_a_service_request_and_another_tenants_incident(db, client, tenant):
    request = _ticket(db, process="service_request")
    assert client.get(f"/helpdesk/tickets/{request.id}/rca/report").status_code == 400
    incident = _ticket(db)
    tenant["tid"] = 2
    assert client.get(f"/helpdesk/tickets/{incident.id}/rca/report").status_code == 404


# ─── rd-rca-kb D4: approving fills the Problem record, never overwriting unasked ─────────────────────
from grc.modules.helpdesk_native.rca_fill import fill_plan  # noqa: E402


def test_fill_plan_rules():
    cur = {"root_cause": "<p>Known cause</p>", "workaround": "<p></p>", "problem_resolution": None}
    new = {"root_cause": "<p>AI cause</p>", "workaround": "<p>Restart</p>", "problem_resolution": "<p>Patch</p>"}
    assert fill_plan(cur, new, set()) == ({"workaround": "<p>Restart</p>", "problem_resolution": "<p>Patch</p>"},
                                          ["root_cause"])  # an empty editor value counts as empty
    assert fill_plan(cur, new, {"root_cause"})[0]["root_cause"] == "<p>AI cause</p>"
    assert fill_plan({"root_cause": "<p>Same</p>"}, {"root_cause": "<p>Same</p>"}, set()) == ({}, [])
    assert fill_plan({}, {"workaround": "  "}, set()) == ({}, [])


def _approve(client, db, problem, **body):
    client.post(f"/helpdesk/tickets/{problem.id}/rca")
    run = client.get(f"/helpdesk/tickets/{problem.id}/rca").json()["analysis"]
    return client.post(f"/helpdesk/tickets/{problem.id}/rca/{run['id']}/approve", json=body)


def test_approving_fills_an_empty_problem_record(db, client, ai):
    problem = _problem(db)
    problem.workaround = None  # the fixture's problem has one
    db.commit()
    r = _approve(client, db, problem, root_cause="<p>Missing intermediate certificate</p>",
                 workaround="<p>Route payments to pay-gw-02</p>", problem_resolution="<p>Install the chain</p>")
    assert r.status_code == 200, r.text
    assert (r.json()["filled"], r.json()["kept"]) == (["problem_resolution", "root_cause", "workaround"], [])
    db.expire_all()
    t = db.get(HDTicket, problem.id)
    assert (t.root_cause, t.workaround, t.problem_resolution) == (
        "<p>Missing intermediate certificate</p>", "<p>Route payments to pay-gw-02</p>", "<p>Install the chain</p>")
    meta = client.get(f"/helpdesk/tickets/{problem.id}/rca").json()["analysis"]["report_meta"]
    assert meta["record_filled"]["workaround"] == "<p>Route payments to pay-gw-02</p>"  # "Filled from approved RCA"


def test_approving_keeps_recorded_text_unless_told_to_replace(db, client, ai):
    problem = _problem(db)
    problem.root_cause, problem.workaround = "<p>Written by the team</p>", "<p>Old workaround</p>"
    db.commit()
    r = _approve(client, db, problem, root_cause="<p>AI cause</p>", workaround="<p>New workaround</p>",
                 replace=["workaround"])
    assert r.status_code == 200, r.text
    assert r.json()["kept"] == ["root_cause"]
    db.expire_all()
    t = db.get(HDTicket, problem.id)
    assert (t.root_cause, t.workaround) == ("<p>Written by the team</p>", "<p>New workaround</p>")
    log = db.query(AuditLog).filter(AuditLog.action == "rca.approve").one()
    assert "record_kept" in str(log.changes)


def test_approving_a_major_incidents_rca_writes_no_record(db, client, ai):
    major = _ticket(db, is_major=True, root_cause=None)
    r = _approve(client, db, major, root_cause="<p>Cause</p>", workaround="<p>W</p>")
    assert r.status_code == 200 and r.json()["filled"] == []
    db.expire_all()
    assert db.get(HDTicket, major.id).workaround is None
