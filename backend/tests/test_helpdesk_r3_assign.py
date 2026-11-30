"""Help Desk round 3 "assign": re-assignment after every team move (one shared helper,
each path), "restrict tickets to own team" across the read surfaces, weighted
assignment, and the VIP requester flag + escalation condition."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r3-assign")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, Base, GRCUser, HDAgent, HDContact, HDCustomer, HDEscalationRule, HDSettings,
    HDSupportGroupMap, HDTicket, HDTicketActivity, HDTicketStatus, Permission, Role, RolePermission,
    Team, TeamMember, Tenant, UserRole, WorkflowNotification,
)
from grc.modules.helpdesk_native import (
    assignment, dashboard, escalation, escalation_rules as er, people, team_scope, team_weights,
    tickets, vip,
)
from hd_roles import grant_ticket_role

NOW = datetime(2026, 11, 29, 12, 0)
H = timedelta(hours=1)
_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_itsm_", "wf_")  # wf_: the workflow event hooks fire on ticket inserts


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.commit()
    s.emitted = []
    monkeypatch.setattr(tickets, "_emit", lambda ev, _db, _tid, t: s.emitted.append((ev, t.id)))
    monkeypatch.setattr("grc.modules.helpdesk_native.mail.send", lambda *a, **k: None)  # no SMTP
    yield s
    s.close()


def _user(db, email):
    u = GRCUser(username=email.split("@")[0], email=email)
    db.add(u)
    db.flush()
    return u


def _team(db, name, *agents, lead=None, inactive=(), weights=None):
    t = Team(tenant_id=1, name=name, lead_user_id=lead.id if lead else None)
    db.add(t)
    db.flush()
    for e in agents:
        u = db.query(GRCUser).filter(GRCUser.email == e).first() or _user(db, e)
        db.add(TeamMember(team_id=t.id, user_id=u.id, weight=(weights or {}).get(e, 1)))
        if not db.query(HDAgent).filter(HDAgent.user == e).first():
            db.add(HDAgent(tenant_id=1, user=e, agent_name=e, is_active=e not in inactive))
            grant_ticket_role(db, u)  # r5-ops: assignees need a ticket-capable role
    db.commit()
    return t


def _ticket(db, **kw):
    base = dict(tenant_id=1, subject="VPN down", status_category="Open", process="incident",
                created_at=NOW - 10 * H, service_level_agreement_creation=NOW - 10 * H)
    base.update(kw)
    t = HDTicket(**base)
    db.add(t)
    db.commit()
    return t


def _acts(db, t):
    return [a for (a,) in db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == t.id)
            .order_by(HDTicketActivity.id)]


def _bells(db):
    return {(n.user_id, n.subject) for n in db.query(WorkflowNotification).all()}


# ═══ 1. re-assignment after a team move ═════════════════════════════════════
def test_route_picks_from_new_team_skips_inactive_and_keeps_member(db):
    old = _team(db, "L1", "a@x")
    new = _team(db, "L2", "dead@x", "b@x", inactive=("dead@x",))
    t = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    t.agent_group_id = new.id
    assert assignment.route_to_team(db, t, old.id) == "assigned"
    assert t.assigned_agent == "b@x"  # the inactive member is skipped
    assert _acts(db, t)[-1] == "Moved to L2: auto-assigned to b@x"
    b = db.query(GRCUser).filter(GRCUser.email == "b@x").one()
    assert (b.id, f"Ticket #{t.id} assigned to you") in _bells(db)
    # an assignee who is already an active member of the new team is kept
    both = _team(db, "Both", "b@x", "c@x")
    t.agent_group_id = both.id
    assert assignment.route_to_team(db, t, new.id) is None and t.assigned_agent == "b@x"
    # same team / resolved ticket: nothing to do
    assert assignment.route_to_team(db, t, both.id) is None
    t.status_category, t.agent_group_id = "Resolved", new.id
    assert assignment.route_to_team(db, t, both.id) is None and t.assigned_agent == "b@x"


def test_route_waits_unassigned_logs_and_bells_lead_when_nobody(db):
    lead = _user(db, "lead@x")
    empty = _team(db, "Night shift", "off@x", lead=lead, inactive=("off@x",))
    t = _ticket(db, assigned_agent="a@x")
    t.agent_group_id = empty.id
    assert assignment.route_to_team(db, t, None) == "waiting"
    assert t.assigned_agent is None
    assert _acts(db, t)[-1] == ("Moved to Night shift; waiting for an agent: none of its members is an active "
                                "agent (was assigned to a@x)")
    assert (lead.id, f"Ticket #{t.id} is waiting in Night shift") in _bells(db)


def test_sla_escalation_assigns_next_tier_agent(db):
    t1, t2 = _team(db, "Net L1", "a@x"), _team(db, "Net L2", "l2agent@x")
    db.add_all([HDSupportGroupMap(tenant_id=1, code="GRP-NET-L1", name="L1", team_id=t1.id),
                HDSupportGroupMap(tenant_id=1, code="GRP-NET-L2", name="L2", team_id=t2.id)])
    tk = _ticket(db, support_group_code="GRP-NET-L1", agent_group_id=t1.id, assigned_agent="a@x",
                 resolution_by=NOW - H, service_level_agreement_creation=NOW - 9 * H)
    assert escalation.run_sweep(db, NOW) == 1
    db.refresh(tk)
    assert (tk.agent_group_id, tk.assigned_agent) == (t2.id, "l2agent@x")
    assert _acts(db, tk)[-1] == "Moved to Net L2: auto-assigned to l2agent@x"


def test_escalation_takes_over_even_if_old_agent_is_in_next_tier(db):
    t1, t2 = _team(db, "L1", "a@x"), _team(db, "L2", "a@x", "b@x")
    db.add_all([HDSupportGroupMap(tenant_id=1, code="G-L1", name="L1", team_id=t1.id),
                HDSupportGroupMap(tenant_id=1, code="G-L2", name="L2", team_id=t2.id)])
    # round robin: the newest assigned L2 ticket went to a@x, so b@x is next
    _ticket(db, agent_group_id=t2.id, assigned_agent="a@x")
    tk = _ticket(db, support_group_code="G-L1", agent_group_id=t1.id, assigned_agent="a@x")
    er.manual_escalate(db, 1, str(tk.id), "Customer waiting", "mgr@x")
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "b@x"


def test_escalation_rule_reassign_runs_new_team_assignment(db):
    old, new = _team(db, "Desk", "a@x"), _team(db, "Experts", "e@x")
    r = HDEscalationRule(tenant_id=1, name="Old tickets to experts", enabled=True, sort_order=1,
                         condition_type="no_update_for_hours", condition_value=1, reassign_team_id=new.id)
    db.add(r)
    tk = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    assert er._fire(db, 1, r, tk) is True
    db.expire_all()
    tk = db.get(HDTicket, tk.id)
    assert (tk.agent_group_id, tk.assigned_agent) == (new.id, "e@x")


def test_manual_and_bulk_team_move_assign(db):
    """tickets.assign(team=...) is the Team picker, the bulk "team" action and ITSM inbound."""
    old, new = _team(db, "Desk", "a@x"), _team(db, "Apps", "p@x")
    tk = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    assert tickets.assign(db, 1, str(tk.id), team="Apps", actor_email="mgr@x") == {"ok": True}
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "p@x"
    assert ("ticket_assigned", tk.id) in db.emitted  # outbound sync still told


def test_itsm_inbound_group_change_assigns(db, monkeypatch):
    from grc.modules.itsm_integrations import sync_engine
    old, new = _team(db, "Desk", "a@x"), _team(db, "Network", "n@x")
    tk = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    assert sync_engine._apply_one(db, 1, tk, "group", "Network", "itsm:servicenow") is None
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "n@x"


def test_rail_edit_and_support_group_assign_and_audit(db):
    old, new, grp_team = _team(db, "Desk", "a@x"), _team(db, "Apps", "p@x"), _team(db, "DB", "d@x")
    db.add(HDSupportGroupMap(tenant_id=1, code="GRP-DB", name="DB", team_id=grp_team.id))
    tk = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    assert tickets.update(db, 1, str(tk.id), {"agent_group": "Apps"}, actor_email="mgr@x")["ok"]
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "p@x"
    audit = db.query(AuditLog).filter(AuditLog.action == "ticket.update").order_by(AuditLog.id.desc()).first()
    assert audit is not None and "assigned_agent" in str(audit.changes)
    assert tickets.update(db, 1, str(tk.id), {"support_group_code": "GRP-DB"}, actor_email="mgr@x")["ok"]
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "d@x"


def test_workflow_set_field_team_assigns(db):
    from grc.modules.workflows import helpdesk as wf
    old, new = _team(db, "Desk", "a@x"), _team(db, "Apps", "p@x")
    tk = _ticket(db, agent_group_id=old.id, assigned_agent="a@x")
    ctx = SimpleNamespace(db=db, tenant_id=1, workflow_name="Route apps")
    assert wf.helpdesk_set_field(ctx, {"ticket_id": tk.id, "field": "team", "value": "Apps"})["ok"]
    db.expire_all()
    assert db.get(HDTicket, tk.id).assigned_agent == "p@x"


def test_mail_rule_team_assigns_at_create(db):
    """Mail rules route at create (verdict.fields -> create_ticket): create's auto-assign runs."""
    team = _team(db, "Mailroom", "m@x")
    st = HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True, process="incident")
    db.add(st)
    db.commit()
    res = tickets.create_ticket(db, 1, {"subject": "Printer jam", "agent_group_id": team.id}, raised_by="u@x")
    assert db.get(HDTicket, int(res["name"])).assigned_agent == "m@x"


