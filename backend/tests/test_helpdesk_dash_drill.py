"""Help Desk dashboard drill-down (r6-dash): every card's number equals the total of the
ticket list it opens. Each test computes a card with the dashboard function and the list
with tickets.list_tickets(drill=...) plus the label filters the browser applies on top
(`_client`, a mirror of tickets/page.tsx), over the same fixture."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-dash-drill")

from collections import Counter
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    Base, HDAgent, HDCommunication, HDDepartment, HDTicket, HDTicketPriority, HDTicketStatus, HDTicketType,
    Team, Tenant,
)
from grc.modules.helpdesk_native import analytics, dashboard, drill, router, tat, team_scope, tickets

_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_itsm_", "wf_")
NOW = datetime.utcnow()
TODAY = NOW.date()
FROM, TO = (TODAY - timedelta(days=6)).isoformat(), TODAY.isoformat()
WINDOW = {"created_from": FROM, "created_to": TO}
H = timedelta(hours=1)


def ago(days=0, hours=0):
    return NOW - timedelta(days=days, hours=hours)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    st = {c: HDTicketStatus(tenant_id=1, label_agent=c if c != "Paused" else "On hold", category=c)
          for c in ("Open", "Paused", "Resolved")}
    p1 = HDTicketPriority(tenant_id=1, name="P1 – Critical", level="Urgent", rank=1)
    p2 = HDTicketPriority(tenant_id=1, name="P2 – High", level="High", rank=2)
    ta, tb = Team(tenant_id=1, name="Desk A"), Team(tenant_id=1, name="Desk B")
    hw, it = HDTicketType(tenant_id=1, name="Hardware"), HDDepartment(tenant_id=1, name="IT")
    s.add_all([*st.values(), p1, p2, ta, tb, hw, it,
               HDAgent(tenant_id=1, user="a@x", agent_name="Alice"), HDAgent(tenant_id=1, user="b@x", agent_name="Bob")])
    s.flush()

    def t(created, status, **kw):
        row = HDTicket(tenant_id=1, subject="s", created_at=created, updated_at=created,
                       status_id=st[status].id, status_category=status, **kw)
        s.add(row)
        return row

    c1 = ago(1)
    t1 = t(c1, "Resolved", agent_group_id=ta.id, priority_id=p1.id, ticket_type_id=hw.id, department_id=it.id,
           assigned_agent="a@x", first_responded_on=c1 + H, response_by=c1 + 2 * H, resolution_date=c1 + 5 * H,
           resolution_by=c1 + 4 * H, feedback_rating=1.0, raised_by="a@x")             # resolved late -> breached
    c2 = ago(2)
    t(c2, "Open", agent_group_id=ta.id, priority_id=p2.id, assigned_agent="a@x", response_by=c2 + H,
      resolution_by=c2 + 9 * H, email_account="desk@x")                                 # open, past due -> breached
    t(ago(3), "Paused", ticket_type_id=hw.id, assigned_agent="b@x", resolution_by=NOW + 72 * H,
      first_responded_on=ago(3) + H, via_customer_portal=True)                          # on hold -> on_track
    t(ago(0, 2), "Open", agent_group_id=tb.id, priority_id=p1.id, response_by=NOW + 3 * H,
      resolution_by=NOW + 20 * H, via_customer_portal=True)                             # due in 3h -> at_risk
    c5 = ago(20)
    t(c5, "Resolved", assigned_agent="a@x", first_responded_on=c5 + H, response_by=c5 + 2 * H,
      resolution_date=ago(1), resolution_by=ago(0, 1), feedback_rating=0.6)             # created before the window
    c6 = ago(4)
    t(c6, "Resolved", agent_group_id=tb.id, priority_id=p2.id, assigned_agent="b@x", department_id=it.id,
      first_responded_on=c6 + 3 * H, response_by=c6 + 2 * H, resolution_date=c6 + 6 * H,
      resolution_by=c6 + 8 * H, feedback_rating=0.8)                                    # late reply, resolved in time -> met
    c7 = ago(5)
    t(c7, "Open", process="change", approval_state="draft", response_by=c7 + H, resolution_by=c7 + 9 * H)  # waiting
    t(ago(6), "Resolved", ticket_type_id=hw.id, resolution_date=ago(5), assigned_agent="b@x")  # no SLA clock
    s.flush()
    s.add(HDCommunication(tenant_id=1, reference_ticket_id=t1.id, sent_or_received="Sent", content="done", sender="a@x"))
    s.commit()
    yield s
    s.close()


def _list(db, **f):
    """The ticket list for a dashboard link: server drill filters, then the browser's label filters."""
    server = {k: v for k, v in f.items() if k in drill.KEYS}
    rows = tickets.list_tickets(db, 1, drill=drill.parse(server))["tickets"]
    return _client(rows, **{k: v for k, v in f.items() if k not in drill.KEYS})


