"""Owner 22 Dec, "Register an AI use case" form: "Fill with AI" also answers a catalogue item's own request-form
questions (multiple choice by listed numbers, yes/no, AI tools only when the text names them, a show-if answer only
when its question shows); the person picker lists the requester and their team before anything is typed; the AI
tools found on the organization's hosts come first. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-usecase")

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import GRCUser, HDCustomField, HDRequestItem, Team, TeamMember, Tenant
from grc.modules.helpdesk_native import ai_assist, custom_fields as CF
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client

DATA = ["Public", "Internal", "Customer personal data", "Card data"]


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, TeamMember, HDRequestItem, HDCustomField):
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


def _form(db, tid=1, enabled=True):
    item = HDRequestItem(tenant_id=tid, code="REQ-AI-USECASE", name="Register an AI use case", enabled=enabled)
    db.add(item)
    db.flush()
    qs = [HDCustomField(tenant_id=tid, request_item_id=item.id, label=label, field_type=t, options=o, sort_order=i,
                        enabled=True, required=True)
          for i, (label, t, o) in enumerate([("Purpose", "textarea", None), ("Owner", "user", None),
                                             ("Data classes", "multiselect", DATA),
                                             ("Who is affected", "select", ["Staff only", "Customers"]),
                                             ("AI tools", "aitool", None), ("Known risks?", "yesno", None),
                                             ("Risk notes", "textarea", None)])]
    db.add_all(qs)
    db.flush()
    qs[6].show_if = {"field_id": qs[5].id, "equals": "Yes"}
    db.commit()
    return item, {q.label: f"q{q.id}" for q in qs}


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.setattr(CF, "ai_tools_for_form", lambda db, tid: [
        {"key": "openai-chatgpt", "name": "ChatGPT", "in_use": True},
        {"key": "anthropic-claude", "name": "Claude", "in_use": False}])


def _run(db, item, suggestions, purpose):
    fake = FakeClient(suggestions)
    spec = forms.with_request_form(db, 1, forms.FORMS["portal_request_details"], item.id)
    out = ai_assist.run(db, 1, spec, {"request": item.name, "q1": purpose}, {},
                        connection=ai_client.Connection(fake, "gpt-test", "tenant", ()))
    return fake, {s["field"]: s for s in out["suggestions"]}


def test_request_form_questions_are_offered_and_answers_kept_only_when_listed(db, tools):
    item, k = _form(db)
    spec = forms.with_request_form(db, 1, forms.FORMS["portal_request_details"], item.id)
    keys = {f.key for f in spec.fields}
    assert {k["Data classes"], k["Who is affected"], k["AI tools"], k["Known risks?"], k["Risk notes"]} <= keys
    assert k["Owner"] not in keys  # a person is the requester's pick
    assert k["Purpose"] in spec.texts
    fake, got = _run(db, item, [
        {"field": k["Data classes"], "value": "2, 3, 99", "confidence": 0.95, "reason": "customer complaints"},
        {"field": k["Who is affected"], "value": "2", "confidence": 0.8, "reason": "customers"},
        {"field": k["AI tools"], "value": "1,2", "confidence": 0.9, "reason": "named"},
        {"field": k["Known risks?"], "value": "true", "confidence": 0.8, "reason": "personal data"},
        {"field": k["Risk notes"], "value": "Personal data may leak; we mask names.", "confidence": 0.7, "reason": "x"},
    ], "We use ChatGPT to summarise customer complaints into weekly themes.")
    prompt = fake.calls[-1]["messages"][1]["content"]
    assert "multiple choice" in prompt and "ChatGPT · already in use here" in prompt
    assert got[k["Data classes"]]["value"] == "Internal\nCustomer personal data"  # 99 is not listed: dropped
    assert got[k["Data classes"]]["confidence"] <= 0.75  # judged from a purpose, never "High"
    assert got[k["Who is affected"]]["value"] == "Customers"
    assert got[k["AI tools"]]["value"] == "openai-chatgpt"  # Claude is never named: not guessed
    assert got[k["Known risks?"]]["value"] is True and k["Risk notes"] in got


def test_a_show_if_answer_is_dropped_when_its_question_would_not_show(db, tools):
    item, k = _form(db)
    _, got = _run(db, item, [
        {"field": k["Known risks?"], "value": "false", "confidence": 0.8, "reason": "public data only"},
        {"field": k["Risk notes"], "value": "None really.", "confidence": 0.7, "reason": "x"},
    ], "A chatbot that answers questions about our public branch opening hours.")
    assert got[k["Known risks?"]]["value"] is False and k["Risk notes"] not in got


def test_another_tenants_or_a_disabled_item_adds_no_questions(db, tools):
    other, _ = _form(db, tid=2)
    off, _ = _form(db, enabled=False)
    base = forms.FORMS["portal_request_details"]
    assert forms.with_request_form(db, 1, base, other.id).fields == base.fields
    assert forms.with_request_form(db, 1, base, off.id).fields == base.fields


def test_tools_in_use_come_first_marked(monkeypatch, db):
    from grc.modules.ai_inventory import catalogue
    monkeypatch.setattr(catalogue, "tool_choices", lambda: [{"key": "a", "name": "Alpha"}, {"key": "b", "name": "Beta"},
                                                            {"key": "c", "name": "Gamma"}])
    monkeypatch.setattr(CF, "ai_tools_in_use", lambda db, tid: {"c"})
    assert [(t["key"], t["in_use"]) for t in CF.ai_tools_for_form(db, 1)] == [("c", True), ("a", False), ("b", False)]


def test_empty_people_box_lists_the_requester_then_their_team_then_others(db):
    users = [GRCUser(id=i, email=f"u{i}@bank.local", display_name=name, username=f"u{i}", is_active=active,
                     password_hash="x")
             for i, name, active in [(1, "Zara Me", True), (2, "Bilal Mate", True), (3, "Ali Other", True),
                                     (4, "Asad Gone", False)]]
    db.add_all(users + [Team(id=1, tenant_id=1, name="Ops", is_active=True)])
    db.add_all([TeamMember(team_id=1, user_id=1), TeamMember(team_id=1, user_id=2)])
    db.commit()
    got = CF.search_people(db, "", users[0])
    assert [(p["name"], p["team"]) for p in got] == [("Zara Me", False), ("Bilal Mate", True), ("Ali Other", False)]
    assert CF.search_people(db, "", None) == []  # no requester: nothing to list
