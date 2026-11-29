"""ai-rest: AI suggestions on the remaining forms (catalogue item / business service, approval chain, request
template, custom field, Escalate, major-incident update, PIR, worklog) and the CMDB "Enrich" on the tenant's
own AI connection. The AI only picks listed options, agent forms read the masked ticket thread, the form's own
permission gates the call, and a secret never leaves. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-forms-rest")

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDBusinessService, HDChangeType, HDCIAttribute, HDCIType, HDCommunication, HDContact,
    HDDepartment, HDRcaSettings, HDTicketTemplate, HDTicketType, HDRoleMap, HDServiceCategory, HDTicket, HDTicketComment, Team, Tenant, get_db,
)
from grc.modules.helpdesk_native import ai_assist, cmdb_admin, common
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client

SECRET = "AKIAIOSFODNN7EXAMPLE"
NEW_FORMS = {"catalogue_item": forms.SETTINGS, "catalogue_service": forms.SETTINGS, "approval_chain": forms.SETTINGS,
             "request_template": forms.SETTINGS, "custom_field": forms.SETTINGS, "escalate": forms.EDIT,
             "major_update": forms.PROCESSES_MANAGE, "pir": forms.PROCESSES_MANAGE, "worklog": forms.EDIT}


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, Team, HDDepartment, HDChangeType, HDServiceCategory, HDBusinessService,
              HDCIType, HDCIAttribute, HDRoleMap, HDTicket, HDCommunication, HDTicketComment, HDContact, HDRcaSettings,
              HDTicketTemplate, HDTicketType):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"),
               HDServiceCategory(id=1, tenant_id=1, code="CAT-HW", name="Hardware"),
               HDServiceCategory(id=2, tenant_id=2, code="CAT-X", name="Other tenant's category"),
               HDBusinessService(id=1, tenant_id=1, code="SVC-1", name="End-user computing"),
               HDCIType(id=1, tenant_id=1, code="CIT-LAP", name="Laptop"),
               HDRoleMap(tenant_id=1, code="ROLE-LM", name="Line manager")])
    s.commit()
    yield s
    s.close()


class FakeClient:
    def __init__(self, answer):
        self.calls, self.answer = [], answer
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps(self.answer), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


def _ai(monkeypatch, suggestions):
    fake = FakeClient({"suggestions": suggestions})
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: ai_client.Connection(fake, "gpt-test", "tenant", ()))
    return fake


def _option(fake, label):
    for line in fake.calls[-1]["messages"][1]["content"].splitlines():
        if line.strip().endswith(f": {label}"):
            return line.strip().split(":")[0]
    raise AssertionError(f"{label} was not offered")


def test_every_new_form_is_gated_by_the_permission_of_its_own_save():
    for key, perm in NEW_FORMS.items():
        assert forms.FORMS[key].perm == perm, key
        assert perm in ai_assist._GATES


def test_catalogue_item_picks_only_the_tenants_options(db, monkeypatch):
    fake = _ai(monkeypatch, [])
    ai_assist.run(db, 1, forms.FORMS["catalogue_item"], {"name": "New starter laptop"}, {})
    sent = fake.calls[-1]["messages"][1]["content"]
    assert "Hardware" in sent and "End-user computing" in sent and "ROLE-LM" in sent and "Other tenant" not in sent
    fake.answer = {"suggestions": [
        {"field": "category_id", "value": _option(fake, "Hardware"), "confidence": 0.9, "reason": "a laptop"},
        {"field": "ci_type_id", "value": "7", "confidence": 0.9, "reason": "not listed"},
        {"field": "approval_required", "value": "true", "confidence": 0.8, "reason": "costs money"},
        {"field": "sla_hours", "value": "99999", "confidence": 0.8, "reason": "out of range"}]}
    got = ai_assist.run(db, 1, forms.FORMS["catalogue_item"], {"name": "New starter laptop"}, {})["suggestions"]
    assert {s["field"]: s["value"] for s in got} == {"category_id": "1", "approval_required": True}


def test_a_template_subcategory_must_sit_under_its_category(db, monkeypatch):
    from grc.modules.helpdesk_native.itsm_seed import SERVICE_CATALOG
    cat, subs = next((k, v) for k, v in SERVICE_CATALOG.items() if v)
    other = next(s for k, v in SERVICE_CATALOG.items() if k != cat for s in v if s not in subs)
    fake = _ai(monkeypatch, [])
    ai_assist.run(db, 1, forms.FORMS["request_template"], {"template_name": "Order a thing"}, {})
    fake.answer = {"suggestions": [
        {"field": "default_category", "value": _option(fake, cat), "confidence": 0.9, "reason": "x"},
        {"field": "default_subcategory", "value": _option(fake, f"{next(k for k, v in SERVICE_CATALOG.items() if other in v)} › {other}"),
         "confidence": 0.9, "reason": "wrong branch"}]}
    got = ai_assist.run(db, 1, forms.FORMS["request_template"], {"template_name": "Order a thing"}, {})["suggestions"]
    assert [s["field"] for s in got] == ["default_category"]


def test_custom_field_options_are_only_asked_while_the_form_shows_them(db, monkeypatch):
    fake = _ai(monkeypatch, [{"field": "options", "value": "Dell\nHP", "confidence": 0.8, "reason": "models"}])
    shown = ai_assist.run(db, 1, forms.FORMS["custom_field"], {"label": "Laptop model"}, {"field_type": "select"},
                          wanted={"field_type", "process", "options"})["suggestions"]
    assert [s["field"] for s in shown] == ["options"]
    hidden = ai_assist.run(db, 1, forms.FORMS["custom_field"], {"label": "Laptop model"}, {"field_type": "text"},
                           wanted={"field_type", "process"})["suggestions"]
    assert hidden == [] and "options" not in fake.calls[-1]["messages"][1]["content"]


# --- agent forms read the masked thread ---------------------------------------------------------------------
@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(ai_assist, "tenant_id", lambda db: 1)
    allowed = {forms.EDIT}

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
    return TestClient(app)


def _ticket(db, tid=1):
    t = HDTicket(tenant_id=tid, subject="Payroll app down", description="Nobody can open payroll",
                 raised_by="jane.doe@corp.com")
    db.add(t)
    db.commit()
    db.add_all([HDTicketComment(tenant_id=tid, reference_ticket_id=t.id,
                                content=f"Restarted app pool, no luck. Key {SECRET} in config"),
                HDCommunication(tenant_id=tid, reference_ticket_id=t.id, sent_or_received="Received",
                                sender="jane.doe@corp.com", content="Still down, call me")])
    db.commit()
    return t


def test_escalate_reads_the_masked_thread_and_drafts_the_reason(db, client, monkeypatch):
    fake = _ai(monkeypatch, [{"field": "reason", "value": f"App pool restart failed; {SECRET}", "confidence": 0.8,
                              "reason": "from the notes"}])
    t = _ticket(db)
    r = client.post("/helpdesk/ai/suggest-fields", json={"form": "escalate", "ticket": str(t.id), "text": {}})
    assert r.status_code == 200, r.text
    [s] = r.json()["suggestions"]
    assert s["field"] == "reason" and SECRET not in s["value"]  # masked on the way back too
    sent = json.dumps(fake.calls[-1]["messages"])
    assert "Restarted app pool" in sent and "Still down" in sent  # the notes and replies, not just the subject
    assert SECRET not in sent and "jane.doe@corp.com" not in sent


def test_the_worklog_form_drafts_a_note_but_never_over_the_agents_own(db, client, monkeypatch):
    _ai(monkeypatch, [{"field": "note", "value": "Restarted the app pool", "confidence": 0.8, "reason": "notes"}])
    t = _ticket(db)
    body = {"form": "worklog", "ticket": str(t.id), "text": {}, "fields": ["note"]}
    assert [s["field"] for s in client.post("/helpdesk/ai/suggest-fields", json=body).json()["suggestions"]] == ["note"]
    body = {**body, "text": {"note": "my own words"}, "values": {"note": "my own words"}}
    assert client.post("/helpdesk/ai/suggest-fields", json=body).json()["suggestions"] == []


def test_pir_and_major_updates_need_the_managers_permission_and_the_tenants_ticket(db, client, monkeypatch):
    fake = _ai(monkeypatch, [])
    t = _ticket(db)
    for form in ("pir", "major_update"):
        r = client.post("/helpdesk/ai/suggest-fields", json={"form": form, "ticket": str(t.id), "text": {}})
        assert r.status_code == 403
    foreign = _ticket(db, tid=2)
    r = client.post("/helpdesk/ai/suggest-fields", json={"form": "escalate", "ticket": str(foreign.id), "text": {}})
    assert r.status_code == 404 and fake.calls == []


# --- CMDB Enrich on the tenant's connection -----------------------------------------------------------------
def test_cmdb_enrich_uses_the_tenants_ai_and_masks_both_ways(db, monkeypatch):
    fake = FakeClient({"ci_type_id": 1, "criticality": "high", "environment": "prod", "owner": "ops@corp.com",
                       "description": f"Laptop with key {SECRET}", "suggested_code": "LAP-1", "attributes": {}})
    monkeypatch.setattr(cmdb_admin, "tenant_id", lambda db: 1)
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: ai_client.Connection(fake, "gpt-test", "tenant", ()))
    out = cmdb_admin.ai_suggest_ci(cmdb_admin.CIEnrichBody(name="Jane laptop", hint=f"key {SECRET}"), db=db)
    assert out["ai_used"] is True and out["ci_type_id"] == 1 and out["criticality"] == "high"
    assert SECRET not in json.dumps(fake.calls[0]["messages"])
    assert SECRET not in out["description"] and "ops@corp.com" not in out["owner"]


def test_cmdb_enrich_without_ai_returns_the_skeleton(db, monkeypatch):
    monkeypatch.setattr(cmdb_admin, "tenant_id", lambda db: 1)
    monkeypatch.setattr(ai_client, "configured", lambda tid: False)
    out = cmdb_admin.ai_suggest_ci(cmdb_admin.CIEnrichBody(name="Web server 01"), db=db)
    assert out["ai_used"] is False and out["error"] == ai_assist.OFF and out["suggested_code"] == "WEB-SERVER-01"
