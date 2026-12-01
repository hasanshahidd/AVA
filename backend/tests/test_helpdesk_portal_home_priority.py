"""rd-portal: the redesigned requester portal's reads and its priority.

* "Who is affected?" x "How urgent?" reaches every priority P1-P5 through the same matrix a ticket
  gets on create (the old page sent impact = urgency, so P2/P4 were unreachable from Report an issue).
* /portal/ai-status answers the two switches only; /portal/popular is a count per item, this tenant,
  last 90 days; /portal/my-approvals/history is only the caller's votes, with names not emails.
* the catalogue names its approver in words and the approval summary names who decided.
"""
import os
from datetime import datetime, timedelta

os.environ.setdefault("SESSION_SECRET", "test-hd-portal-home")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (GRCUser, HDApproval, HDApprovalVote, HDPriorityMatrix, HDRequestItem, HDRoleMap, HDTicket,
                        HDTicketPriority)
from grc.modules.helpdesk_native import ai_assist, ai_assist_forms, portal, portal_home
from grc.modules.helpdesk_native.tickets import priority_from_matrix

ME, BOSS, OTHER = "me@bank.com", "boss@bank.com", "other@bank.com"
# the portal's words -> the values it sends (portal/_priority.ts)
AFFECTED = {"Just me": "low", "My team": "medium", "The whole branch or many people": "high"}
URGENCY = {"Whenever": "low", "Soon": "medium", "Right away": "high"}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDTicket, HDTicketPriority, HDPriorityMatrix, HDRequestItem, HDRoleMap, HDApproval,
              HDApprovalVote):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    for i, n in enumerate(["P1 – Critical", "P2 – High", "P3 – Medium", "P4 – Low", "P5 – Planning"], 1):
        s.add(HDTicketPriority(id=i, tenant_id=1, name=n, code=f"P{i}"))
    s.add_all([GRCUser(id=1, username="me", email=ME, display_name="Mona Requester", password_hash="x"),
               GRCUser(id=2, username="boss", email=BOSS, display_name="Bilal Manager", password_hash="x")])
    s.commit()
    monkeypatch.setattr(portal, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(portal_home, "tenant_id", lambda _db: 1)
    yield s
    s.close()


def _priority(db, impact, urgency):
    pid = priority_from_matrix(db, 1, impact, urgency)
    return db.get(HDTicketPriority, pid).name if pid else None


# --- impact x urgency -------------------------------------------------------------------------------------
def test_every_priority_is_reachable_from_the_portal_questions(db):
    got = {(a, u): _priority(db, AFFECTED[a], URGENCY[u]) for a in AFFECTED for u in URGENCY}
    assert got[("The whole branch or many people", "Right away")] == "P1 – Critical"
    assert got[("My team", "Right away")] == "P2 – High"
    assert got[("My team", "Soon")] == "P3 – Medium"
    assert got[("Just me", "Soon")] == "P4 – Low"
    assert got[("Just me", "Whenever")] == "P5 – Planning"
    assert set(got.values()) == {"P1 – Critical", "P2 – High", "P3 – Medium", "P4 – Low", "P5 – Planning"}


def test_impact_now_changes_the_priority_where_impact_equal_urgency_could_not(db):
    # the old Report an issue sent impact = urgency: only the diagonal (P1, P3, P5) was reachable
    diagonal = {_priority(db, v, v) for v in ("low", "medium", "high")}
    assert diagonal == {"P1 – Critical", "P3 – Medium", "P5 – Planning"}
    assert _priority(db, "high", "medium") == "P2 – High" and _priority(db, "low", "medium") == "P4 – Low"


def test_the_tenants_own_matrix_wins_for_the_portal_values_too(db):
    db.add(HDPriorityMatrix(tenant_id=1, impact="Low", urgency="High", priority_id=2))
    db.commit()
    assert _priority(db, "low", "high") == "P2 – High"  # case-insensitive, like create


def test_the_report_form_lets_ai_suggest_who_is_affected():
    spec = ai_assist_forms.FORMS["portal_report"]
    impact = next(f for f in spec.fields if f.key == "impact")
    assert impact.label == "Who is affected?"


# --- ai status --------------------------------------------------------------------------------------------
def test_portal_ai_status_returns_the_two_switches_only(db, monkeypatch):
    monkeypatch.setattr(ai_assist, "status", lambda _db, tid: {"configured": True, "form_suggestions": True,
                                                               "email_category": True, "model": "secret"})
    assert portal_home.portal_ai_status(db=db, _=True) == {"configured": True, "form_suggestions": True}


# --- popular ----------------------------------------------------------------------------------------------
def test_popular_counts_this_tenants_recent_requests_per_enabled_item(db):
    now = datetime.utcnow()
    db.add_all([HDRequestItem(id=1, tenant_id=1, code="R1", name="Laptop", enabled=True),
                HDRequestItem(id=2, tenant_id=1, code="R2", name="VPN", enabled=True),
                HDRequestItem(id=3, tenant_id=1, code="R3", name="Old", enabled=False)])
    rows = [(1, 1, now), (1, 1, now), (2, 1, now), (2, 1, now - timedelta(days=200)), (3, 1, now), (1, 2, now)]
    db.add_all([HDTicket(tenant_id=t, subject="x", request_item_id=i, created_at=c) for i, t, c in rows])
    db.commit()
    assert portal_home.portal_popular(db=db, _=True) == {"items": [{"id": 1, "requests": 2}, {"id": 2, "requests": 1}],
                                                         "days": 90}


# --- names, not emails --------------------------------------------------------------------------------------
def _approval(db, ticket_raiser=OTHER, state="pending"):
    t = HDTicket(tenant_id=1, subject="New laptop", raised_by=ticket_raiser)
    db.add(t)
    db.flush()
    ap = HDApproval(tenant_id=1, ticket_id=t.id, kind="request", state=state, required_quorum=1)
    db.add(ap)
    db.flush()
    return t, ap


def test_history_lists_only_my_votes_with_the_requesters_name(db):
    t, ap = _approval(db, ticket_raiser=ME, state="approved")
    db.add_all([HDApprovalVote(approval_id=ap.id, approver=BOSS, decision="approve", comment="ok"),
                HDApprovalVote(approval_id=ap.id, approver=OTHER, decision="reject")])
    db.commit()
    out = portal_home.portal_approval_history(db=db, email=BOSS, _=True)["decisions"]
    assert len(out) == 1
    d = out[0]
    assert (d["subject"], d["requested_by"], d["decision"], d["comment"], d["outcome"]) == \
        ("New laptop", "Mona Requester", "Approved", "ok", "Approved")
    assert ME not in repr(out)


def test_unknown_people_never_show_their_full_address(db):
    assert portal_home.name_of(portal_home.person_names(db, ["ghost@bank.com"]), "ghost@bank.com") == "ghost"


def test_approval_summary_names_who_decided(db, monkeypatch):
    t, ap = _approval(db, ticket_raiser=ME)
    db.add(HDApprovalVote(approval_id=ap.id, approver=BOSS, decision="approve", comment="Fine by me"))
    db.commit()
    monkeypatch.setattr(portal.approver_resolve, "waiting_on", lambda *a: [])
    s = portal._approval_summary(db, 1, t.id, ME)
    assert s["votes"][0]["name"] == "Bilal Manager" and s["votes"][0]["comment"] == "Fine by me"
    assert BOSS not in repr(s["votes"]) and s["can_vote"] is False  # the raiser never votes


def test_catalogue_names_the_approver_in_words(db):
    db.add(HDRoleMap(tenant_id=1, code="ROLE-SEC", name="Information Security"))
    db.add_all([HDRequestItem(id=1, tenant_id=1, code="R1", name="Admin rights", enabled=True,
                              approval_required=True, approver_role="Line Manager + ROLE-SEC"),
                HDRequestItem(id=2, tenant_id=1, code="R2", name="Mouse", enabled=True, approval_required=False,
                              approver_role="ROLE-SEC")])
    db.commit()
    for m in ("HDServiceCategory", "HDBusinessService"):
        getattr(portal, m).__table__.create(db.get_bind(), checkfirst=True)
    from grc.models import HDCustomField, Team
    for t in (Team, HDCustomField):  # r18: the catalogue carries each item's request form
        t.__table__.create(db.get_bind(), checkfirst=True)
    reqs = {r["id"]: r for r in portal.portal_catalogue(db=db, email=ME, _=True)["requests"]}
    assert reqs[1]["approver"] == "Line Manager, then Information Security"
    assert reqs[2]["approver"] is None


def test_my_requests_say_whether_the_team_has_replied(db, monkeypatch):
    db.add_all([HDTicket(id=40, tenant_id=1, subject="a", raised_by=ME, first_responded_on=datetime.utcnow()),
                HDTicket(id=41, tenant_id=1, subject="b", raised_by=ME)])
    db.commit()
    monkeypatch.setattr(portal.tickets, "list_tickets",
                        lambda _db, tid, status, q, raised_by: {"tickets": [{"name": "40"}, {"name": "41"}]})
    rows = portal.my_requests(db=db, email=ME, _=True)["tickets"]
    assert [(r["name"], r["first_responded"]) for r in rows] == [("40", True), ("41", False)]
