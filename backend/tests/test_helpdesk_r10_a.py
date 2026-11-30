"""QA round 10 (A): a Cancelled / Rejected ticket is closed without a resolution (no resolution date or time,
"Cancelled" in reports, "Cancelled at" in the incident report), Resolve AI never echoes the description as the
resolution, a finished ticket can't be declared a major incident, and the AI form timeout has room for a cold
first call. The LLM is a fake: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r10-a")

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, HDStateTransition, HDTicket, HDTicketActivity, HDTicketStatus
from grc.modules.helpdesk_native import ai_assist, ai_relevance, cancelled_end, major_incident, sla_state, tickets
from grc.modules.helpdesk_native import ai_assist_forms as forms
from grc.modules.helpdesk_native.rca.incident_report import document

T = 1
STATUSES = [("New", "Open", "shared", 0), ("In Progress", "Open", "incident", 2),
            ("Cancelled", "Resolved", "shared", 1), ("Resolved", "Resolved", "shared", 4),
            ("Rejected", "Resolved", "shared", 7)]
MOVES = [("New", "In Progress"), ("New", "Cancelled"), ("In Progress", "Resolved"),
         ("In Progress", "Cancelled"), ("Cancelled", "In Progress")]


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
                 created_at=datetime(2026, 11, 30, 5), **kw)
    db.add(t)
    db.commit()
    return t


# ─── 1. cancelled = closed without a resolution ─────────────────────────────
def test_cancelling_stamps_when_it_ended_not_a_resolution(db):
    t = _ticket(db)
    assert tickets.set_status(db, T, str(t.id), "Cancelled", require_resolution=True)["ok"]
    db.refresh(t)
    assert sla_state.is_cancelled(t)
    assert t.cancelled_on is not None
    assert (t.resolution_date, t.resolution_time) == (None, None)
    assert tickets.ticket_detail(t, {})["cancelled_on"]

    # reopened then really resolved: the cancel stamp goes, the resolution is stamped
    assert tickets.set_status(db, T, str(t.id), "In Progress")["ok"]
    db.refresh(t)
    assert t.cancelled_on is None
    assert tickets.resolve(db, T, str(t.id), "Solved (permanently)", "Restarted the VPN concentrator.")["ok"]
    db.refresh(t)
    assert t.resolution_date is not None and t.cancelled_on is None


def test_boot_heal_moves_an_old_cancel_stamp_off_the_resolution(db):
    ended = datetime(2026, 11, 30, 5, 9)
    old = _ticket(db, "Cancelled", resolution_date=ended, resolution_time=34.0, agreement_status="Fulfilled")
    real = _ticket(db, "Resolved", resolution_date=ended, resolution_time=60.0)
    assert cancelled_end.heal(db, T) == 1
    db.refresh(old)
    db.refresh(real)
    assert (old.cancelled_on, old.resolution_date, old.resolution_time) == (ended, None, None)
    assert old.agreement_status == sla_state.NOT_APPLICABLE
    assert (real.resolution_date, real.resolution_time, real.cancelled_on) == (ended, 60.0, None)
    assert cancelled_end.heal(db, T) == 0  # idempotent


def test_report_dataset_says_cancelled_not_resolved(db):
    from grc.routers.reporting_router import SERVER_DATASETS
    category = SERVER_DATASETS["helpdesk_tickets"].computed["status_category"]
    assert category(_ticket(db, "Cancelled")) == "Cancelled"
    assert category(_ticket(db, "Rejected")) == "Cancelled"
    assert category(_ticket(db, "Resolved")) == "Resolved"
    assert category(_ticket(db, "New")) == "Open"


def _times(monkeypatch, incident: dict) -> dict:
    monkeypatch.setattr(document.house_dates, "session_tz", lambda *_: None)
    b = document._Builder(SimpleNamespace(facts={"incident": incident, "durations": {"to_resolve_s": 34}}, fields={}))
    b.fact_times()
    return dict(b.blocks[-1].rows)


def test_incident_report_shows_cancelled_at_and_no_time_to_resolve(monkeypatch):
    rows = _times(monkeypatch, {"status": "Cancelled", "opened_at": "2026-11-30T05:08:00Z",
                                "cancelled_at": "2026-11-30T05:09:00Z", "resolved_at": None})
    assert "Cancelled at" in rows and "Resolved" not in rows
    assert rows["Time to resolve"].startswith("Not applicable")
    resolved = _times(monkeypatch, {"status": "Resolved", "resolved_at": "2026-11-30T05:09:00Z"})
    assert "Resolved" in resolved and resolved["Time to resolve"] == "34 s"


def test_report_values_read_as_words():
    assert [document.human(v) for v in ("critical", "ruled_out", None)] == ["Critical", "Ruled out", None]


# ─── 3. Resolve AI: the notes come from the work, never the description ──────
DESC = ("The HP LaserJet printer on the 2nd floor shows a paper jam light and will not print. "
        "We tried opening the tray and printing again.")
THREAD = f"Subject: [final] Printer on 2nd floor not printing, paper jam light blinking\nDescription: {DESC}"
WORK = "\nAgent reply: Found a torn sheet stuck in the fuser, removed it and restarted the printer. Test page OK."


def _pick(notes: str, confidence: float = 0.9) -> dict:
    return {"code": {"field": "code", "value": "Solved (permanently)", "confidence": 0.9, "reason": "fixed"},
            "notes": {"field": "notes", "value": notes, "confidence": confidence, "reason": "from the ticket"}}


def test_resolve_notes_echoing_the_description_are_dropped():
    out = ai_relevance.resolve_consistent(_pick(DESC), {"ticket": THREAD})
    assert "notes" not in out  # an echo of the problem is never a resolution
    # owner #31: with no work recorded the code is kept, but only as a labelled draft, never as recorded work
    assert out["code"]["source"] == "ai_draft" and out["code"]["confidence"] <= ai_relevance.DRAFT_MAX


def test_with_no_work_recorded_a_likely_fix_is_offered_as_a_labelled_ai_draft():
    out = ai_relevance.resolve_consistent(_pick("Open the rear door, remove the jammed sheet from the fuser and print a test page."),
                                          {"ticket": THREAD})
    assert out["notes"]["source"] == "ai_draft" and out["notes"]["reason"].startswith("AI draft: no knowledge article matched")
    assert out["notes"]["confidence"] <= ai_relevance.DRAFT_MAX


def test_no_code_when_the_ai_says_it_is_not_fixed_even_as_a_draft():
    out = ai_relevance.resolve_consistent(_pick("The jam is not resolved yet; waiting for the vendor."), {"ticket": THREAD})
    assert "code" not in out


def test_resolve_notes_backed_by_the_work_stay_with_an_earned_confidence():
    notes = "A torn sheet was stuck in the fuser; removed it and restarted the printer."
    out = ai_relevance.resolve_consistent(_pick(notes), {"ticket": THREAD + WORK})
    assert out["notes"]["value"] == notes and "code" in out
    assert out["notes"]["confidence"] <= 0.9
    # notes that invent a fix nobody recorded
    made_up = ai_relevance.resolve_consistent(_pick("Replaced the toner cartridge and updated the driver."),
                                              {"ticket": THREAD + WORK})
    assert "notes" not in made_up


def test_resolve_code_kept_when_the_agent_typed_the_notes():
    out = ai_relevance.resolve_consistent({"code": _pick("")["code"]},
                                          {"ticket": THREAD, "notes": "Cleared the fuser jam, test page printed."})
    assert "code" in out


def test_validate_passes_the_form_text_to_the_check():
    spec = forms.FORMS["resolve"]
    notes_field = next(f for f in spec.fields if f.key == "notes")
    raw = [{"field": "notes", "value": DESC, "confidence": 0.9, "reason": "The notes describe the issue."}]
    ctx = {"values": {}, "text": THREAD, "parts": {"ticket": THREAD}}
    assert ai_assist.validate(None, T, [(notes_field, None)], raw, {}, ctx, None, spec.consistent) == []


# ─── 11. a finished ticket can't be declared a major incident ────────────────
def test_declaring_a_cancelled_ticket_major_is_refused(db):
    t = _ticket(db, "Cancelled")
    with pytest.raises(HTTPException) as e:
        major_incident.declare(db, T, str(t.id), "lead@x")
    assert e.value.status_code == 400 and "Reopen it first" in e.value.detail
    db.refresh(t)
    assert not t.is_major


# ─── 12. room for a cold first AI call ───────────────────────────────────────
def test_form_suggestions_wait_long_enough_and_retry_once(monkeypatch):
    from grc.modules.helpdesk_native.rca.ai import client as ai_client
    seen = {}
    monkeypatch.setattr(ai_client, "for_tenant", lambda tid, model, **kw: seen.update(kw))
    ai_assist._connection(T)
    assert seen == {"timeout": ai_assist.TIMEOUT_S, "max_retries": 1}
    assert ai_assist.TIMEOUT_S > 12 and ai_assist.TIMEOUT_S * 2 < 60  # the UI waits 60 s (_ai_assist.tsx)
