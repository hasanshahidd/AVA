"""rd-rca-kb (owner decision A): where root cause analysis lives per ITIL process. Problems and major incidents
keep their own RCA; any incident (and a failed / rolled-back change) finds its root cause through a Problem,
whose RCA covers all its linked tickets and feeds the incident report; a service request never gets one; a
closed or cancelled ticket can only view. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-root-cause")

import json
from types import SimpleNamespace

import pytest
from grc.models import HDTicketLinkStamp  # r14 G2: who-linked stamps
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDBusinessService, HDChangeCategory, HDCIRelationship, HDCommunication, HDConfigurationItem,
    HDIncidentCategory, HDPriorityMatrix, HDProblemCategory, HDRcaAnalysis, HDRcaAudit, HDRcaDelivery, HDRcaEpisode,
    HDRcaFix, HDRcaHint, HDRcaIncidentReport, HDRcaPendingReanalysis, HDRcaPlaybook, HDRcaRoute, HDRcaSettings,
    HDTicket, HDTicketActivity, HDTicketCI, HDTicketComment, HDTicketPriority, HDTicketStatus, HDTicketWorklog,
    IntegrationConnection, ITAsset, SyncHistory, Tenant, get_db,
)
from grc.modules.helpdesk_native import common, root_cause
from grc.modules.helpdesk_native.root_cause import rules
from grc.modules.itsm_integrations.models import ItsmAlertLink

from test_helpdesk_rca import FakeClient, _answer  # noqa: F401 — the RCA tests' fake LLM

AGENT = "analyst@bank.local"


# ─── the rules, per process and state ────────────────────────────────────────
def _t(process="incident", status="Open", priority=None, major=False, pir=None):
    return SimpleNamespace(process=process, status=status, priority=priority, is_major=major,
                           pir=json.dumps(pir) if pir else None)


@pytest.mark.parametrize("ticket,linked,expect", [
    (_t("problem"), False, ("own", True, False)),
    (_t(major=True), False, ("own", True, True)),
    (_t("problem", status="Closed"), False, ("own", True, False)),  # its RCA stays viewable
    (_t(), False, ("own", True, True)),                          # every incident, whatever its priority
    (_t(priority="P1 – Critical"), False, ("own", True, True)),
    (_t(priority="P5 – Planning"), False, ("own", True, True)),
    (_t(priority="P3 – Medium"), False, ("own", True, True)),
    (_t(), True, ("own", True, False)),                          # linked: the problem's RCA covers it
    (_t(status="Closed", priority="P1"), False, ("own", True, False)),
    (_t(status="Cancelled"), True, ("own", True, False)),        # view only
    (_t(status="Resolved"), False, ("own", True, True)),         # resolved may still look for the cause
    (_t(status="Closed"), False, ("own", True, False)),          # closed: the tab explains, no new find
    (_t("change", pir={"outcome": "failed"}), False, ("problem", True, True)),
    (_t("change", pir={"outcome": "rolled_back"}), False, ("problem", True, True)),
    (_t("change", pir={"outcome": "successful"}), False, ("problem", False, False)),
    (_t("change"), False, ("problem", False, False)),
    (_t("change", status="Closed", pir={"outcome": "failed"}), False, ("problem", True, False)),
    (_t("service_request"), False, ("none", False, False)),
    (_t("service_request"), True, ("none", False, False)),           # never, even when linked
])
def test_rules(ticket, linked, expect):
    r = rules(ticket, linked)
    assert (r["mode"], r["tab"], r["find"]) == expect
    assert (r["why"] is None) == (r["find"] or ticket.process == "problem")


# ─── the endpoint ────────────────────────────────────────────────────────────
@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, HDTicketPriority, HDPriorityMatrix, HDTicketStatus, HDTicket, HDTicketActivity,
              HDTicketComment, HDCommunication, HDTicketWorklog, HDTicketCI, HDBusinessService, HDConfigurationItem,
              HDCIRelationship, ITAsset, AuditLog, IntegrationConnection, SyncHistory, ItsmAlertLink,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDRcaAnalysis, HDRcaEpisode, HDRcaPlaybook,
              HDRcaFix, HDRcaIncidentReport, HDRcaHint, HDRcaPendingReanalysis, HDRcaRoute, HDRcaDelivery,
              HDRcaAudit, HDRcaSettings, HDTicketLinkStamp):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a"))
    s.add_all([HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
               HDTicketStatus(id=2, tenant_id=1, label_agent="Closed", category="Resolved"),
               HDTicketStatus(id=3, tenant_id=1, label_agent="Cancelled", category="Resolved")])
    s.commit()
    yield s
    s.close()


@pytest.fixture
def ai(monkeypatch):
    from grc.modules.helpdesk_native.rca.ai import client as ai_client
    from grc.modules.helpdesk_native.rca.rca import analysis
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-" + "x" * 24)
    monkeypatch.setenv("AVACOM_RCA_DRILLDOWN", "false")
    fake = FakeClient(_answer())
    monkeypatch.setattr(ai_client, "for_tenant",
                        lambda tenant_id, model=None, **options: ai_client.Connection(fake, "gpt-test", "server"))
    monkeypatch.setattr(analysis, "_executor", SimpleNamespace(submit=lambda fn, *args: fn(*args)))
    return fake


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(root_cause, "tenant_id", lambda db: 1)
    app = FastAPI()
    app.include_router(root_cause.router)
    app.dependency_overrides[get_db] = lambda: db
    for gate in (common.require_view, common.require_edit, common.require_processes_manage):
        app.dependency_overrides[gate] = lambda: True
    app.dependency_overrides[common.current_user_email] = lambda: AGENT
    return TestClient(app)


def _ticket(db, **fields) -> HDTicket:
    t = HDTicket(tenant_id=1, subject=fields.pop("subject", "Card payments failing"), status_id=fields.pop("status_id", 1),
                 process=fields.pop("process", "incident"), raised_by="teller@bank.local", **fields)
    db.add(t)
    db.commit()
    return t


def test_find_root_cause_raises_a_problem_links_it_and_runs_the_rca(db, client, ai):
    inc = _ticket(db, description="Gateway returns TLS errors")
    r = client.post(f"/helpdesk/tickets/{inc.id}/find-root-cause", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["created"] and out["rca_started"] and out["note"] is None
    problem = db.get(HDTicket, int(out["problem"]))
    assert problem.process == "problem" and json.loads(problem.linked_incident_ids) == [inc.id]
    assert db.query(HDRcaAnalysis).filter_by(incident_id=problem.id).count() == 1
    assert "rca.find_root_cause" in {a.action for a in db.query(AuditLog).all()}
    # the incident's RCA tab now shows the problem's RCA; a second find is refused (one problem covers it)
    view = client.get(f"/helpdesk/tickets/{inc.id}/root-cause").json()
    assert view["rules"] == {"mode": "own", "tab": True, "find": False, "why": root_cause.WHY_LINKED}
    assert view["problem"]["name"] == str(problem.id)
    assert view["problem"]["analysis"]["status"] == "done"
    assert view["problem"]["analysis"]["cause"].startswith("The rotated certificate")
    assert client.post(f"/helpdesk/tickets/{inc.id}/find-root-cause", json={}).status_code == 400


def test_every_incident_runs_its_own_rca_and_tracks_it_as_a_problem(db, client, ai):
    """owner 30 Nov: the full RCA on the incident itself; "Track as a problem" starts the problem from it."""
    from grc.modules.helpdesk_native.rca import service
    inc = _ticket(db, description="Gateway returns TLS errors")
    assert service.is_analysable(inc) and not service.is_analysable(_t("service_request"))
    assert not service.is_analysable(_t("change", pir={"outcome": "failed"})), "a failed change goes through a problem"
    db.add(HDRcaAnalysis(tenant_id=1, incident_id=inc.id, status="done", approved_by="mgr@x",
                         approved_at=datetime.datetime(2026, 11, 30, 9), approved_root_cause="Expired TLS certificate"))
    db.commit()
    out = client.post(f"/helpdesk/tickets/{inc.id}/find-root-cause", json={}).json()
    problem = db.get(HDTicket, int(out["problem"]))
    assert out["prefilled"] == ["root_cause"] and out["rca_started"] is False
    assert problem.root_cause == "Expired TLS certificate"
    assert db.query(HDRcaAnalysis).filter_by(incident_id=problem.id).count() == 0, "no second analysis"


def test_link_to_an_open_problem_the_agent_picks_and_the_suggestion(db, client, ai):
    cat = HDIncidentCategory(tenant_id=1, key="pay", name="Payments", level="category")
    db.add(cat)
    db.commit()
    first = _ticket(db, incident_category_id=cat.id, business_service_id=7)
    problem = _ticket(db, process="problem", subject="Payments keep failing", linked_incident_ids=json.dumps([first.id]))
    closed = _ticket(db, process="problem", subject="Old", status_id=2, status_category="Resolved")
    second = _ticket(db, incident_category_id=cat.id, business_service_id=7)
    picks = client.get(f"/helpdesk/tickets/{second.id}/root-cause").json()["candidates"]
    assert [c["name"] for c in picks] == [str(problem.id)] and picks[0]["suggested"]  # closed one not offered
    assert client.post(f"/helpdesk/tickets/{second.id}/find-root-cause",
                       json={"problem": str(closed.id)}).status_code == 400
    r = client.post(f"/helpdesk/tickets/{second.id}/find-root-cause", json={"problem": str(problem.id)}).json()
    assert r["created"] is False and r["problem"] == str(problem.id)
    db.refresh(problem)
    assert json.loads(problem.linked_incident_ids) == [first.id, second.id]


@pytest.mark.parametrize("fields,status", [
    ({"process": "service_request"}, 400),
    ({"status_id": 3}, 400),                                       # cancelled: view only
    ({"status_id": 2}, 400),                                       # closed
    ({"process": "problem"}, 400),                                 # a problem runs its own RCA
    ({"process": "change", "pir": json.dumps({"outcome": "successful"})}, 400),
])
def test_refused(db, client, fields, status):
    t = _ticket(db, **fields)
    r = client.post(f"/helpdesk/tickets/{t.id}/find-root-cause", json={})
    assert r.status_code == status and r.json()["detail"]
    assert db.query(HDTicket).filter(HDTicket.process == "problem", HDTicket.id != t.id).count() == 0


def test_failed_change_raises_its_problem(db, client, ai):
    change = _ticket(db, process="change", subject="Upgrade the gateway", pir=json.dumps({"outcome": "rolled_back"}))
    out = client.post(f"/helpdesk/tickets/{change.id}/find-root-cause", json={}).json()
    problem = db.get(HDTicket, int(out["problem"]))
    assert problem.subject == "Failed change: Upgrade the gateway"
    assert json.loads(problem.linked_incident_ids) == [change.id]


def test_without_ai_the_link_still_happens_and_says_why(db, client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AI_INTEGRATIONS_OPENAI_API_KEY", raising=False)
    from grc.modules.helpdesk_native.rca.rca import report
    monkeypatch.setattr(report, "ai_configured", lambda tid: False)
    inc = _ticket(db)
    out = client.post(f"/helpdesk/tickets/{inc.id}/find-root-cause", json={}).json()
    assert out["rca_started"] is False and "AI is not configured" in out["note"]


def test_incident_report_facts_use_the_linked_problems_rca(db, client, ai):
    from grc.modules.helpdesk_native.rca import service
    from grc.modules.helpdesk_native.rca.incident_report import facts
    inc = _ticket(db)
    client.post(f"/helpdesk/tickets/{inc.id}/find-root-cause", json={})
    with service.bound(db):
        got = facts.build_facts(1, inc.id)
    assert got["rca"]["title"] == "Certificate rotation broke the payment gateway"


def test_routes_are_gated():
    def deps(path, method):
        route = next(r for r in root_cause.router.routes if r.path == path and method in r.methods)
        return {d.call for d in route.dependant.dependencies}
    assert common.require_view in deps("/helpdesk/tickets/{name}/root-cause", "GET")
    find = deps("/helpdesk/tickets/{name}/find-root-cause", "POST")
    assert common.require_edit in find and common.require_processes_manage in find


# ─── Reports → Incident reports (SBP) ────────────────────────────────────────
import datetime  # noqa: E402

from grc.modules.helpdesk_native import incident_reports  # noqa: E402


def test_eligible_lists_every_incident_with_why(db, client, ai):
    p1 = HDTicketPriority(tenant_id=1, name="P1 – Critical", level="Urgent", code="P1")
    p3 = HDTicketPriority(tenant_id=1, name="P3 – Medium", level="Medium", code="P3")
    db.add_all([p1, p3])
    db.commit()
    major = _ticket(db, subject="Core banking down", is_major=True)
    urgent = _ticket(db, subject="ATM network slow", priority_id=p1.id)
    plain = _ticket(db, subject="Printer jam", priority_id=p3.id)
    linked = _ticket(db, subject="Card payments failing")
    client.post(f"/helpdesk/tickets/{linked.id}/find-root-cause", json={})  # its problem gets an RCA
    _ticket(db, process="service_request", subject="New laptop", is_major=True)
    got = {i["name"]: i["why"] for i in incident_reports.eligible(db, 1)["items"]}
    # owner 30 Nov: every incident can get a report; service requests never
    assert set(got) == {str(major.id), str(urgent.id), str(linked.id), str(plain.id)}
    assert got[str(plain.id)] == "Incident"
    assert got[str(major.id)] == "Major incident" and got[str(urgent.id)] == "P1 – Critical"
    assert got[str(linked.id)].startswith("Root cause analysis on problem #")
    assert [i["name"] for i in incident_reports.eligible(db, 1, "atm")["items"]] == [str(urgent.id)]
    assert [i["name"] for i in incident_reports.eligible(db, 1, f"#{major.id}")["items"]] == [str(major.id)]


def test_list_shows_each_tickets_latest_version(db):
    from grc.models import HDRcaIncidentReport
    a = _ticket(db, subject="Core banking down", is_major=True)
    b = _ticket(db, subject="ATM network slow")
    now = datetime.datetime.utcnow()
    db.add_all([
        HDRcaIncidentReport(tenant_id=1, incident_id=a.id, version=1, template="sbp", stage="initial",
                            status="approved", created_by="a@x", updated_at=now - datetime.timedelta(days=2)),
        HDRcaIncidentReport(tenant_id=1, incident_id=a.id, version=2, template="sbp", stage="final", status="draft",
                            created_by="b@x", updated_at=now - datetime.timedelta(days=1)),
        HDRcaIncidentReport(tenant_id=1, incident_id=b.id, version=1, template="pir", stage="initial",
                            status="draft", created_by="c@x", updated_at=now),
        HDRcaIncidentReport(tenant_id=2, incident_id=b.id, version=2, template="pir", stage="final",
                            status="draft", created_by="other@x", updated_at=now),  # another tenant's: not listed
    ])
    db.commit()
    items = incident_reports.list_reports(db, 1)["items"]
    assert [(i["ticket"]["name"], i["version"], i["versions"], i["stage"], i["author"]) for i in items] == [
        (str(b.id), 1, 1, "initial", "c@x"), (str(a.id), 2, 2, "final", "b@x")]


def test_incident_report_routes_need_reports_and_ticket_view():
    for path in ("/helpdesk/incident-reports", "/helpdesk/incident-reports/eligible"):
        route = next(r for r in incident_reports.router.routes if r.path == path)
        calls = {d.call for d in route.dependant.dependencies}
        assert incident_reports.require_reports in calls and common.require_view in calls