# ═══ 2. restrict tickets to own team ════════════════════════════════════════
def _restricted_world(db):
    db.add(HDSettings(tenant_id=1, restrict_tickets_by_agent_group=True))
    agent = _user(db, "agent@x")
    mine, other = _team(db, "Mine", "agent@x"), _team(db, "Other", "o@x")
    led = Team(tenant_id=1, name="Led", lead_user_id=agent.id)
    db.add(led)
    db.commit()
    a = _ticket(db, subject="team ticket", agent_group_id=mine.id)
    b = _ticket(db, subject="other team", agent_group_id=other.id, raised_by="agent@x")
    c = _ticket(db, subject="assigned to me", agent_group_id=other.id, assigned_agent="Agent@x")
    d = _ticket(db, subject="led team", agent_group_id=led.id)
    e = _ticket(db, subject="no team")
    return agent, (a, b, c, d, e)


def _grant(db, user, role_name, perm=None):
    role = Role(tenant_id=1, name=role_name)
    db.add(role)
    db.flush()
    db.add(UserRole(user_id=user.id, role_id=role.id, tenant_id=1))
    if perm:
        p = Permission(name=perm, resource="helpdesk", action="manage")
        db.add(p)
        db.flush()
        db.add(RolePermission(role_id=role.id, permission_id=p.id))
    db.commit()


