"""Help Desk AI form suggestions (ai_assist): the AI may only pick listed options (by number; values never leave),
text is masked both ways, a field the person filled gets no rival draft, the form's own permission gates the call,
no AI configured / switched off answers cleanly, accepted suggestions are audited, and an email ticket with no
category gets pending suggestions an agent applies. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-assist")

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDAgent, HDAgentSkill, HDAiSuggestion, HDArticle, HDArticleCategory, HDChangeCategory, HDChangeType,
    HDCIType, HDConfigurationItem, HDCustomer, HDDepartment, HDIncidentCategory, HDProblemCategory, HDRcaSettings, HDTicketTemplate,
    HDSupportGroupMap, HDTicket, HDTicketPriority, HDTicketStatus, HDTicketType, Team, Tenant, get_db,
)
from grc.modules.helpdesk_native import ai_assist, common
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client

SECRET = "AKIAIOSFODNN7EXAMPLE"
AGENT = "agent@bank.local"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, Team, HDAgent, HDAgentSkill, HDDepartment, HDSupportGroupMap,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDChangeType, HDCIType, HDConfigurationItem,
              HDCustomer, HDArticleCategory, HDArticle, HDTicketStatus, HDTicketPriority, HDTicketType, HDTicketTemplate, HDTicket, HDRcaSettings,
              HDAiSuggestion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    s.commit()
    yield s
    s.close()


class FakeClient:
    def __init__(self, suggestions):
        self.calls, self.suggestions = [], suggestions
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps({"suggestions": self.suggestions}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


def _conn(fake, masks=()):
    return ai_client.Connection(fake, "gpt-test", "tenant", masks)


@pytest.fixture
def ai(monkeypatch):
    fake = FakeClient([])
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: _conn(fake))
    return fake


def _masters(db):
    team = Team(tenant_id=1, name="Network Ops", is_active=True)
    other = Team(tenant_id=2, name="Bank B team", is_active=True)
    db.add_all([team, other, HDDepartment(tenant_id=1, name="IT Support", enabled=True),
                HDAgent(tenant_id=1, user=AGENT, agent_name="Nadia Khan", is_active=True),
                HDAgentSkill(tenant_id=1, agent_user=AGENT, skill="vpn", proficiency=3)])
    net = HDIncidentCategory(tenant_id=1, key="network", name="Network", level="category")
    db.add(net)
    db.flush()
    db.add(HDIncidentCategory(tenant_id=1, key="network/vpn", name="VPN", level="subcategory", parent_id=net.id))
    db.commit()
    return team, net


def _sent(fake) -> str:
    return json.dumps(fake.calls[-1]["messages"])


def _option(fake, label: str) -> str:
    """The number the prompt gave the option with this label."""
    for line in fake.calls[-1]["messages"][1]["content"].splitlines():
        if line.strip().endswith(f": {label}") or f": {label}," in line:
            return line.strip().split(":")[0]
    raise AssertionError(f"{label} was not offered")


# --- allowed values -------------------------------------------------------------------------------------
def test_choice_answers_map_listed_numbers_to_real_values_and_drop_anything_else(db, ai):
    team, net = _masters(db)
    ai.suggestions = []
    ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN keeps dropping for the whole branch"},
                  {"process": "incident"})
    sent = _sent(ai)
    assert AGENT not in sent and "Nadia Khan, skills: vpn (3)" in sent  # the label, never the email value
    assert "Bank B team" not in sent  # another tenant's team is never offered
    ai.suggestions = [
        {"field": "team", "value": _option(ai, "Network Ops"), "confidence": 0.8, "reason": "network issue"},
        {"field": "category", "value": _option(ai, "Network"), "confidence": 0.9, "reason": "VPN"},
        {"field": "subcategory", "value": _option(ai, "Network › VPN"), "confidence": 0.9, "reason": "VPN"},
        {"field": "assignee", "value": "99", "confidence": 0.9, "reason": "invented option"},
        {"field": "department", "value": "Marketing", "confidence": 0.9, "reason": "not a listed label"},
        {"field": "impact", "value": "1", "confidence": 0.2, "reason": "too unsure"},
        {"field": "approved_by", "value": "x", "confidence": 1, "reason": "not a field of the form"},
    ]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN keeps dropping for the whole branch"},
                        {"process": "incident"})["suggestions"]
    got = {s["field"]: s["value"] for s in out}
    assert got == {"category": str(net.id), "subcategory": str(net.id + 1), "team": "Network Ops"}


def test_a_changed_process_drops_the_fields_that_depend_on_it(db, ai):
    _masters(db)
    ai.suggestions = [{"field": "process", "value": "2", "confidence": 0.9, "reason": "a request"},
                      {"field": "category", "value": "1", "confidence": 0.9, "reason": "network"},
                      {"field": "urgency", "value": "3", "confidence": 0.9, "reason": "blocked"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "I need a new VPN token"},
                        {"process": "incident"})["suggestions"]
    assert [s["field"] for s in out] == ["process", "urgency"]  # the category comes after the process is applied


def test_a_subcategory_must_sit_under_the_category(db, ai):
    _, net = _masters(db)
    other = HDIncidentCategory(tenant_id=1, key="email", name="Email", level="category")
    db.add(other)
    db.commit()
    ai.suggestions = [{"field": "subcategory", "value": "1", "confidence": 0.9, "reason": "vpn"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN keeps dropping"},
                        {"process": "incident", "category": str(other.id)})["suggestions"]
    assert out == []


def test_numbers_and_flags_are_range_checked(db, ai):
    ai.suggestions = [{"field": "condition_value", "value": "80", "confidence": 0.9, "reason": "80%"},
                      {"field": "raise_priority", "value": "maybe", "confidence": 0.9, "reason": "?"},
                      {"field": "mark_escalated", "value": "true", "confidence": 0.9, "reason": "escalate"}]
    out = ai_assist.run(db, 1, forms.FORMS["escalation_rule"], {"name": "Warn the lead at 80% SLA used"},
                        {"condition_value": 50})["suggestions"]
    assert {s["field"]: s["value"] for s in out} == {"condition_value": 80, "mark_escalated": True}
    ai.suggestions = [{"field": "condition_value", "value": "99999", "confidence": 0.9, "reason": "too big"}]
    assert ai_assist.run(db, 1, forms.FORMS["escalation_rule"], {"name": "Warn the lead at 80% SLA used"},
                         {})["suggestions"] == []


def test_priorities_come_from_the_tenants_table(db, ai):
    db.add_all([HDTicketPriority(tenant_id=1, name="P1 - Critical", level="Urgent"),
                HDTicketPriority(tenant_id=1, name="Old", level="Low", disabled=True)])
    db.commit()
    ai_assist.run(db, 1, forms.FORMS["mail_rule"], {"name": "Outage alerts from the NOC"}, {})
    sent = _sent(ai)
    assert "P1 - Critical" in sent and "Old" not in sent


# --- masking and no-overwrite ------------------------------------------------------------------------------
def test_secrets_and_emails_are_masked_both_ways(db, monkeypatch):
    fake = FakeClient([{"field": "subject", "value": f"VPN down, key {SECRET}", "confidence": 0.9, "reason": "x"}])
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: _conn(fake, ("ip address",)))
    out = ai_assist.run(db, 1, forms.FORMS["ticket"],
                        {"description": f"VPN down at 10.1.2.3 for jo@bank.local, key {SECRET}"}, {})
    sent = _sent(fake)
    assert SECRET not in sent and "jo@bank.local" not in sent and "10.1.2.3" not in sent
    assert SECRET not in out["suggestions"][0]["value"]


def test_a_text_field_the_person_filled_gets_no_rival_draft(db, ai):
    ai.suggestions = [{"field": "subject", "value": "VPN outage", "confidence": 0.9, "reason": "summary"}]
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN down for everyone"},
                        {"subject": "My own subject"})
    assert out["suggestions"] == []
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN down for everyone"}, {"subject": ""})
    assert [s["value"] for s in out["suggestions"]] == ["VPN outage"]


def test_too_little_text_asks_nothing(db, ai):
    assert ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "vpn"}, {})["suggestions"] == []
    assert ai.calls == []


# --- not configured, switched off, local only -------------------------------------------------------------
def test_without_ai_the_answer_says_so_and_nothing_is_asked(db, monkeypatch):
    monkeypatch.setattr(ai_client, "configured", lambda tid: False)
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN keeps dropping"}, {})
    assert out["configured"] is False and out["message"] == ai_assist.OFF and out["suggestions"] == []


def test_the_tenant_switch_turns_form_suggestions_off(db, ai):
    db.add(HDRcaSettings(tenant_id=1, configuration={"ai_form_suggestions": False}))
    db.commit()
    out = ai_assist.run(db, 1, forms.FORMS["ticket"], {"description": "VPN keeps dropping"}, {})
    assert out["enabled"] is False and ai.calls == []


def test_a_contact_is_filled_from_its_email_without_any_ai(db, monkeypatch):
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: pytest.fail("no AI for contacts"))
    db.add(HDCustomer(tenant_id=1, customer_name="Acme Bank", domain="acme.com"))
    db.commit()
    out = ai_assist.run(db, 1, forms.FORMS["contact"], {"email_id": "jane.doe@acme.com"}, {"last_name": "Smith"})
    assert {s["field"]: s["value"] for s in out["suggestions"]} == {"first_name": "Jane", "company_name": "Acme Bank"}


# --- API: RBAC and audit ------------------------------------------------------------------------------------
@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(ai_assist, "tenant_id", lambda db: 1)
    allowed = {"helpdesk:tickets:edit"}

    def gate(perm):
        def check(**_):
            if perm not in allowed:
                raise HTTPException(status_code=403, detail="Permission denied")
            return True
        return check

    monkeypatch.setattr(ai_assist, "_GATES", {p: gate(p) for p in ai_assist._GATES})
    app = FastAPI()
    app.include_router(ai_assist.router)
    app.dependency_overrides[get_db] = lambda: db
    for g in (common.require_view, common.require_edit, common.require_settings_view, common.require_settings_manage):
        app.dependency_overrides[g] = lambda: True
    app.dependency_overrides[common.current_user_email] = lambda: AGENT
    return TestClient(app)


def test_each_form_needs_the_permission_of_its_own_save(db, client, ai):
    ok = client.post("/helpdesk/ai/suggest-fields", json={"form": "ticket", "text": {"description": "VPN is down"}})
    assert ok.status_code == 200, ok.text
    assert client.post("/helpdesk/ai/suggest-fields", json={"form": "contract", "text": {"title": "SmartNet 24x7"}}
                       ).status_code == 403  # settings:manage, which this caller lacks
    assert client.post("/helpdesk/ai/suggest-fields", json={"form": "nope"}).status_code == 404


def test_a_ticket_form_reads_only_a_ticket_of_its_own_tenant(db, client, ai):
    foreign = HDTicket(tenant_id=2, subject="Bank B secret outage")
    db.add(foreign)
    db.commit()
    r = client.post("/helpdesk/ai/suggest-fields", json={"form": "resolve", "ticket": str(foreign.id),
                                                         "text": {"notes": "restarted the service"}})
    assert r.status_code == 404 and ai.calls == []


def test_accepted_suggestions_are_audited_with_field_names_not_free_text(db, client):
    long_plan = "1. Drain the node\n2. Patch\n3. Reboot"
    r = client.post("/helpdesk/ai/accepted", json={"form": "ticket", "fields": [
        {"field": "team", "before": "", "after": "Network Ops"},
        {"field": "implementation_plan", "before": "", "after": long_plan},
        {"field": "not_a_field", "before": 1, "after": 2}]})
    assert r.json() == {"ok": True, "recorded": 2}
    row = db.query(AuditLog).filter(AuditLog.action == "ai_suggestion.accepted").one()
    dumped = json.dumps(row.changes)
    assert "Network Ops" in dumped and "ai_suggestion" in dumped and "Drain the node" not in dumped


# --- email tickets ------------------------------------------------------------------------------------------
def test_an_email_ticket_gets_pending_suggestions_an_agent_applies(db, client):
    team, net = _masters(db)
    db.add_all([HDTicketPriority(tenant_id=1, name="Low", level="Low"),
                HDTicketPriority(tenant_id=1, name="High", level="High")])
    db.commit()
    t = HDTicket(tenant_id=1, subject="VPN down", description="Whole branch lost VPN since 9am", process="incident")
    db.add(t)
    db.commit()
    fake = FakeClient([{"field": "category_id", "value": "1", "confidence": 0.85, "reason": "VPN outage"},
                       {"field": "priority", "value": "1", "confidence": 0.7, "reason": "whole branch"}])
    assert ai_assist.suggest_for_email_ticket(db, 1, t, connection=_conn(fake)) == 2
    listed = client.get(f"/helpdesk/tickets/{t.id}/ai-suggestions").json()["suggestions"]
    assert [(s["field"], s["label"]) for s in listed] == [("category_id", "Network"), ("priority", "High · High")]

    cat = next(s for s in listed if s["field"] == "category_id")
    assert client.post(f"/helpdesk/tickets/{t.id}/ai-suggestions/{cat['id']}/apply").json() == {"ok": True}
    db.refresh(t)
    assert t.incident_category_id == net.id
    prio = next(s for s in listed if s["field"] == "priority")
    assert client.post(f"/helpdesk/tickets/{t.id}/ai-suggestions/{prio['id']}/dismiss").json() == {"ok": True}
    assert client.get(f"/helpdesk/tickets/{t.id}/ai-suggestions").json()["suggestions"] == []
    assert client.post(f"/helpdesk/tickets/{t.id}/ai-suggestions/{prio['id']}/apply").status_code == 404
    actions = {a.action for a in db.query(AuditLog).all()}
    assert {"ai_suggestion.accepted", "ai_suggestion.dismissed"} <= actions


def test_an_email_ticket_with_a_category_or_the_switch_off_is_left_alone(db):
    fake = FakeClient([])
    t = HDTicket(tenant_id=1, subject="VPN down", description="Whole branch lost VPN", process="incident",
                 incident_category_id=5)
    db.add(t)
    db.commit()
    assert ai_assist.suggest_for_email_ticket(db, 1, t, connection=_conn(fake)) == 0 and fake.calls == []
    t.incident_category_id = None
    db.add(HDRcaSettings(tenant_id=1, configuration={"ai_email_category": False}))
    db.commit()
    assert ai_assist.suggest_for_email_ticket(db, 1, t) == 0


def test_settings_switches_default_on_and_are_audited(db, client, monkeypatch):
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    assert client.get("/helpdesk/ai/settings").json() == {"ai_form_suggestions": True, "ai_email_category": True,
                                                          "ai_configured": True}
    r = client.put("/helpdesk/ai/settings", json={"ai_email_category": False})
    assert r.json()["ai_email_category"] is False and r.json()["ai_form_suggestions"] is True
    assert db.query(AuditLog).filter(AuditLog.action == "ai_assist.settings_update").count() == 1
