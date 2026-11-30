"""Low-CSAT follow-up (night-a): a rating at/below the tenant threshold opens ONE linked
follow-up on the original team, assigned to its lead; good ratings, threshold 0 and
failures never open one and never lose the rating."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-csat")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, GRCUser, HDSettings, HDTicket, Team, TeamMember
from grc.modules.helpdesk_native import csat_followup, mail, settings, tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, TeamMember, HDSettings, HDTicket, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    lead, agent = GRCUser(username="lead", email="lead@x"), GRCUser(username="ann", email="ann@x")
    s.add_all([lead, agent])
    s.flush()
    net = Team(tenant_id=1, name="Network", lead_user_id=lead.id, is_active=True)
    s.add(net)
    s.flush()
    s.add(TeamMember(team_id=net.id, user_id=agent.id))
    s.add(HDTicket(id=1, tenant_id=1, subject="VPN", process="incident", agent_group_id=net.id,
                   assigned_agent="ann@x", raised_by="req@x", feedback_extra="slow"))
    s.commit()

    created = []

    def fake_create(_db, tid, payload, raised_by=None, enforce_required_fields=False):
        t = HDTicket(tenant_id=tid, subject=payload["subject"], description=payload["description"],
                     agent_group_id=payload["agent_group_id"], assigned_agent=payload["assigned_agent"],
                     contact=payload["contact"], origin_ticket_id=payload["origin_ticket_id"],
                     origin_process=payload["origin_process"], process=payload["process"])
        _db.add(t)
        _db.commit()
        created.append(payload)
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(tickets, "create_ticket", fake_create)
    s.created = created
    yield s
    s.close()


def _rate(db, rating, tid=1, ticket_id=1):
    t = db.get(HDTicket, ticket_id)
    t.feedback_rating = rating
    db.commit()
    return csat_followup.maybe_open_followup(db, tid, t)


def test_low_rating_opens_linked_followup_for_the_team_lead(db):
    name = _rate(db, 0.4)  # 2 of 5 = the default threshold
    f = db.get(HDTicket, int(name))
    assert f.subject.startswith("Low CSAT follow-up: #1 VPN")
    assert (f.origin_ticket_id, f.origin_process) == (1, "incident")
    assert (f.agent_group_id, f.assigned_agent, f.contact) == (1, "lead@x", "req@x")
    assert "2/5" in f.description and "slow" in f.description
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.csat_followup").count() == 1


def test_good_rating_and_repeat_rating_open_nothing_new(db):
    assert _rate(db, 0.6) is None
    assert _rate(db, 0.2) is not None
    assert _rate(db, 0.2) is None  # portal re-rating: still one follow-up
    assert len(db.created) == 1


def test_threshold_zero_turns_it_off_and_higher_threshold_widens_it(db):
    db.add(HDSettings(tenant_id=1, csat_followup_threshold=0))
    db.commit()
    assert _rate(db, 0.2) is None
    db.query(HDSettings).update({"csat_followup_threshold": 3})
    db.commit()
    assert _rate(db, 0.6) is not None


def test_out_of_range_rating_is_ignored(db):
    assert _rate(db, 0) is None
    assert _rate(db, -1) is None
    assert db.created == []


def test_no_ticket_team_falls_back_to_the_agents_team(db):
    db.add(HDTicket(id=5, tenant_id=1, subject="Mail", assigned_agent="ann@x"))
    db.commit()
    _rate(db, 0.2, ticket_id=5)
    assert (db.created[0]["agent_group_id"], db.created[0]["assigned_agent"]) == (1, "lead@x")


def test_team_without_lead_routes_to_the_team_unassigned(db):
    db.query(Team).update({"lead_user_id": None})
    db.commit()
    _rate(db, 0.2)
    assert (db.created[0]["agent_group_id"], db.created[0]["assigned_agent"]) == (1, None)


def test_create_failure_keeps_the_rating(db, monkeypatch):
    def boom(*a, **k):
        raise HTTPException(status_code=400, detail="no open status")
    monkeypatch.setattr(tickets, "create_ticket", boom)
    assert _rate(db, 0.2) is None
    db.expire_all()
    assert db.get(HDTicket, 1).feedback_rating == 0.2


def test_email_feedback_link_opens_the_followup(db, monkeypatch):
    db.get(HDTicket, 1).key = "k1"
    db.commit()
    monkeypatch.setattr(mail, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(tickets, "set_status", lambda *a, **k: {"ok": True})
    out = mail.submit_feedback(mail.FeedbackBody(key="k1", rating=0.2), db=db)
    assert out["ok"] is True
    assert len(db.created) == 1


@pytest.mark.parametrize("value", [-1, 5, "x"])
def test_threshold_setting_is_validated(value):
    s = HDSettings(tenant_id=1, sla_warn1_pct=75, sla_warn2_pct=90, csat_followup_threshold=value)
    with pytest.raises(HTTPException) as e:
        settings._validate(None, 1, s)
    assert e.value.status_code == 400