def _client(rows, status=None, team=None, priority=None, agent=None, status_category=None, sla=None):
    def keep(r):
        if status == "__open" and r["status_category"] == "Resolved":
            return False
        for key, want in (("team", team), ("priority", priority)):
            if want is not None and ((r[key] is not None) if want == drill.NONE else r[key] != want):
                return False
        if agent is not None and ((r["agent"] is not None) if agent == drill.NONE else r["agent"] != agent):
            return False
        if status_category is not None and r["status_category"] != status_category:
            return False
        return sla is None or r["sla_state"] in sla.split(",")
    return [r for r in rows if keep(r)]


def n(db, **f):
    return len(_list(db, **f))


# ─── KPI strip + hero ─────────────────────────────────────────────────────────
def test_kpi_cards_equal_their_lists(db):
    a = dashboard.analytics(db, 1, FROM, TO)
    assert a["total"] == n(db, **WINDOW) == 7
    assert a["sla_met"] == n(db, **WINDOW, sla="met")
    assert a["sla_breached"] == n(db, **WINDOW, sla="breached") == 2
    assert a["sla_met"] + a["sla_breached"] == n(db, **WINDOW, sla="met,breached")
    assert a["first_response_count"] == n(db, **WINDOW, has="response") == 3
    assert a["resolution_count"] == n(db, **WINDOW, has="resolution") == 3
    assert a["feedback_count"] == n(db, **WINDOW, has="rating") == 2


def test_number_card_deltas_use_the_kpi_definitions(db):
    nd = dashboard.NativeDashboard(db, 1, FROM, TO)
    cards = {c["title"]: c for c in nd.number_cards()}
    a = dashboard.analytics(db, 1, FROM, TO)
    assert cards["Tickets"]["value"] == a["total"]
    # feedback card now over tickets CREATED in the window, like the Avg feedback KPI beside it
    assert cards["Avg. Feedback Rating"]["value"] == round(a["avg_feedback_rating"], 1)
    # the trend's daily SLA % comes from the same met / breached verdict
    trend = {r["date"]: r for r in nd.trend()[0]["data"]}
    day1 = (TODAY - timedelta(days=1)).isoformat()
    assert trend[day1]["SLA Fulfilled"] == 0  # its one ticket was resolved late


# ─── breakdowns ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("key,param,none", [
    ("by_priority", "priority", dashboard.NO_PRIORITY), ("by_team", "team", dashboard.NO_TEAM),
    ("by_type", "category", dashboard.NO_CATEGORY), ("by_department", "department", dashboard.NO_DEPARTMENT),
    ("by_status_category", "status_category", None),
])
def test_each_breakdown_part_equals_its_list(db, key, param, none):
    parts = dashboard.analytics(db, 1, FROM, TO)[key]
    assert sum(parts.values()) == n(db, **WINDOW)
    for label, count in parts.items():
        assert count == n(db, **WINDOW, **{param: drill.NONE if label == none else label}), (key, label)


def test_channel_breakdown_equals_its_list(db):
    chart = next(c for c in dashboard.NativeDashboard(db, 1, FROM, TO).master() if c["key"] == "tickets_by_channel")
    assert {r["channel"] for r in chart["data"]} >= {"Email", "Portal"}
    for r in chart["data"]:
        assert r["count"] == n(db, **WINDOW, channel=r["channel"]), r


# ─── live SLA cards (any age) + at-risk + open ─────────────────────────────────
def test_sla_health_buckets_and_open_counts_come_from_the_list_rows(db):
    rows = _list(db)
    states = Counter(r["sla_state"] for r in rows)
    assert states == {"breached": 2, "met": 2, "at_risk": 1, "on_track": 1, "waiting": 1, None: 1}
    for state, count in states.items():
        if state:
            assert count == n(db, sla=state)
    assert n(db, status="__open") == 4  # On hold counts as open
    assert n(db, status="__open", sla="breached") == 1
    assert n(db, status="__open", sla="breached,at_risk") == 2


# ─── TAT ─────────────────────────────────────────────────────────────────────
def test_tat_rows_equal_their_lists(db):
    data = tat.tat(db, 1, FROM, TO)
    for key, param, none in (("by_team", "team", tat.NO_TEAM), ("by_priority", "priority", tat.NO_PRIORITY),
                             ("by_agent", "agent", None)):
        for r in data[key]:
            f = {**WINDOW, param: r["agent"] if param == "agent" else (drill.NONE if r["group"] == none else r["group"])}
            assert r["tickets"] == n(db, **f), (key, r["group"])
            assert r["responded"] == n(db, **f, has="response")
            assert r["resolved"] == n(db, **f, has="resolution")
            assert r["first_response_judged"] == n(db, **f, fr_sla="within,late")
            assert r["resolution_judged"] == n(db, **f, res_sla="within,late")


def test_tat_respects_restrict_to_own_team(db):
    team_scope.bind(db, team_scope.Scope(email="nobody@x", team_ids=frozenset({db.query(Team).filter_by(name="Desk B").one().id})))
    try:
        data = tat.tat(db, 1, FROM, TO)
        assert data["overall"]["tickets"] == n(db, **WINDOW) == 2
    finally:
        team_scope.bind(db, None)


