"""Re-analysis (Avacom's rca/reanalysis.py) triggered by CAIVA's ticket events: newer evidence on an analysed
Problem or major incident records a re-analysis only when the tenant turned "Re-analyse automatically" on (off by
default); the Help Desk beat starts it once due, as an ``incident_changed`` run naming what changed. The RCA read
says what is newer than the analysis whatever the switch. The LLM is a fake client: no network."""
import datetime

import pytest

from test_helpdesk_rca import AGENT, _inline, _problem, _ticket, ai, client, db, tenant  # noqa: F401 — shared fixtures

from grc.models import HDRcaAnalysis, HDRcaPendingReanalysis, HDTicketComment
from grc.modules.helpdesk_native import major_incident
from grc.modules.helpdesk_native.rca import service


@pytest.fixture(autouse=True)
def _no_webhooks(monkeypatch):
    from grc.modules.itsm_integrations import dispatch
    monkeypatch.setattr(dispatch, "emit", lambda *a, **k: 0)


@pytest.fixture
def analysed(db, client, ai):
    problem = _problem(db)
    assert client.post(f"/helpdesk/tickets/{problem.id}/rca").status_code == 202
    return problem


def _due_now(db):
    db.query(HDRcaPendingReanalysis).update({"due_at": datetime.datetime.utcnow() - datetime.timedelta(seconds=1)})
    db.commit()


def test_newer_evidence_records_nothing_while_the_switch_is_off(db, client, analysed):
    assert client.get("/helpdesk/rca/settings").json()["rca_reanalyse_auto"] is False
    service.on_ticket_event(db, 1, "problem_incident_linked", analysed)
    assert db.query(HDRcaPendingReanalysis).count() == 0


def test_with_the_switch_on_newer_evidence_is_re_analysed_once_due(db, client, analysed):
    assert client.put("/helpdesk/rca/settings", json={"rca_reanalyse_auto": True}).json()["rca_reanalyse_auto"]
    service.on_ticket_event(db, 1, "problem_incident_linked", analysed)
    service.on_ticket_event(db, 1, "note_added", analysed)
    [pending] = db.query(HDRcaPendingReanalysis).all()
    assert len(pending.changes) == 2
    runs = client.get(f"/helpdesk/tickets/{analysed.id}/rca/runs").json()
    assert "linked to the problem" in runs["pending"]["reason"] and "internal note" in runs["pending"]["reason"]

    assert service.start_due_reanalyses(db) == 0  # not due yet: the wait for evidence that comes together
    _due_now(db)
    assert service.start_due_reanalyses(db) == 1
    db.expire_all()
    rerun = db.query(HDRcaAnalysis).filter(HDRcaAnalysis.trigger == "incident_changed").one()
    assert rerun.status == "done" and "linked to the problem" in rerun.reason["text"]
    assert db.query(HDRcaPendingReanalysis).count() == 0


def test_a_ticket_never_analysed_or_a_reply_on_a_major_incident_starts_nothing(db, client, ai):
    client.put("/helpdesk/rca/settings", json={"rca_reanalyse_auto": True})
    service.on_ticket_event(db, 1, "problem_incident_linked", _problem(db))
    major = _ticket(db, is_major=True)
    client.post(f"/helpdesk/tickets/{major.id}/rca")
    service.on_ticket_event(db, 1, "reply_added", major)
    assert db.query(HDRcaPendingReanalysis).count() == 0


def test_linking_a_child_to_an_analysed_major_incident_records_a_re_analysis(db, client, ai):
    client.put("/helpdesk/rca/settings", json={"rca_reanalyse_auto": True})
    major = _ticket(db, is_major=True)
    client.post(f"/helpdesk/tickets/{major.id}/rca")
    child = _ticket(db, subject="ATM withdrawals declined")
    out = major_incident.link_children(db, 1, str(major.id), [child.id], AGENT)
    assert out["linked"] == [str(child.id)]
    [pending] = db.query(HDRcaPendingReanalysis).all()
    assert pending.incident_id == major.id and "major incident" in pending.changes[0]["text"]


def test_the_rca_says_what_is_newer_than_the_analysis_whatever_the_switch(db, client, analysed):
    base = f"/helpdesk/tickets/{analysed.id}/rca"
    assert client.get(base).json()["newer_evidence"] == []
    db.add(HDTicketComment(tenant_id=1, reference_ticket_id=analysed.id, content="<p>Vendor confirmed a bug</p>",
                           commented_by=AGENT, created_at=datetime.datetime.utcnow() + datetime.timedelta(seconds=5)))
    db.commit()
    assert client.get(base).json()["newer_evidence"] == ["1 new note, reply or work log"]
    assert db.query(HDRcaPendingReanalysis).count() == 0  # shown, not started: the switch is off