def test_scope_for_agent_admin_manager_and_setting_off(db):
    agent, _ = _restricted_world(db)
    sc = team_scope.for_user(db, 1, agent)
    assert sc.email == "agent@x" and len(sc.team_ids) == 2  # member of Mine + lead of Led
    admin, mgr = _user(db, "admin@x"), _user(db, "mgr@x")
    _grant(db, admin, "Administrator")
    _grant(db, mgr, "Help Desk Admin", "helpdesk:settings:manage")
    assert team_scope.for_user(db, 1, admin) is None and team_scope.for_user(db, 1, mgr) is None
    db.query(HDSettings).update({"restrict_tickets_by_agent_group": False})
    assert team_scope.for_user(db, 1, agent) is None


def test_list_search_dashboard_and_bulk_are_scoped(db):
    agent, (a, b, c, d, e) = _restricted_world(db)
    team_scope.bind(db, team_scope.for_user(db, 1, agent))
    names = {r["subject"] for r in tickets.list_tickets(db, 1)["tickets"]}
    assert names == {"team ticket", "assigned to me", "led team"}
    assert [r["subject"] for r in tickets.list_tickets(db, 1, q="other")["tickets"]] == []
    # the requester portal (raised_by) is never team-scoped
    assert [r["subject"] for r in tickets.list_tickets(db, 1, raised_by="agent@x")["tickets"]] == ["other team"]
    assert {r["name"] for r in dashboard.recent(db, 1)["recent"]} == {str(a.id), str(c.id), str(d.id)}
    assert tickets.bulk_reply(db, 1, [a.id, b.id], "hello", sender="agent@x") == {"ok": False, "error": f"not found: {b.id}"}
    team_scope.bind(db, None)  # unrestricted session (background work) sees everything
    assert tickets.list_tickets(db, 1)["total"] == 5