# ─── agent performance + leaderboard ────────────────────────────────────────────
def test_agent_performance_cells_equal_their_lists(db):
    rows = {r["agent"]: r for r in dashboard.agent_performance(db, 1, FROM, TO)["agents"]}
    resolved = {"resolved_from": FROM, "resolved_to": TO}
    for email, r in rows.items():
        assert r["assigned"] == n(db, **WINDOW, agent=email)
        assert r["resolved"] == n(db, **resolved, agent=email)
        assert r["open_now"] == n(db, agent=email, status="__open")
        assert r["sla_met"] + r["sla_breached"] == n(db, **WINDOW, agent=email, sla="met,breached")
        assert r["feedback_count"] == n(db, **WINDOW, agent=email, has="rating")
        assert r["first_response_count"] == n(db, **WINDOW, agent=email, has="response")
        assert r["fcr_count"] == n(db, **resolved, agent=email, fcr="1")
    assert rows["a@x"]["resolved"] == 2 and rows["a@x"]["fcr_count"] == 1


# ─── CSAT, breach trend, created-vs-resolved trend ──────────────────────────────
def test_csat_distribution_equals_its_lists(db):
    fb = analytics.get_feedback_received(db, 1, "all", None, FROM, TO)
    assert fb["total"] == n(db, **WINDOW, has="rating") == 2
    for star, count in fb["data"].items():
        assert count == n(db, **WINDOW, csat=str(star))
    a = dashboard.analytics(db, 1, FROM, TO)
    assert fb["average"] == round(a["avg_feedback_rating"], 1)  # the card and the KPI agree


def test_breach_trend_bars_equal_their_lists(db):
    v = analytics.get_sla_violations(db, 1, "all", None, "last week")
    assert v["total"] == n(db, **WINDOW, sla="breached")
    for bar in v["data"]:
        assert bar["count"] == n(db, created_from=bar["from"], created_to=bar["to"], sla="breached"), bar
    month = analytics.get_sla_violations(db, 1, "all", None, "last 3 months")  # weekly bars, clamped ranges
    assert sum(b["count"] for b in month["data"]) == month["total"]
    assert all(b["from"] <= b["to"] for b in month["data"])


def test_daily_trend_points_equal_their_lists(db):
    for day in dashboard.analytics(db, 1, FROM, TO)["trend"]:
        d = day["date"]
        assert day["created"] == n(db, created_from=d, created_to=d)
        assert day["resolved"] == n(db, resolved_from=d, resolved_to=d)


# ─── input validation at the API boundary ───────────────────────────────────────
class _Req:
    def __init__(self, **q):
        self.query_params = q


@pytest.mark.parametrize("q", [{"created_from": "yesterday"}, {"has": "magic"}, {"csat": "9"},
                               {"created_from": TO, "created_to": FROM}, {"channel": "x" * 500}])
def test_list_route_refuses_bad_drill_filters_with_a_friendly_message(db, q):
    with pytest.raises(HTTPException) as e:
        router.list_tickets(_Req(**q), db=db, _=True)
    assert e.value.status_code == 400
    assert "filter" in e.value.detail or "date" in e.value.detail or "too long" in e.value.detail


def test_unknown_and_blank_params_are_ignored(db):
    assert drill.parse({"created_from": "", "page": "2", "back": "/helpdesk/dashboard?range=7"}) == {}


# ─── qa5 A4: one at-risk rule; the list shows the deadline the rule judges ──────
def test_at_risk_is_the_24h_rule_and_the_list_shows_the_judged_deadline(db):
    from grc.models import HDEscalationFiring
    st = db.query(HDTicketStatus).filter_by(category="Open").first()
    far = HDTicket(tenant_id=1, subject="far", created_at=ago(1), updated_at=ago(1), status_id=st.id,
                   status_category="Open", first_responded_on=ago(1), response_by=ago(0, 20), resolution_by=NOW + 6 * 24 * H)
    soon = HDTicket(tenant_id=1, subject="soon", created_at=ago(0, 1), updated_at=ago(0, 1), status_id=st.id,
                    status_category="Open", response_by=NOW + 11 * H, resolution_by=NOW + 30 * H)
    db.add_all([far, soon])
    db.flush()
    db.add(HDEscalationFiring(tenant_id=1, ticket_id=far.id, key="warn1:response"))  # an old warning, now met
    db.commit()
    rows = {r["subject"]: r for r in tickets.list_tickets(db, 1)["tickets"]}
    assert rows["far"]["sla_state"] == "on_track", "due in 6 days is not at risk, warning or not"
    assert rows["soon"]["sla_state"] == "at_risk"
    # unanswered: the response deadline (11h) is the one judged and shown, as on the ticket page
    assert rows["soon"]["sla_due"].startswith(soon.response_by.isoformat()[:16])
    assert rows["far"]["sla_due"].startswith(far.resolution_by.isoformat()[:16])
