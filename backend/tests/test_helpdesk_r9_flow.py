"""QA round 9 (flow): resolving goes through Resolve (code + notes) on every agent path, Cancelled /
Rejected are their own end state with no resolution SLA, a finished ticket shows its SLA verdict (never a
"Due" label), a ticket created with an assignee starts Assigned, and a saved reply must share a meaningful
word with the ticket (no "[qa] Ask Outlook version" on a printer ticket). The LLM is a fake: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r9-flow")

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDRcaSettings, HDSavedReply, HDStateTransition, HDTicket, HDTicketActivity, HDTicketStatus, Tenant,
)
from grc.modules.helpdesk_native import ai_assist, ai_relevance, resolution_gate, sla_state, status_flow, tickets
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.ai import client as ai_client

T = 1
STATUSES = [("New", "Open", "shared", 0), ("Assigned", "Open", "incident", 1), ("In Progress", "Open", "incident", 2),
            ("Cancelled", "Resolved", "shared", 1), ("Resolved", "Resolved", "shared", 4),
            ("Closed", "Resolved", "shared", 5), ("Rejected", "Resolved", "shared", 7)]
MOVES = [("New", "Assigned"), ("New", "Cancelled"), ("Assigned", "In Progress"), ("In Progress", "Resolved"),
         ("In Progress", "Cancelled"), ("Resolved", "Closed")]


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketActivity, HDStateTransition, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketStatus(tenant_id=T, label_agent=l, category=c, process=p, order=o, enabled=True)
               for l, c, p, o in STATUSES])
    s.flush()
    ids = {st.label_agent: st.id for st in s.query(HDTicketStatus)}
    s.add_all([HDStateTransition(tenant_id=T, process="incident", from_status_id=ids[a], to_status_id=ids[b])
               for a, b in MOVES])
    s.commit()
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)  # no SLA policy tables here
    for name in ("_notify", "_emit", "_event", "_emit_status", "_watchers"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    yield s
    s.close()


def _st(db, label):
    return db.query(HDTicketStatus).filter_by(label_agent=label).one()


def _ticket(db, label="In Progress", **kw):
    st = _st(db, label)
    t = HDTicket(tenant_id=T, subject="VPN down", process="incident", status_id=st.id, status_category=st.category,
                 created_at=datetime.utcnow(), **kw)
    db.add(t)
    db.commit()
    return t


# ─── 1. a real resolve needs the code + notes ───────────────────────────────
def test_agent_status_paths_refuse_a_resolve_without_code_and_notes(db):
    t = _ticket(db)
    name = str(t.id)
    for res in (tickets.set_status(db, T, name, "Resolved", require_resolution=True),
                tickets.update(db, T, name, {"status": "Resolved"}, require_resolution=True)):
        assert res["ok"] is False and res["error"] == resolution_gate.NEEDS_RESOLVE
    db.refresh(t)
    assert t.status.label_agent == "In Progress" and t.resolution_code is None

    assert tickets.resolve(db, T, name, "Solved (permanently)", "Restarted the VPN concentrator.")["ok"]
    db.refresh(t)
    assert (t.status.label_agent, t.resolution_code) == ("Resolved", "Solved (permanently)")
    # already resolved with its record: Resolved -> Closed moves freely
    assert tickets.set_status(db, T, name, "Closed", require_resolution=True)["ok"]


def test_cancelling_needs_no_resolution_code(db):
    t = _ticket(db)
    assert tickets.set_status(db, T, str(t.id), "Cancelled", require_resolution=True)["ok"]
    db.refresh(t)
    assert sla_state.is_cancelled(t)


def test_internal_callers_are_not_gated(db):
    t = _ticket(db)  # e.g. a vulnerability exception ticket closed by the vuln module
    assert tickets.set_status(db, T, str(t.id), "Resolved")["ok"]


def test_resolve_never_targets_cancelled_and_the_picker_flags_resolving_statuses(db):
    t = _ticket(db)
    assert tickets._resolved_status(db, T, "incident").label_agent == "Resolved"  # Cancelled has a lower order
    flags = {s["name"]: s["resolves"] for s in status_flow.next_statuses(db, T, t)}
    assert flags == {"In Progress": False, "Resolved": True, "Cancelled": False}
    assert [resolution_gate.resolves(_st(db, l)) for l in ("Closed", "Rejected", "New")] == [True, False, False]


# ─── 2/4. cancelled = not applicable; finished = a verdict, not a due label ──
def _sla_ticket(**kw):
    base = dict(agreement_status="First Response Due", status_category="Resolved", status=None, sla=None,
                response_by=datetime(2026, 11, 30, 10), resolution_by=datetime(2026, 12, 1, 10),
                first_responded_on=None, resolution_date=datetime(2026, 11, 30, 9), on_hold_since=None)
    return SimpleNamespace(**{**base, **kw})


def test_a_cancelled_ticket_has_no_resolution_sla(db):
    st = _st(db, "Cancelled")
    assert sla_state.live_status(_sla_ticket(status=st)) == sla_state.NOT_APPLICABLE
    assert sla_state.live_status(_sla_ticket(status=st, agreement_status="Failed")) == "Failed"  # a breach stays


def test_a_finished_ticket_shows_its_verdict_judged_when_it_finished(db):
    policy = SimpleNamespace(apply_sla_for_resolution=True)
    resolved = _sla_ticket(status=_st(db, "Resolved"), sla=policy)
    later = datetime(2026, 12, 9)  # long after both deadlines: the verdict is still the one at resolution
    assert sla_state.live_status(resolved, later) == "Fulfilled"
    late = _sla_ticket(status=_st(db, "Resolved"), sla=policy, resolution_date=datetime(2026, 12, 2))
    assert sla_state.live_status(late, later) == "Failed"
    open_ = _sla_ticket(status=_st(db, "In Progress"), status_category="Open", sla=policy, resolution_date=None)
    assert sla_state.live_status(open_, datetime(2026, 11, 30, 8)) == "First Response Due"


# ─── 5. created with an assignee = Assigned ──────────────────────────────────
def test_a_ticket_created_with_an_assignee_starts_assigned(db, monkeypatch):
    monkeypatch.setattr(tickets.locations, "validate_location", lambda *a, **k: None)
    monkeypatch.setattr(tickets.custom_fields, "clean_values", lambda *a, **k: {})
    monkeypatch.setattr(tickets, "resolve_assignee", lambda _db, tid, t, agent: setattr(t, "assigned_agent", agent))
    monkeypatch.setattr(tickets.assignment, "auto_assign", lambda *a, **k: None)
    owned = tickets.create_ticket(db, T, {"subject": "Printer", "assigned_agent": "agent@x"})
    nobody = tickets.create_ticket(db, T, {"subject": "Printer"})
    assert db.get(HDTicket, int(owned["name"])).status.label_agent == "Assigned"
    assert db.get(HDTicket, int(nobody["name"])).status.label_agent == "New"


# ─── 7. a saved reply must share a meaningful word with the ticket ───────────
class FakeClient:
    def __init__(self, suggestions):
        self.suggestions = suggestions
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        message = SimpleNamespace(content=json.dumps({"suggestions": self.suggestions}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


@pytest.fixture
def adb():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDRcaSettings, HDSavedReply, HDTicket):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a"))
    s.commit()
    yield s
    s.close()


def _pick(db, ticket_text, confidence=0.6):
    fake = FakeClient([{"field": "macro", "value": "1", "confidence": confidence,
                        "reason": "subject relates to a printer issue"}])
    return ai_assist.run(db, 1, forms.FORMS["macro_pick"], {"ticket": ticket_text}, {},
                         connection=ai_client.Connection(fake, "gpt-test", "tenant", ()))


def test_qa_ask_outlook_version_is_not_suggested_on_the_printer_ticket(adb):
    # the exact QA case (#272): only "Subject"/{{ subject }}, "version", "reporting" in common
    adb.add(HDSavedReply(tenant_id=1, title="[qa] Ask Outlook version",
                         message="<p>Hi, thanks for reporting {{ subject }}. Which Outlook version are you on?</p>"))
    adb.commit()
    out = _pick(adb, "Subject: [rfp] Printer jam on 3rd floor - auto-assign test")
    assert out["suggestions"] == [] and out["note"] == ai_assist.NO_CONFIDENT


def test_a_saved_reply_about_the_same_thing_still_comes_through(adb):
    adb.add(HDSavedReply(tenant_id=1, title="Printer jam", message="<p>Open tray 2 and clear the paper path.</p>"))
    adb.commit()
    out = _pick(adb, "Subject: [rfp] Printer jam on 3rd floor - auto-assign test")
    assert [s["label"].split(":")[0] for s in out["suggestions"]] == ["Printer jam"]


def test_meaningful_terms_drop_generic_words_and_placeholders():
    assert ai_relevance.terms("Hi, thanks for reporting {{ subject }}. Which version, user issue?") == set()
    assert ai_relevance.shares_term("Paper jam fix: clear the printer path", "Subject: printing stopped")
    assert not ai_relevance.shares_term("[qa] Ask Outlook version", "Subject: version 3 printer help")