def _request(path):
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": path, "headers": [], "query_string": b""})


def test_ticket_routes_403_outside_scope(db, monkeypatch):
    agent, (a, b, c, d, e) = _restricted_world(db)
    monkeypatch.setattr(team_scope, "_caller", lambda *a_, **k: agent)
    team_scope.bind_request(_request(f"/grc/helpdesk/tickets/{a.id}"), token="t", authorization=None, db=db)
    with pytest.raises(HTTPException) as ex:
        team_scope.bind_request(_request(f"/grc/helpdesk/tickets/{e.id}/reply"), token="t", authorization=None, db=db)
    assert ex.value.status_code == 403
    with pytest.raises(HTTPException):
        team_scope.bind_request(_request(f"/grc/helpdesk/incidents/{e.id}"), token="t", authorization=None, db=db)
    # the requester opening their own request's attachments is allowed
    team_scope.bind_request(_request(f"/grc/helpdesk/tickets/{b.id}/attachments"), token="t", authorization=None, db=db)
    # no token: nothing bound, the route's own gate answers
    db.info.pop(team_scope.KEY, None)
    team_scope.bind_request(_request(f"/grc/helpdesk/tickets/{e.id}"), token=None, authorization=None, db=db)
    assert team_scope.KEY not in db.info


def test_reporting_dataset_and_odata_are_scoped(db):
    from grc.modules.itsm_integrations import odata
    from grc.routers import reporting_router
    agent, (a, b, c, d, e) = _restricted_world(db)
    q = reporting_router._tenant_scope(db.query(HDTicket), HDTicket, agent, db)
    assert {t.id for t in q.all()} == {a.id, c.id, d.id}
    key = SimpleNamespace(tenant_id=1, created_by="agent@x")
    team_scope.bind(db, team_scope.for_email(db, key.tenant_id, key.created_by))
    assert {i for (i,) in odata._tickets_base(db, 1).all()} == {a.id, c.id, d.id}
    team_scope.bind(db, team_scope.for_email(db, 1, "gone@x"))  # creator no longer exists: fail closed
    assert odata._tickets_base(db, 1).all() == []


# ═══ 3. weighted assignment ═════════════════════════════════════════════════
def test_weighted_distribution_is_proportional(db):
    team = _team(db, "Desk", "a@x", "b@x", weights={"a@x": 3, "b@x": 1})
    db.add(HDSettings(tenant_id=1, assignment_strategy="weighted"))
    st = HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True)
    db.add(st)
    db.commit()
    got = []
    for _ in range(8):
        t = _ticket(db, agent_group_id=team.id, status_id=st.id)
        assignment.auto_assign(db, t)
        db.commit()
        got.append(t.assigned_agent)
    assert got.count("a@x") == 6 and got.count("b@x") == 2


