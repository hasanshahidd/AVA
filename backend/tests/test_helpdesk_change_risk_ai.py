"""AI change risk assessment: the evidence is gathered from the tenant's own data (type, plans, CIs and their
criticality / exposure, linked incidents and problems, similar past changes' reviews, freezes and clashes);
the AI picks impact and likelihood by number and the level is read from the tenant's risk matrix; factors must
cite real evidence; text is masked both ways; nothing is applied until a person presses Apply, which is audited.
The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-change-risk-ai")

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDBusinessService, HDChangeFreeze, HDChangeRiskAssessment, HDChangeRiskMatrix,
    HDChangeType, HDCIRelationship, HDCIRelationshipType, HDConfigurationItem, HDTicket, HDTicketCI,
    HDTicketPriority, HDTicketStatus, Tenant, get_db,
)
from grc.modules.helpdesk_native import change_risk_ai as R
from grc.modules.helpdesk_native import common
from grc.modules.helpdesk_native.rca.ai import client as ai_client

SECRET = "AKIAIOSFODNN7EXAMPLE"
AGENT = "cab@bank.test"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for t in (Tenant, GRCUser, AuditLog, HDTicketStatus, HDTicketPriority, HDTicket, HDTicketCI, HDConfigurationItem,
              HDCIRelationshipType, HDCIRelationship, HDBusinessService, HDChangeType, HDChangeRiskMatrix,
              HDChangeRiskAssessment, HDChangeFreeze):
        t.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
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


def _conn(fake):
    return ai_client.Connection(fake, "gpt-test", "tenant", ())


def _matrix(db, tid=1):
    for imp, like, lvl in (("low", "low", "low"), ("low", "high", "medium"), ("high", "low", "medium"),
                           ("high", "high", "high")):
        db.add(HDChangeRiskMatrix(tenant_id=tid, impact=imp, likelihood=like, risk_level=lvl))
    db.commit()


def _estate(db):
    """A normal change on a critical, internet-facing production DB with history, a freeze and a clash."""
    db.add(HDChangeType(tenant_id=1, code="normal", name="Normal", requires_cab=True, auto_approve=False))
    bs = HDBusinessService(tenant_id=1, code="BS-1", name="Core Banking")
    db.add(bs)
    db.flush()
    ci = HDConfigurationItem(tenant_id=1, code="CI-1", name="core-db-01", criticality="critical", environment="prod",
                             business_service_id=bs.id, attributes={"ava": {"network": {"internet_facing": True}}})
    other_ci = HDConfigurationItem(tenant_id=2, code="CI-9", name="bank-b-secret-host", criticality="low")
    db.add_all([ci, other_ci])
    db.flush()
    inc = HDTicket(tenant_id=1, subject="DB latency for branch users", process="incident", status_category="Open",
                   ci_id=ci.id)
    prob = HDTicket(tenant_id=1, subject="Replication lag", process="problem", status_category="Open", ci_id=ci.id,
                    known_error=True, linked_incident_ids="[1]")
    past = HDTicket(tenant_id=1, subject="Patch core DB", process="change", ci_id=ci.id, approval_state="closed",
                    pir=json.dumps({"outcome": "rolled_back", "incidents_caused": 2}))
    other_tenant = HDTicket(tenant_id=2, subject="Bank B change", process="change", ci_id=other_ci.id,
                            pir=json.dumps({"outcome": "failed"}))
    clash = HDTicket(tenant_id=1, subject="Network maintenance", process="change", ci_id=ci.id,
                     approval_state="scheduled", planned_start=datetime(2026, 12, 5, 21), planned_end=datetime(2026, 12, 5, 23))
    db.add_all([inc, prob, past, other_tenant, clash])
    db.add(HDChangeFreeze(tenant_id=1, name="Year-end freeze", start_at=datetime(2026, 12, 1), end_at=datetime(2026, 12, 31)))
    db.flush()
    change = HDTicket(tenant_id=1, subject=f"Upgrade core DB, key {SECRET}", process="change", change_type="normal",
                      change_risk="low", approval_state="draft", ci_id=ci.id, business_service_id=bs.id,
                      origin_ticket_id=inc.id, origin_process="incident",
                      planned_start=datetime(2026, 12, 5, 22), planned_end=datetime(2026, 12, 6, 2),
                      implementation_plan=f"<p>Stop app, run upgrade with password={SECRET}</p>", backout_plan="")
    db.add(change)
    db.commit()
    return change


def _ev(evidence, kind):
    return [e for e in evidence if e["kind"] == kind]


def test_evidence_comes_from_the_tenants_own_records(db):
    change = _estate(db)
    ev = R.gather(db, 1, change)
    text = " ".join(e["text"] for e in ev)
    assert [e["id"] for e in ev] == [f"E{i}" for i in range(1, len(ev) + 1)]
    assert "Normal (needs CAB approval)" in text
    assert "Backout plan: not written." in text
    assert "'core-db-01': criticality critical, environment prod, internet-facing" in text
    assert "Business service: Core Banking" in text
    assert "Raised from incident #" in text
    assert "1 open incident(s) on the same CIs" in text and "Replication lag" in text and "known error" in text
    assert "1 similar past change(s) reviewed: 1 failed or rolled back" in text and "2 incident(s) caused" in text
    assert "Year-end freeze" in text
    assert "Network maintenance" in _ev(ev, "clash")[0]["text"]
    assert "bank-b" not in text.lower() and "Bank B change" not in text  # another tenant never leaks in


def _answer(**over):
    base = {"impact": "2", "likelihood": "2", "level": "0", "confidence": 0.8,
            "summary": f"High risk: critical DB in a freeze. Key {SECRET}.",
            "factors": [{"title": "Critical internet-facing production database", "weight": "high", "evidence": ["E5"]},
                        {"title": "No backout plan", "weight": "HIGH", "evidence": ["e4", "E99"]},
                        {"title": "Invented factor", "weight": "low", "evidence": ["E99"]}],
            "mitigations": ["Write and rehearse a backout plan", f"Rotate {SECRET} after the change", ""]}
    base.update(over)
    return base


def test_the_level_is_read_from_the_tenants_matrix_and_factors_cite_real_evidence(db):
    change = _estate(db)
    _matrix(db)
    fake = FakeClient(_answer())
    out = R.assess(db, 1, change.id, AGENT, connection=_conn(fake))["assessment"]
    sent = json.dumps(fake.calls[-1]["messages"])
    assert SECRET not in sent  # masked on the way out
    prompt = fake.calls[-1]["messages"][1]["content"]
    assert "impact options:" in prompt and "  2: high" in prompt
    assert (out["impact"], out["likelihood"], out["level"]) == ("high", "high", "high")
    assert [f["title"] for f in out["factors"]] == ["Critical internet-facing production database", "No backout plan"]
    assert out["factors"][1]["weight"] == "high"
    assert [e["id"] for e in out["factors"][1]["evidence"]] == ["E4"]  # the unknown E99 is dropped
    assert "Backout plan" in out["factors"][1]["evidence"][0]["text"]  # the gathered text, not the AI's
    assert SECRET not in json.dumps(out) and len(out["mitigations"]) == 2  # masked on the way back, blanks dropped
    assert db.get(HDTicket, change.id).change_risk == "low"  # nothing applied by the AI
    audit = db.query(AuditLog).filter(AuditLog.action == "change.ai_risk_assessed").one()
    assert audit.resource_id == change.id


def test_without_a_matrix_the_level_comes_from_the_change_forms_levels(db):
    change = _estate(db)
    out = R.assess(db, 1, change.id, AGENT, connection=_conn(FakeClient(_answer(level="3"))))["assessment"]
    assert out["level"] == "high" and out["impact"] is None


@pytest.mark.parametrize("answer", [
    _answer(impact="9"),  # not a listed option
    _answer(factors=[{"title": "Made up", "weight": "high", "evidence": ["E99"]}]),  # cites nothing real
])
def test_an_answer_that_does_not_fit_is_refused_not_stored(db, answer):
    change = _estate(db)
    _matrix(db)
    with pytest.raises(HTTPException) as e:
        R.assess(db, 1, change.id, AGENT, connection=_conn(FakeClient(answer)))
    assert e.value.status_code == 502 and "Try again" in e.value.detail
    assert db.query(HDChangeRiskAssessment).count() == 0


def test_no_ai_configured_says_so_without_failing(db, monkeypatch):
    change = _estate(db)
    monkeypatch.setattr(ai_client, "configured", lambda tid: False)
    out = R.assess(db, 1, change.id, AGENT)
    assert out == {"configured": False, "message": R.OFF}


def test_a_person_applies_the_level_and_it_is_audited(db):
    change = _estate(db)
    _matrix(db)
    a = R.assess(db, 1, change.id, AGENT, connection=_conn(FakeClient(_answer())))["assessment"]
    out = R.apply(db, 1, change.id, a["id"], AGENT)
    assert out["change_risk"] == "high" and db.get(HDTicket, change.id).change_risk == "high"
    assert out["assessment"]["applied_by"] == AGENT
    row = db.query(AuditLog).filter(AuditLog.action == "change.risk_applied").one()
    assert "ai_risk_assessment" in json.dumps(row.changes)


def test_apply_refuses_a_finished_change_another_tenants_assessment_or_a_changed_matrix(db):
    change = _estate(db)
    _matrix(db)
    a = R.assess(db, 1, change.id, AGENT, connection=_conn(FakeClient(_answer())))["assessment"]
    with pytest.raises(HTTPException) as e:
        R.apply(db, 2, change.id, a["id"], AGENT)
    assert e.value.status_code == 404
    db.query(HDChangeRiskMatrix).filter(HDChangeRiskMatrix.risk_level == "high").update({"risk_level": "severe"})
    db.commit()
    with pytest.raises(HTTPException) as e:
        R.apply(db, 1, change.id, a["id"], AGENT)
    assert e.value.status_code == 409
    db.get(HDTicket, change.id).approval_state = "closed"
    db.commit()
    with pytest.raises(HTTPException) as e:
        R.apply(db, 1, change.id, a["id"], AGENT)
    assert e.value.status_code == 400 and db.get(HDTicket, change.id).change_risk == "low"


# --- API: gates -----------------------------------------------------------------------------------------------
def test_reading_needs_process_view_and_assessing_needs_process_manage(db, monkeypatch):
    change = _estate(db)
    _matrix(db)
    monkeypatch.setattr(R, "tenant_id", lambda db: 1)
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(R, "_connection", lambda tid: _conn(FakeClient(_answer())))
    allowed = {"view"}

    def deny():
        raise HTTPException(status_code=403, detail="Permission denied")

    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[common.current_user_email] = lambda: AGENT
    app.dependency_overrides[common.require_processes_view] = lambda: True if "view" in allowed else deny()
    app.dependency_overrides[common.require_processes_manage] = lambda: True if "manage" in allowed else deny()
    client = TestClient(app)
    got = client.get(f"/helpdesk/changes/{change.id}/ai-risk").json()
    assert got["configured"] is True and got["assessment"] is None and got["current_risk"] == "low"
    assert client.post(f"/helpdesk/changes/{change.id}/ai-risk").status_code == 403
    allowed.add("manage")
    made = client.post(f"/helpdesk/changes/{change.id}/ai-risk").json()["assessment"]
    assert client.get(f"/helpdesk/changes/{change.id}/ai-risk").json()["assessment"]["id"] == made["id"]
    assert client.post(f"/helpdesk/changes/{change.id}/ai-risk/{made['id']}/apply").json()["change_risk"] == "high"
    assert client.get("/helpdesk/changes/999/ai-risk").status_code == 404


def test_the_test_plan_reaches_the_prompt(db):
    """r16: Assess risk sent the implementation and backout plans to the AI but not the test plan."""
    change = _estate(db)
    change.test_plan = "<p>Run the smoke suite on branch 0042 and compare balances</p>"
    db.commit()
    ev = R.gather(db, 1, change)
    text = R.prompt(change, ev, R.scale(db, 1), SimpleNamespace(text=lambda s: s))
    assert "Test plan: Run the smoke suite on branch 0042 and compare balances" in text
    plans = text.split("</change>")[0].split("\n\n")[-1]  # the plan block after the evidence
    assert plans.index("Implementation plan:") < plans.index("Test plan:") < plans.index("Backout plan:")
