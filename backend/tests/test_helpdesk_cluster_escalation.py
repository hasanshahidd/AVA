"""Help Desk night-e: cluster escalation — "N or more similar incidents within M
minutes" (same category + same CI / service / location) suggests a major incident
(banner + team-lead bell) or declares one and links the rest. Once per batch,
validated, audited, tenant-scoped."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-cluster")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDClusterSuggestion, HDCommunication, HDEmailAccount, HDEscalationFiring,
    HDEscalationRule, HDRoleMap, HDSettings, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus,
    Role, Team, Tenant, UserRole, WorkflowNotification,
)
from grc.modules.helpdesk_native import escalation_cluster as ec
from grc.modules.helpdesk_native import escalation_rules as er
from grc.modules.helpdesk_native import tickets

NOW = datetime(2026, 11, 28, 9, 0)
MIN = timedelta(minutes=1)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, HDTicketStatus, HDTicket, HDTicketActivity, HDTicketComment, HDCommunication,
              HDSettings, HDEmailAccount, HDRoleMap, Role, UserRole, WorkflowNotification, AuditLog,
              HDEscalationRule, HDEscalationFiring, HDClusterSuggestion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    lead = GRCUser(username="lead", email="lead@x")
    s.add_all([Tenant(id=1, name="Acme", slug="acme"), lead])
    s.flush()
    s.add(Team(id=7, tenant_id=1, name="Network", lead_user_id=lead.id))
    s.commit()
    s.emitted = []
    monkeypatch.setattr(tickets, "_emit", lambda ev, _db, _tid, t: s.emitted.append((ev, t.id)))
    yield s
    s.close()


def _inc(db, ago=5, **kw):
    base = dict(tenant_id=1, subject="Branch link down", process="incident", status_category="Open",
                incident_category_id=3, agent_group_id=7, created_at=NOW - ago * MIN)
    base.update(kw)
    t = HDTicket(**base)
    db.add(t)
    db.commit()
    return t


def _rule(db, action="suggest", n=3, window=30, **kw):
    r = HDEscalationRule(tenant_id=1, name="Outage cluster", enabled=True, sort_order=0,
                         condition_type="similar_incidents", condition_value=n,
                         cluster_window_minutes=window, cluster_action=action, **kw)
    db.add(r)
    db.commit()
    return r


def test_find_clusters_groups_by_category_and_one_anchor():
    T = lambda i, **kw: SimpleNamespace(id=i, **{"incident_category_id": 1, "ci_id": None,  # noqa: E731
                                                 "business_service_id": None, "location_id": None, **kw})
    rows = [T(4, ci_id=9), T(1, ci_id=9), T(2, location_id=5), T(3, location_id=5, ci_id=9),
            T(5, ci_id=9, incident_category_id=2), T(6, ci_id=None), T(7, ci_id=9, incident_category_id=None)]
    out = ec.find_clusters(rows, 3)
    assert [[t.id for t in g] for g in out] == [[1, 3, 4]]  # ci 9 + category 1; #5 other category, #7 none
    assert [[t.id for t in g] for g in ec.find_clusters(rows, 2)] == [[1, 3, 4]]  # #2 left alone after #3 joins ci 9


def test_suggest_banner_bell_once_per_batch(db):
    rule = _rule(db)
    a, b = _inc(db, ci_id=11), _inc(db, ci_id=11)
    _inc(db, ago=45, ci_id=11)                         # outside the 30-minute window
    _inc(db, ci_id=11, incident_category_id=4)         # other category
    _inc(db, ci_id=11, process="service_request")      # not an incident
    assert er.run(db, now=NOW) == 0                    # only 2 similar so far
    c = _inc(db, ago=1, location_id=2, ci_id=11)
    assert er.run(db, now=NOW) == 1

    s = db.query(HDClusterSuggestion).one()
    assert (s.ticket_id, s.member_ids, s.status) == (c.id, [a.id, b.id, c.id], "open")
    block = ec.block(db, 1, c)
    assert [m["name"] for m in block["members"]] == [str(a.id), str(b.id), str(c.id)]
    assert block["rule"] == "Outage cluster" and block["window_minutes"] == 30
    assert ec.block(db, 1, a) is None                  # banner only on the newest
    assert [n.user_id for n in db.query(WorkflowNotification)] == [db.query(GRCUser).first().id]
    assert db.query(AuditLog.action).filter(AuditLog.action == "ticket.cluster_suggest").count() == 1

    assert er.run(db, now=NOW) == 0                    # same batch never fires twice
    _inc(db, ci_id=11)
    assert er.run(db, now=NOW) == 0                    # one new incident is not a new batch
    assert rule.id and db.query(HDClusterSuggestion).count() == 1


def test_accept_declares_oldest_and_links_the_rest(db):
    _rule(db)
    a, b, c = _inc(db, ci_id=11), _inc(db, ci_id=11), _inc(db, ci_id=11)
    er.run(db, now=NOW)
    b.status_category = "Resolved"                     # no longer eligible
    db.commit()
    res = ec.accept(db, 1, str(c.id), "agent@x")
    assert res["major"] == str(a.id) and res["linked"] == [str(c.id)]
    assert db.get(HDTicket, a.id).is_major and db.get(HDTicket, c.id).major_parent_id == a.id
    assert db.query(HDClusterSuggestion).one().status == "accepted"
    assert ec.block(db, 1, db.get(HDTicket, c.id)) is None
    with pytest.raises(HTTPException):
        ec.accept(db, 1, str(c.id), "agent@x")         # nothing open any more


def test_dismiss_hides_banner(db):
    _rule(db, n=2)
    _inc(db, business_service_id=4)
    c = _inc(db, business_service_id=4)
    er.run(db, now=NOW)
    ec.dismiss(db, 1, str(c.id), "agent@x")
    assert ec.block(db, 1, c) is None
    assert db.query(HDClusterSuggestion).one().decided_by == "agent@x"


def test_declare_action_opens_major_and_links(db):
    _rule(db, action="declare")
    a, b, c = (_inc(db, location_id=8) for _ in range(3))
    assert er.run(db, now=NOW) == 1
    assert db.get(HDTicket, a.id).is_major and db.get(HDTicket, a.id).major_declared_by == ec.ACTOR
    assert [db.get(HDTicket, x.id).major_parent_id for x in (b, c)] == [a.id, a.id]
    assert ("major_incident_declared", a.id) in db.emitted
    assert db.query(HDClusterSuggestion).count() == 0
    assert er.run(db, now=NOW) == 0                    # majors and children no longer count


def test_rule_validation_for_the_cluster_condition(db):
    base = dict(name="c", condition_type="similar_incidents", condition_value=3, cluster_window_minutes=15,
                cluster_action="declare", raise_priority=True, open_major_incident=True, process="change")
    d = er._clean(db, 1, er.RuleIn(**base))
    assert d["process"] == "incident" and not d["raise_priority"] and not d["open_major_incident"]
    for bad in ({"condition_value": 1}, {"condition_value": 2.5}, {"cluster_window_minutes": None},
                {"cluster_action": None}):
        with pytest.raises(HTTPException):
            er._clean(db, 1, er.RuleIn(**{**base, **bad}))
    other = er._clean(db, 1, er.RuleIn(name="x", condition_type="breached", notify_assignee=True,
                                       cluster_window_minutes=5, cluster_action="suggest"))
    assert other["cluster_window_minutes"] is None and other["cluster_action"] is None