def test_set_weights_validates_audits_and_lists(db):
    team = _team(db, "Desk", "a@x", "b@x")
    a = db.query(GRCUser).filter(GRCUser.email == "a@x").one()
    w = team_weights.MemberWeight
    assert team_weights.set_weights(db, 1, team.id, [w(user_id=a.id, weight=4)], "mgr@x") == {"ok": True, "changed": 1}
    assert {m["name"]: m["weight"] for m in people.list_teams(db, 1)["teams"][0]["members"]} == {"a@x": 4, "b@x": 1}
    assert db.query(AuditLog).filter(AuditLog.action == "team.weights").count() == 1
    with pytest.raises(HTTPException) as ex:
        team_weights.set_weights(db, 1, team.id, [w(user_id=9999, weight=2)], "mgr@x")
    assert ex.value.status_code == 400
    with pytest.raises(HTTPException) as ex:
        team_weights.set_weights(db, 2, team.id, [w(user_id=a.id, weight=2)], "mgr@x")  # other tenant
    assert ex.value.status_code == 404
    with pytest.raises(Exception):
        w(user_id=a.id, weight=0)


def test_settings_accept_weighted(db):
    from grc.modules.helpdesk_native import settings
    s = HDSettings(tenant_id=1, assignment_strategy="weighted")
    settings._validate(db, 1, s)  # no raise
    s.assignment_strategy = "random"
    with pytest.raises(HTTPException):
        settings._validate(db, 1, s)


# ═══ 4. VIP requesters ══════════════════════════════════════════════════════
def test_vip_customer_and_contact_detection_and_chip(db):
    cust = HDCustomer(tenant_id=1, customer_name="Bank", is_vip=True)
    db.add_all([cust, HDContact(tenant_id=1, email_id="Ceo@Corp.com", is_vip=True),
                HDContact(tenant_id=1, email_id="joe@corp.com")])
    db.commit()
    by_customer = _ticket(db, customer_id=cust.id)
    by_contact = _ticket(db, raised_by="ceo@corp.com")
    plain = _ticket(db, raised_by="joe@corp.com")
    vips = vip.lookup(db, 1)
    assert [vip.why_vip(t, vips) for t in (by_customer, by_contact, plain)] == ["customer", "contact", None]
    assert vip.detail_block(db, 1, by_customer) == {"via": "customer", "label": "VIP customer Bank"}
    assert vip.detail_block(db, 1, plain) is None


def test_vip_flag_edit_audited(db):
    from grc.modules.helpdesk_native import contacts
    cust = HDCustomer(tenant_id=1, customer_name="Bank")
    c = HDContact(tenant_id=1, email_id="x@corp.com")
    db.add_all([cust, c])
    db.commit()
    people.update_customer(db, 1, str(cust.id), {"is_vip": True}, actor="mgr@x")
    contacts.edit_contact(db, 1, str(c.id), {"is_vip": True}, actor="mgr@x")
    contacts.edit_contact(db, 1, str(c.id), {"phone": "1"}, actor="mgr@x")  # untouched flag: no audit
    db.expire_all()
    assert db.get(HDCustomer, cust.id).is_vip and db.get(HDContact, c.id).is_vip
    assert sorted(a for (a,) in db.query(AuditLog.action)) == ["contact.vip", "customer.vip"]


def test_requester_vip_escalation_rule_fires_only_for_vip(db, monkeypatch):
    monkeypatch.setattr(er.sla_watch, "_open_running",
                        lambda _db, _tid: _db.query(HDTicket).filter(HDTicket.status_category == "Open").all())
    lead = _user(db, "lead@x")
    team = _team(db, "Desk", "a@x", lead=lead)
    db.add(HDContact(tenant_id=1, email_id="ceo@corp.com", is_vip=True))
    body = er.RuleIn(name="VIP to lead", condition_type="requester_vip", condition_value=0, notify_team_lead=True)
    d = er._clean(db, 1, body)
    assert d["condition_value"] == 0
    db.add(HDEscalationRule(tenant_id=1, **d))
    db.commit()
    vip_t = _ticket(db, agent_group_id=team.id, raised_by="ceo@corp.com")
    _ticket(db, agent_group_id=team.id, raised_by="joe@corp.com")
    assert er.run(db, NOW) == 1
    assert any(a.startswith("Escalation rule 'VIP to lead'") for a in _acts(db, vip_t))
    assert er.run(db, NOW) == 0  # once per ticket
    assert er.matches(SimpleNamespace(process=None, priority_id=None, condition_type="requester_vip",
                                      condition_value=0), vip_t, NOW, None) is False
