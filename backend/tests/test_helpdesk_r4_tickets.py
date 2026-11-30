"""Round-4 ticket fixes: the status picker offers only this process's statuses reachable now, a refused move is a
plain-words reason (and a 409 at the API, not 200 {ok:false}), the AI routes departments by the kind of work
(department descriptions + a "who fixes it" rule in the prompt, inferred confidence capped), a ticket form with
nothing to pick from says so, Resolve drafts from the masked thread, and a merge into a missing ticket explains
itself. In-memory SQLite; the LLM is a fake client (no network)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r4-tickets")

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    HDArticle,
    AuditLog, GRCUser, HDCommunication, HDDepartment, HDIncidentCategory, HDRcaSettings, HDSavedReply,
    HDStateTransition, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus, HDTicketTemplate, HDTicketType,
    Team, Tenant,
)
from grc.modules.helpdesk_native import ai_relevance
from grc.modules.helpdesk_native import ai_assist, merge, status_flow, tickets
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native import router as hd_router
from grc.modules.helpdesk_native.rca.ai import client as ai_client

T = 1
_STATUSES = [("New", "shared", "Open", 0), ("Assigned", "incident", "Open", 1), ("In Progress", "incident", "Open", 2),
             ("Resolved", "shared", "Resolved", 5), ("Closed", "shared", "Resolved", 6),
             ("Cancelled", "shared", "Resolved", 7), ("Submitted", "service_request", "Open", 0),
             ("Fulfilled", "service_request", "Resolved", 5)]
_MOVES = [("New", "Assigned"), ("New", "Cancelled"), ("Assigned", "In Progress"), ("In Progress", "Resolved"),
          ("Resolved", "In Progress"), ("Resolved", "Closed")]


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, Team, HDDepartment, HDTicketType, HDTicketTemplate, HDIncidentCategory,
              HDSavedReply, HDTicketStatus, HDStateTransition, HDTicket, HDTicketActivity, HDCommunication,
              HDTicketComment, HDRcaSettings, HDArticle):  # HDArticle: Fill with AI looks in the KB first
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    ids = {}
    for label, proc, cat, order in _STATUSES:
        st = HDTicketStatus(tenant_id=T, label_agent=label, category=cat, process=proc, order=order, enabled=True)
        s.add(st)
        s.flush()
        ids[label] = st.id
    for a, b in _MOVES:
        s.add(HDStateTransition(tenant_id=T, process="incident", from_status_id=ids[a], to_status_id=ids[b]))
    s.commit()
    s.ids = ids
    yield s
    s.close()


def _incident(db, status="New"):
    t = HDTicket(tenant_id=T, subject="Outlook crashes", description="Outlook crashes on PDF attachments",
                 process="incident", status_id=db.ids[status], status_category="Open")
    db.add(t)
    db.commit()
    return t


def _names(rows):
    return [r["name"] for r in rows]


# --- #1 status picker + refusal ------------------------------------------------------------------------------
def test_picker_offers_current_status_then_only_this_process_moves_allowed_now(db):
    t = _incident(db)
    assert _names(status_flow.next_statuses(db, T, t)) == ["New", "Cancelled"]  # r7: Assigned needs an assignee
    t.assigned_agent = "agent@x"
    rows = status_flow.next_statuses(db, T, t)
    assert _names(rows) == ["New", "Assigned", "Cancelled"] and rows[0]["current"] is True
    assert "In Progress" not in _names(rows) and "Submitted" not in _names(rows)  # skip-ahead / other process


def test_a_resolved_incident_can_reopen_or_close_and_nothing_else(db):
    t = _incident(db, "Resolved")
    assert _names(status_flow.next_statuses(db, T, t)) == ["Resolved", "In Progress", "Closed"]


def test_refused_move_says_why_in_plain_words_and_where_it_can_go(db):
    t = _incident(db)
    res = tickets.set_status(db, T, str(t.id), "In Progress")
    assert res == {"ok": False, "code": "transition",
                   "error": "An incident can't go from New to In Progress directly. "
                            "From New it can move to Assigned or Cancelled."}
    assert "illegal" not in res["error"] and "'In Progress'" not in res["error"]


def test_a_final_status_says_so(db):
    t = _incident(db, "Closed")
    msg = tickets.set_status(db, T, str(t.id), "New")["error"]
    assert msg == "An incident can't go from Closed to New directly. Closed is a final status."


def test_status_and_update_routes_turn_a_refusal_into_a_4xx(db):
    t = _incident(db)
    with pytest.raises(HTTPException) as e:
        hd_router._refused_as_http(tickets.set_status(db, T, str(t.id), "In Progress"))
    assert e.value.status_code == 409 and e.value.detail.startswith("An incident can't go from New")
    with pytest.raises(HTTPException) as e:
        hd_router._refused_as_http(tickets.update(db, T, str(t.id), {"status": "In Progress"}))
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        hd_router._refused_as_http(tickets.set_status(db, T, "999", "Assigned"))
    assert e.value.status_code == 404 and e.value.detail == "That ticket no longer exists."
    with pytest.raises(HTTPException) as e:
        hd_router._refused_as_http(tickets.update(db, T, str(t.id), {"status": "Nope"}))
    assert e.value.status_code == 400 and "doesn't exist" in e.value.detail
    assert hd_router._refused_as_http({"ok": True}) == {"ok": True}


# --- #2 AI department routing --------------------------------------------------------------------------------
class FakeClient:
    def __init__(self, suggestions):
        self.calls, self.suggestions = [], suggestions
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps({"suggestions": self.suggestions}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


@pytest.fixture
def ai(monkeypatch):
    fake = FakeClient([])
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: ai_client.Connection(fake, "gpt-test", "tenant", ()))
    return fake


def _depts(db):
    it = HDDepartment(tenant_id=T, name="Information Technology", enabled=True,
                      description="Laptops, email, Outlook and business applications")
    fin = HDDepartment(tenant_id=T, name="Finance & Accounting", enabled=True)
    db.add_all([it, fin, HDDepartment(tenant_id=2, name="Other bank IT", enabled=True,
                                      description="never shown to tenant 1")])
    db.flush()
    db.add_all([HDTicketType(tenant_id=T, name="Payment run issue", department_id=fin.id),
                HDTicketTemplate(tenant_id=T, template_name="Software install", department_id=it.id, enabled=True)])
    db.commit()
    return it, fin


WANTED = {"department", "category", "impact", "urgency"}  # the ticket form's routing fields (no CMDB/agent tables here)


def _number(fake, name):
    for line in fake.calls[-1]["messages"][1]["content"].splitlines():
        if line.strip().split(": ", 1)[-1].startswith(name):
            return line.strip().split(":")[0]
    raise AssertionError(f"{name} was not offered")


def test_department_prompt_carries_what_each_handles_and_the_who_fixes_it_rule(db, ai):
    _depts(db)
    text = {"subject": "Outlook crashes on PDF", "description": "Outlook crashes on PDF attachments, finance team"}
    ai_assist.run(db, T, forms.FORMS["ticket"], text, {"process": "incident"}, wanted=WANTED)
    system, user = (m["content"] for m in ai.calls[-1]["messages"])
    assert "KIND of work" in system and "fix or fulfil" in system and "not a finance one" in system
    assert "Information Technology (handles: Laptops, email, Outlook and business applications; Software install)" in user
    assert "Finance & Accounting (handles: Payment run issue)" in user
    assert "never the reporter's own" in user  # the department field's own hint
    assert "Other bank IT" not in user
    assert "category, impact and urgency on this first answer" in system


def test_inferred_confidence_is_capped_and_a_named_value_keeps_it(db, ai):
    _depts(db)
    text = {"description": "Outlook crashes on PDF attachments, finance team"}
    ai_assist.run(db, T, forms.FORMS["ticket"], text, {"process": "incident"}, wanted=WANTED)
    ai.suggestions = [{"field": "department", "value": _number(ai, "Information Technology"), "confidence": 1,
                       "reason": "an email client fault is IT's work"},
                      {"field": "impact", "value": "1", "confidence": 1, "reason": "one team"}]
    out = {s["field"]: s for s in ai_assist.run(db, T, forms.FORMS["ticket"], text, {"process": "incident"}, wanted=WANTED)["suggestions"]}
    assert out["department"]["label"] == "Information Technology"  # the person sees the name, not the AI's notes
    # qa7 #17: the shown confidence follows the evidence: never above the inferred cap, and a judgement call the
    # text shares no word with (impact "Low") stays below "High"
    assert out["department"]["confidence"] <= ai_assist.MAX_INFERRED
    assert out["impact"]["confidence"] == ai_relevance.JUDGED_MAX
    text = {"description": "Please route to Information Technology: Outlook crashes"}
    out = ai_assist.run(db, T, forms.FORMS["ticket"], text, {"process": "incident"}, wanted=WANTED)["suggestions"]
    assert next(s for s in out if s["field"] == "department")["confidence"] == 1.0


# --- #13 dialogs read the ticket -------------------------------------------------------------------------------
def test_macro_pick_with_no_saved_replies_says_so_instead_of_an_empty_panel(db, ai):
    t = _incident(db)
    out = ai_assist.run(db, T, forms.FORMS["macro_pick"], {"ticket": f"{t.subject}\n{t.description}"}, {},
                        wanted={"macro"})
    assert out["suggestions"] == [] and out["note"] == ai_assist.NOTHING_TO_PICK and ai.calls == []


def test_resolve_drafts_notes_and_code_from_the_masked_thread(db, ai, monkeypatch):
    monkeypatch.setattr(ai_assist, "tenant_id", lambda db: T)
    t = _incident(db)
    db.add(HDTicketComment(tenant_id=T, reference_ticket_id=t.id, content="Disabled the PDF preview add-in; fixed"))
    db.commit()
    spec = forms.FORMS["resolve"]
    assert spec.thread and {"code", "notes"} <= {f.key for f in spec.fields}
    ai.suggestions = [{"field": "notes", "value": "The PDF preview add-in crashed Outlook; disabling it fixed it.",
                       "confidence": 0.8, "reason": "from the notes"}]
    text = {"ticket": ai_assist._thread(db, T, t)}
    out = ai_assist.run(db, T, spec, text, {"code": "", "notes": ""}, wanted={"code", "notes"})["suggestions"]
    assert [s["field"] for s in out] == ["notes"]
    assert "Disabled the PDF preview add-in" in ai.calls[-1]["messages"][1]["content"]


# --- M3 merge ----------------------------------------------------------------------------------------------------
def test_merge_into_a_missing_ticket_explains_itself(db):
    t = _incident(db)
    with pytest.raises(HTTPException) as e:
        merge.merge_ticket(db, T, str(t.id), "4242", "a@x.com")
    assert e.value.status_code == 404
    assert e.value.detail == "There is no ticket #4242. Check the number and try again."
