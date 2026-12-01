"""r16 same-cause linking: open incidents that share a ticket's cause (CVE / finding, CI, category, similar text),
never closed, cancelled, merged or already-linked ones; the link POST links exactly the chosen ones through the
problem's linked_incident_ids (raising the problem via convert when needed), is tenant-safe and needs edit."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-same-cause")

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDBusinessService, HDChangeCategory, HDCIRelationship, HDCommunication, HDConfigurationItem,
    HDIncidentCategory, HDPriorityMatrix, HDProblemCategory, HDRcaAnalysis, HDTicket, HDTicketActivity, HDTicketCI,
    HDTicketComment, HDTicketLinkStamp, HDTicketPriority, HDTicketStatus, HDTicketWorklog, IntegrationConnection,
    ITAsset, SyncHistory, Tenant, Vulnerability, VulnTicketLink, get_db,
)
from grc.modules.helpdesk_native import common, same_cause
from grc.modules.itsm_integrations.models import ItsmAlertLink

AGENT = "analyst@bank.local"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, HDTicketPriority, HDPriorityMatrix, HDTicketStatus, HDTicket, HDTicketActivity,
              HDTicketComment, HDCommunication, HDTicketWorklog, HDTicketCI, HDBusinessService, HDConfigurationItem,
              HDCIRelationship, ITAsset, AuditLog, IntegrationConnection, SyncHistory, ItsmAlertLink,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDRcaAnalysis, HDTicketLinkStamp,
              Vulnerability, VulnTicketLink):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    s.add_all([HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
               HDTicketStatus(id=2, tenant_id=1, label_agent="Closed", category="Resolved"),
               HDTicketStatus(id=3, tenant_id=1, label_agent="Cancelled", category="Paused"),
               HDConfigurationItem(id=5, tenant_id=1, code="CI-5", name="ubuntu-s-2vcpu"),
               HDIncidentCategory(id=9, tenant_id=1, key="network", name="Network", level="category")])
    s.commit()
    yield s
    s.close()


def _client(db, monkeypatch, edit=True):
    monkeypatch.setattr(same_cause, "tenant_id", lambda db: 1)
    app = FastAPI()
    app.include_router(same_cause.router)
    app.dependency_overrides[get_db] = lambda: db
    for gate in (common.require_view, common.require_processes_manage):
        app.dependency_overrides[gate] = lambda: True

    def no_edit():
        raise HTTPException(status_code=403, detail="Permission denied")
    app.dependency_overrides[common.require_edit] = (lambda: True) if edit else no_edit
    app.dependency_overrides[common.current_user_email] = lambda: AGENT
    return TestClient(app)


def _t(db, subject="Printer jam", tenant=1, **kw) -> HDTicket:
    t = HDTicket(tenant_id=tenant, subject=subject, status_id=kw.pop("status_id", 1),
                 process=kw.pop("process", "incident"), raised_by="teller@bank.local", **kw)
    db.add(t)
    db.commit()
    return t


def _vuln_ticket(db, ticket: HDTicket, cve: str, vid: int):
    conn = db.query(IntegrationConnection).first()
    if conn is None:
        conn = IntegrationConnection(tenant_id=1, connection_name="Help Desk", integration_type="native_helpdesk", console_url="-",
                                     category="ticketing")
        db.add(conn)
        db.flush()
    db.add(Vulnerability(id=vid, tenant_id=1, vuln_id=f"VULN-{vid}", title="SMB flaw", severity="high", cve_id=cve,
                         affected_host="win-srv-01"))
    db.add(VulnTicketLink(tenant_id=1, vulnerability_id=vid, connection_id=conn.id, external_ticket_id=str(ticket.id)))
    db.commit()


def _names(items):
    return [i["name"] for i in items]


def test_candidates_match_by_cve_ci_category_and_text(db):
    anchor = _t(db, "Payment gateway TLS handshake fails", ci_id=5, incident_category_id=9)
    _vuln_ticket(db, anchor, "CVE-2023-41768", 100)
    by_cve = _t(db, "Patch needed on host")
    _vuln_ticket(db, by_cve, "cve-2023-41768", 101)
    by_ci = _t(db, "Disk full", ci_id=5)
    by_cat = _t(db, "Wifi slow", incident_category_id=9)
    by_text = _t(db, "TLS handshake fails at the payment gateway")
    unrelated = _t(db, "Keyboard broken")
    items = same_cause.find(db, 1, anchor)
    got = {i["name"]: i for i in items}
    assert str(unrelated.id) not in got
    assert "Same CVE-2023-41768" in got[str(by_cve.id)]["reasons"]
    assert "Same asset ubuntu-s-2vcpu" in got[str(by_ci.id)]["reasons"]
    assert got[str(by_cat.id)]["reasons"] == ["Same category Network"] and not got[str(by_cat.id)]["strong"]
    assert "Similar description" in got[str(by_text.id)]["reasons"]
    assert _names(items)[0] == str(by_cve.id) and _names(items)[-1] == str(by_cat.id)  # ranked: CVE first, category last


def test_candidates_exclude_closed_cancelled_merged_linked_and_other_tenants(db):
    anchor = _t(db, "VPN drops", ci_id=5)
    closed = _t(db, "VPN drops", ci_id=5, status_id=2, status_category="Resolved")
    cancelled = _t(db, "VPN drops", ci_id=5, status_id=3)
    merged = _t(db, "VPN drops", ci_id=5, is_merged=True)
    linked = _t(db, "VPN drops", ci_id=5)
    other_tenant = _t(db, "VPN drops", tenant=2, ci_id=5)
    ok = _t(db, "VPN drops", ci_id=5)
    _t(db, "VPN problem", process="problem", linked_incident_ids=json.dumps([linked.id]))
    names = _names(same_cause.find(db, 1, anchor))
    assert names == [str(ok.id)]
    for t in (anchor, closed, cancelled, merged, linked, other_tenant):
        assert str(t.id) not in names


def test_a_problem_suggests_from_its_linked_incidents_and_never_its_own(db):
    inc = _t(db, "Core switch down", ci_id=5)
    problem = _t(db, "Switch flaps", process="problem", linked_incident_ids=json.dumps([inc.id]))
    same = _t(db, "Branch offline", ci_id=5)
    assert _names(same_cause.find(db, 1, problem)) == [str(same.id)]
    assert same_cause.target(db, 1, problem) == {"mode": "this", "problem": str(problem.id)}


def test_link_on_an_incident_raises_a_problem_and_links_exactly_the_chosen(db, monkeypatch):
    client = _client(db, monkeypatch)
    anchor = _t(db, "VPN drops", ci_id=5)
    a, b, c = (_t(db, "VPN drops", ci_id=5) for _ in range(3))
    view = client.get(f"/helpdesk/tickets/{anchor.id}/same-cause").json()
    assert set(_names(view["items"])) == {str(a.id), str(b.id), str(c.id)} and view["target"]["mode"] == "new"
    r = client.post(f"/helpdesk/tickets/{anchor.id}/same-cause/link", json={"incident_ids": [a.id, c.id]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["created"] and out["linked"] == [str(a.id), str(c.id)]
    problem = db.get(HDTicket, int(out["problem"]))
    assert problem.process == "problem" and json.loads(problem.linked_incident_ids) == [anchor.id, a.id, c.id]
    stamps = {s.related_id: s.linked_by for s in db.query(HDTicketLinkStamp).filter_by(ticket_id=problem.id)}
    assert stamps[a.id] == AGENT and stamps[c.id] == AGENT
    assert "problem.link_same_cause" in {x.action for x in db.query(AuditLog).all()}
    assert db.query(HDTicketActivity).filter_by(ticket_id=a.id).count() == 1
    # now under an open problem: the next link goes there, and the linked ones are no longer suggested
    again = client.get(f"/helpdesk/tickets/{anchor.id}/same-cause").json()
    assert _names(again["items"]) == [str(b.id)] and again["target"] == {"mode": "existing", "problem": str(problem.id)}
    r2 = client.post(f"/helpdesk/tickets/{anchor.id}/same-cause/link", json={"incident_ids": [b.id]}).json()
    assert r2["problem"] == str(problem.id) and not r2["created"]
    assert json.loads(db.get(HDTicket, problem.id).linked_incident_ids) == [anchor.id, a.id, c.id, b.id]


def test_link_refuses_other_tenant_closed_or_already_linked_ids(db, monkeypatch):
    client = _client(db, monkeypatch)
    problem = _t(db, "Switch flaps", process="problem")
    foreign = _t(db, "Switch flaps", tenant=2)
    closed = _t(db, "Switch flaps", status_id=2, status_category="Resolved")
    for bad in (foreign.id, closed.id, 99999):
        r = client.post(f"/helpdesk/tickets/{problem.id}/same-cause/link", json={"incident_ids": [bad]})
        assert r.status_code == 400
    assert db.get(HDTicket, problem.id).linked_incident_ids is None


def test_link_needs_edit_permission(db, monkeypatch):
    client = _client(db, monkeypatch, edit=False)
    problem = _t(db, "Switch flaps", process="problem")
    inc = _t(db, "Switch flaps")
    r = client.post(f"/helpdesk/tickets/{problem.id}/same-cause/link", json={"incident_ids": [inc.id]})
    assert r.status_code == 403
    assert db.get(HDTicket, problem.id).linked_incident_ids is None
