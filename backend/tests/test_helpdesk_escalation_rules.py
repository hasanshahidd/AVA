"""Help Desk wave A: SLA breach write (once-only emit), pre-breach warnings (once per
level), escalation rules (each condition + action, idempotent per rule/ticket), manual
Escalate, the assignment-strategy switch, and SLA policy delete."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-escalation-rules")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDAgent, HDEmailAccount, HDEscalationFiring, HDEscalationRule, HDRoleMap,
    HDServiceDay, HDServiceLevelAgreement, HDServiceLevelPriority, HDSettings, HDSupportGroupMap,
    HDTicket, HDTicketActivity, HDTicketPriority, HDTicketStatus, Permission, Role, RolePermission, Team,
    TeamMember, Tenant, UserRole, WorkflowNotification,
)
from hd_roles import grant_ticket_role
from grc.modules.helpdesk_native import (
    assignment, escalation, escalation_rules as er, settings, sla, sla_watch, tickets,
)

NOW = datetime(2026, 11, 24, 12, 0)
H = timedelta(hours=1)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, TeamMember, HDAgent, HDTicketStatus, HDTicketPriority, HDTicket,
              HDTicketActivity, HDSettings, HDEmailAccount, HDSupportGroupMap, HDRoleMap, Role, UserRole,
              Permission, RolePermission,  # r5-ops: assignees need a ticket-capable role
              WorkflowNotification, AuditLog, HDEscalationRule, HDEscalationFiring,
              HDServiceLevelAgreement, HDServiceLevelPriority, HDServiceDay):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.commit()
    s.emitted = []
    monkeypatch.setattr(tickets, "_emit", lambda ev, _db, _tid, t: s.emitted.append((ev, t.id)))
    yield s
    s.close()


def _users(db, *emails):
    us = [GRCUser(username=e.split("@")[0], email=e) for e in emails]
    db.add_all(us)
    db.flush()
    return us


def _team(db, name, lead=None):
    t = Team(tenant_id=1, name=name, lead_user_id=lead.id if lead else None)
    db.add(t)
    db.flush()
    return t


def _ticket(db, **kw):
    base = dict(tenant_id=1, subject="VPN down", status_category="Open", process="incident",
                created_at=NOW - 10 * H, service_level_agreement_creation=NOW - 10 * H)
    base.update(kw)
    t = HDTicket(**base)
    db.add(t)
    db.commit()
    return t


def _bells(db):
    return sorted((n.user_id, n.subject) for n in db.query(WorkflowNotification).all())


# ─── 1. breach write ─────────────────────────────────────────────────────────
def test_breach_written_once_emitted_once_and_owner_belled(db):
    agent, lead = _users(db, "agent@x", "lead@x")
    team = _team(db, "Net", lead)
    t1 = _ticket(db, assigned_agent="agent@x", agent_group_id=team.id, first_responded_on=NOW - 9 * H,
                 resolution_by=NOW - H, agreement_status="Resolution Due")
    t2 = _ticket(db, agent_group_id=team.id, response_by=NOW - 2 * H, resolution_by=NOW + 5 * H,
                 agreement_status="First Response Due")

    assert sla_watch.write_breaches(db, 1, NOW) == 2
    db.expire_all()
    assert db.get(HDTicket, t1.id).agreement_status == "Failed"
    assert db.get(HDTicket, t2.id).agreement_status == "Failed"
    assert sorted(db.emitted) == sorted([("sla_breached", t1.id), ("sla_breached", t2.id)])
    # assignee for t1, team lead for the unassigned t2
    assert _bells(db) == sorted([(agent.id, f"SLA breached: ticket #{t1.id}"),
                                 (lead.id, f"SLA breached: ticket #{t2.id}")])

    assert sla_watch.write_breaches(db, 1, NOW + timedelta(minutes=5)) == 0  # idempotent
    assert len(db.emitted) == 2 and len(_bells(db)) == 2


def test_not_a_breach_by_sla_rule_or_stopped_clock_is_left_alone(db):
    # first response done, resolution still in time -> ITSM rule says not Failed
    ok = _ticket(db, response_by=NOW - 2 * H, first_responded_on=NOW - 3 * H, resolution_by=NOW + H,
                 agreement_status="Resolution Due")
    paused = _ticket(db, status_category="Paused", resolution_by=NOW - H, agreement_status="Paused")
    assert sla_watch.write_breaches(db, 1, NOW) == 0
    db.expire_all()
    assert db.get(HDTicket, ok.id).agreement_status == "Resolution Due"
    assert db.get(HDTicket, paused.id).agreement_status == "Paused"
    assert db.query(HDEscalationFiring).count() == 0 and db.emitted == []


# ─── 2. pre-breach warnings ──────────────────────────────────────────────────
def test_warnings_fire_once_per_level_and_mark_at_risk(db):
    (agent,) = _users(db, "agent@x")
    # 20h resolution window that started 10h ago -> 50% now
    t = _ticket(db, assigned_agent="agent@x", first_responded_on=NOW - 9 * H, resolution_by=NOW + 10 * H)

    assert sla_watch.send_warnings(db, 1, NOW) == 0
    assert sla_watch.at_risk_ids(db, 1) == set()
    assert sla_watch.send_warnings(db, 1, NOW + 5 * H) == 1          # 75%
    assert sla_watch.send_warnings(db, 1, NOW + 5 * H + H / 2) == 0  # still level 1
    assert sla_watch.send_warnings(db, 1, NOW + 8 * H) == 1          # 90%
    assert sla_watch.send_warnings(db, 1, NOW + 9 * H) == 0
    assert [s for _, s in _bells(db)] == [f"SLA warning 1: ticket #{t.id} resolution due soon",
                                          f"SLA warning 2: ticket #{t.id} resolution due soon"]
    assert sla_watch.at_risk_ids(db, 1) == {t.id}


def test_late_first_sweep_sends_only_the_second_warning_and_honours_settings(db):
    _users(db, "agent@x")
    db.add(HDSettings(tenant_id=1, sla_warn1_pct=50, sla_warn2_pct=60))
    # first-response clock: 10h window, 7h elapsed = 70% -> past both custom thresholds
    t = _ticket(db, assigned_agent="agent@x", created_at=NOW - 7 * H, service_level_agreement_creation=NOW - 7 * H,
                response_by=NOW + 3 * H)
    assert sla_watch.send_warnings(db, 1, NOW) == 1
    assert {k for (k,) in db.query(HDEscalationFiring.key)} == {"warn1:response", "warn2:response"}
    assert [s for _, s in _bells(db)] == [f"SLA warning 2: ticket #{t.id} response due soon"]
    assert sla_watch.send_warnings(db, 1, NOW + H) == 0


def test_settings_validate_thresholds_and_strategy():
    ok = SimpleNamespace(sla_warn1_pct=70, sla_warn2_pct=85, assignment_strategy="load_balanced",
                         auto_close_tickets=False, enable_email_ticket_feedback=False, default_agent_status_id=None,
                         auto_close_status_id=None, ticket_reopen_status_id=None)  # validated since b368f588
    settings._validate(None, 1, ok)
    for bad in ({"sla_warn1_pct": 90, "sla_warn2_pct": 80}, {"sla_warn2_pct": 100}, {"sla_warn1_pct": "x"},
                {"assignment_strategy": "random"}):
        with pytest.raises(HTTPException):
            settings._validate(None, 1, SimpleNamespace(**{**vars(ok), **bad}))


# ─── 3. escalation rules ─────────────────────────────────────────────────────
def _rule_ns(**kw):
    base = dict(process=None, priority_id=None, condition_type="breached", condition_value=0)
    base.update(kw)
    return SimpleNamespace(**base)


def _t_ns(**kw):
    base = dict(process="incident", priority_id=None, agreement_status=None, status_category="Open",
                on_hold_since=None, is_merged=False, approval_state=None, assigned_agent=None,
                response_by=None, first_responded_on=None, resolution_by=None, resolution_date=None,
                created_at=NOW - 10 * H, service_level_agreement_creation=NOW - 10 * H)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("rule, ticket, touched, hit", [
    (_rule_ns(), _t_ns(agreement_status="Failed"), None, True),
    (_rule_ns(), _t_ns(resolution_by=NOW - H), None, True),
    (_rule_ns(), _t_ns(resolution_by=NOW + H), None, False),
    (_rule_ns(condition_type="sla_elapsed_pct", condition_value=80), _t_ns(resolution_by=NOW + 2 * H), None, True),
    (_rule_ns(condition_type="sla_elapsed_pct", condition_value=90), _t_ns(resolution_by=NOW + 2 * H), None, False),
    (_rule_ns(condition_type="unassigned_for_minutes", condition_value=30), _t_ns(), None, True),
    (_rule_ns(condition_type="unassigned_for_minutes", condition_value=30), _t_ns(assigned_agent="a@x"), None, False),
    (_rule_ns(condition_type="unassigned_for_minutes", condition_value=900), _t_ns(), None, False),
    (_rule_ns(condition_type="no_update_for_hours", condition_value=4), _t_ns(), NOW - 5 * H, True),
    (_rule_ns(condition_type="no_update_for_hours", condition_value=4), _t_ns(), NOW - 3 * H, False),
    (_rule_ns(process="change"), _t_ns(agreement_status="Failed"), None, False),            # process filter
    (_rule_ns(priority_id=7), _t_ns(agreement_status="Failed", priority_id=3), None, False),  # priority filter
    (_rule_ns(priority_id=7), _t_ns(agreement_status="Failed", priority_id=7), None, True),
])
def test_each_condition_and_filter(rule, ticket, touched, hit):
    assert er.matches(rule, ticket, NOW, touched) is hit


def test_last_touch_ignores_the_sweeps_own_rows(db):
    t = _ticket(db)
    db.add_all([HDTicketActivity(tenant_id=1, ticket_id=t.id, action="changed status to Open", created_at=NOW - 6 * H),
                HDTicketActivity(tenant_id=1, ticket_id=t.id, action="SLA escalation L2: x", created_at=NOW - H),
                HDTicketActivity(tenant_id=1, ticket_id=t.id, action="Escalation rule 'r': y", created_at=NOW - H)])
    db.commit()
    assert er.last_touch(db, 1, [t]) == {t.id: NOW - 6 * H}


def test_rule_actions_apply_once_per_rule_and_ticket(db):
    agent, lead1, lead2 = _users(db, "agent@x", "l1@x", "l2@x")
    t1, t2 = _team(db, "Net L1", lead1), _team(db, "Net L2", lead2)
    p_low = HDTicketPriority(tenant_id=1, name="Low", level="Low", rank=4)
    p_high = HDTicketPriority(tenant_id=1, name="High", level="High", rank=2)
    p_urgent = HDTicketPriority(tenant_id=1, name="Urgent", level="Urgent", rank=1)
    p_off = HDTicketPriority(tenant_id=1, name="Medium", level="Medium", rank=3, disabled=True)
    db.add_all([p_low, p_high, p_urgent, p_off]); db.flush()
    db.add(HDEscalationRule(tenant_id=1, name="Breach to L2", condition_type="breached", condition_value=0,
                            notify_team_lead=True, reassign_team_id=t2.id, raise_priority=True,
                            mark_escalated=True, escalation_reason="Breached SLA"))
    db.add(HDEscalationRule(tenant_id=1, name="Off", enabled=False, condition_type="breached",
                            condition_value=0, raise_priority=True))
    tk = _ticket(db, agent_group_id=t1.id, priority_id=p_low.id, resolution_by=NOW - H,
                 agreement_status="Failed")
    quiet = _ticket(db, agent_group_id=t1.id, priority_id=p_low.id, resolution_by=NOW + 5 * H)

    assert er.run(db, NOW) == 1
    db.expire_all()
    tk = db.get(HDTicket, tk.id)
    assert (tk.agent_group_id, tk.priority_id, tk.escalation_reason) == (t2.id, p_high.id, "Breached SLA")
    assert db.get(HDTicket, quiet.id).agent_group_id == t1.id
    assert _bells(db) == [(lead2.id, f"Escalation: ticket #{tk.id} (Breach to L2)"),  # lead of the NEW team
                          (lead2.id, f"Ticket #{tk.id} is waiting in Net L2")]  # r3-assign: L2 has no agents
    assert db.emitted == [("ticket_escalated", tk.id)]
    acts = [a for (a,) in db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == tk.id)
            .order_by(HDTicketActivity.id)]
    assert acts == ["Moved to Net L2; waiting for an agent: the team has no members",  # r3-assign route_to_team
                    "Escalation rule 'Breach to L2': moved to team Net L2; priority raised to High; marked escalated"]
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.escalation_rule").count() == 1

    assert er.run(db, NOW + timedelta(minutes=5)) == 0  # idempotent per (rule, ticket)
    assert db.get(HDTicket, tk.id).priority_id == p_high.id and len(db.emitted) == 1


def test_notify_only_rule_reaches_users_and_role_without_emitting(db):
    agent, boss, mgr = _users(db, "agent@x", "boss@x", "mgr@x")
    role = Role(name="Service Manager")
    db.add(role); db.flush()
    db.add_all([UserRole(tenant_id=1, user_id=mgr.id, role_id=role.id),
                HDRoleMap(tenant_id=1, code="ROLE-SM", name="Service manager", rbac_preset="Service Manager")])
    db.add(HDEscalationRule(tenant_id=1, name="Stale", condition_type="no_update_for_hours", condition_value=4,
                            notify_assignee=True, notify_emails=["boss@x"], notify_role="ROLE-SM"))
    tk = _ticket(db, assigned_agent="agent@x")
    assert er.run(db, NOW) == 1
    assert {u for u, _ in _bells(db)} == {agent.id, boss.id, mgr.id}
    assert db.emitted == []  # nothing on the ticket changed
    assert db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == tk.id).scalar() \
        == "Escalation rule 'Stale': notified"


def test_rule_crud_validates_and_audits(db):
    user = SimpleNamespace(email="admin@x")
    other = Team(tenant_id=2, name="Other tenant")
    db.add(other); db.commit()
    body = dict(name="Unassigned 30m", condition_type="unassigned_for_minutes", condition_value=30,
                notify_team_lead=True)
    for bad in ({"notify_team_lead": False}, {"condition_value": 0}, {"reassign_team_id": other.id},
                {"notify_role": "ROLE-NOPE"}, {"notify_emails": ["not-an-email"]}):
        with pytest.raises(HTTPException):
            er.create_rule(er.RuleIn(**{**body, **bad}), db, user)
    db.rollback()
    rid = er.create_rule(er.RuleIn(**body), db, user)["rule"]["id"]
    er.update_rule(rid, er.RuleIn(**{**body, "condition_value": 45}), db, user)
    assert er.list_rules(db)["rules"][0]["condition_value"] == 45
    er.delete_rule(rid, db, user)
    assert db.query(HDEscalationRule).count() == 0
    assert [a for (a,) in db.query(AuditLog.action).order_by(AuditLog.id)] == \
        ["escalation_rule.create", "escalation_rule.update", "escalation_rule.delete"]


# ─── 4. manual Escalate ──────────────────────────────────────────────────────
def test_manual_escalate_moves_tier_records_reason_and_counts_toward_level(db):
    agent, lead1, lead2 = _users(db, "agent@x", "l1@x", "l2@x")
    t1, t2 = _team(db, "Net L1", lead1), _team(db, "Net L2", lead2)
    db.add_all([HDSupportGroupMap(tenant_id=1, code="GRP-NET-L1", name="L1", team_id=t1.id),
                HDSupportGroupMap(tenant_id=1, code="GRP-NET-L2", name="L2", team_id=t2.id)])
    tk = _ticket(db, support_group_code="GRP-NET-L1", agent_group_id=t1.id, assigned_agent="agent@x",
                 resolution_by=NOW + 5 * H)

    with pytest.raises(HTTPException):
        er.manual_escalate(db, 1, str(tk.id), "   ", "mgr@x")
    res = er.manual_escalate(db, 1, str(tk.id), "VIP outage", "mgr@x")
    assert res == {"ok": True, "level": 2, "team": "Net L2"}
    db.expire_all()
    tk = db.get(HDTicket, tk.id)
    assert (tk.agent_group_id, tk.assigned_agent, tk.escalation_reason) == (t2.id, None, "VIP outage")
    assert escalation.current_level(db, tk) == 2
    assert [a for (a,) in db.query(HDTicketActivity.action).order_by(HDTicketActivity.id)] == [
        "Escalated to L2 by mgr@x: VIP outage; moved to support group GRP-NET-L2 (was assigned to agent@x)",
        "Moved to Net L2; waiting for an agent: the team has no members (was assigned to agent@x)"]  # r3-assign
    assert lead1.id in {u for u, _ in _bells(db)} and lead2.id in {u for u, _ in _bells(db)}
    assert db.emitted == [("ticket_escalated", tk.id)]
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.escalate").count() == 1

    # no GRP-NET-L3: the team is kept and its lead belled; then L3 is the top
    assert er.manual_escalate(db, 1, str(tk.id), "Still down", "mgr@x")["team"] == "Net L2"
    with pytest.raises(HTTPException):
        er.manual_escalate(db, 1, str(tk.id), "again", "mgr@x")


def test_tenant_isolation_on_manual_escalate(db):
    tk = _ticket(db, tenant_id=2)
    with pytest.raises(HTTPException) as e:
        er.manual_escalate(db, 1, str(tk.id), "x", "mgr@x")
    assert e.value.status_code == 404


# ─── 5. assignment strategy ──────────────────────────────────────────────────
def test_assignment_strategy_switch(db):
    a, b = _users(db, "a@x", "b@x")
    team = _team(db, "Desk")
    db.add_all([TeamMember(team_id=team.id, user_id=a.id), TeamMember(team_id=team.id, user_id=b.id),
                HDAgent(tenant_id=1, user="a@x", agent_name="A"), HDAgent(tenant_id=1, user="b@x", agent_name="B")])
    grant_ticket_role(db, a), grant_ticket_role(db, b)
    st = HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True)
    db.add(st); db.flush()
    _ticket(db, agent_group_id=team.id, assigned_agent="a@x")
    _ticket(db, agent_group_id=team.id, assigned_agent="a@x")
    _ticket(db, agent_group_id=team.id, assigned_agent="b@x")  # newest -> round-robin goes to a next

    new = _ticket(db, agent_group_id=team.id, status_id=st.id)
    assignment.auto_assign(db, new)
    assert new.assigned_agent == "a@x"  # round_robin (default)

    db.add(HDSettings(tenant_id=1, assignment_strategy="load_balanced")); db.commit()
    new.assigned_agent = None
    assignment.auto_assign(db, new)
    assert new.assigned_agent == "b@x"  # fewest open tickets


# ─── 6. SLA policy delete ────────────────────────────────────────────────────
def test_sla_policy_delete_refused_while_open_tickets_use_it(db):
    pol = HDServiceLevelAgreement(tenant_id=1, service_level="Standard")
    db.add(pol); db.flush()
    tk = _ticket(db, sla_id=pol.id)
    with pytest.raises(HTTPException) as e:
        sla.delete_sla(db, 1, str(pol.id), "admin@x")
    assert e.value.status_code == 409
    db.rollback()
    tk.status_category = "Resolved"; db.commit()
    assert sla.delete_sla(db, 1, str(pol.id), "admin@x") == {"ok": True}
    db.expire_all()
    assert db.get(HDTicket, tk.id).sla_id is None and db.query(HDServiceLevelAgreement).count() == 0
    with pytest.raises(HTTPException):
        sla.delete_sla(db, 2, str(pol.id))


# ─── 7. open-major-incident action (wave B module, called lazily) ────────────
def test_major_incident_action_skips_cleanly_without_the_module(db, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "grc.modules.helpdesk_native.major_incident", None)  # ImportError
    import grc.modules.helpdesk_native as hdn
    monkeypatch.setattr(hdn, "major_incident", None, raising=False)  # already imported after merge
    db.add(HDEscalationRule(tenant_id=1, name="MI", condition_type="breached", condition_value=0,
                            open_major_incident=True))
    tk = _ticket(db, agreement_status="Failed")
    assert er.run(db, NOW) == 1
    assert db.query(HDTicketActivity.action).scalar() == f"Escalation rule 'MI': {er.MI_SKIPPED}"
    assert db.emitted == [] and er.run(db, NOW) == 0  # firing recorded, never retried


def test_major_incident_action_calls_declare(db, monkeypatch):
    import sys
    calls = []
    # real signature: declare(db, tid, name: str, actor, ...) — the ticket NAME, not the object
    fake = SimpleNamespace(declare=lambda _db, tid, name, actor: calls.append((tid, int(name), actor)))
    monkeypatch.setitem(sys.modules, "grc.modules.helpdesk_native.major_incident", fake)
    import grc.modules.helpdesk_native as hdn
    monkeypatch.setattr(hdn, "major_incident", fake, raising=False)
    db.add(HDEscalationRule(tenant_id=1, name="MI", condition_type="breached", condition_value=0,
                            open_major_incident=True))
    tk = _ticket(db, agreement_status="Failed")
    assert er.run(db, NOW) == 1
    assert calls == [(1, tk.id, "escalation-rule")]
    assert db.emitted == [("ticket_escalated", tk.id)]


def test_auto_assign_runs_for_any_open_category_status_not_only_the_label_open(db):
    """ITSM processes start tickets at "New": it must auto-assign like "Open"; a paused one must not."""
    (a,) = _users(db, "a@x")
    team = _team(db, "Desk")
    db.add_all([TeamMember(team_id=team.id, user_id=a.id), HDAgent(tenant_id=1, user="a@x", agent_name="A")])
    grant_ticket_role(db, a)
    new_st = HDTicketStatus(tenant_id=1, label_agent="New", category="Open", enabled=True)
    hold = HDTicketStatus(tenant_id=1, label_agent="On Hold", category="Paused", enabled=True)
    db.add_all([new_st, hold]); db.flush()
    t_new = _ticket(db, agent_group_id=team.id, status_id=new_st.id)
    assignment.auto_assign(db, t_new)
    assert t_new.assigned_agent == "a@x"
    t_hold = _ticket(db, agent_group_id=team.id, status_id=hold.id)
    assignment.auto_assign(db, t_hold)
    assert t_hold.assigned_agent is None


# ─── r14 (prod #82): rules must not ping-pong a ticket between teams ─────────
def _moves(db, tk):
    return [a for (a,) in db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == tk.id)
            .order_by(HDTicketActivity.id) if "moved to team" in a.lower() or a.startswith("Escalation rule")]


def test_rules_do_not_ping_pong_a_ticket_between_teams(db):
    desk, fin, rot = _team(db, "IT Helpdesk"), _team(db, "Finance Ops"), _team(db, "Support Rotation")
    db.add_all([
        HDEscalationRule(tenant_id=1, name="Unassigned 30m to IT Helpdesk", sort_order=1,
                         condition_type="unassigned_for_minutes", condition_value=30, reassign_team_id=desk.id),
        HDEscalationRule(tenant_id=1, name="Breached to Finance Ops", sort_order=2,
                         condition_type="breached", condition_value=0, reassign_team_id=fin.id),
        HDEscalationRule(tenant_id=1, name="Stale to Support Rotation", sort_order=3,
                         condition_type="no_update_for_hours", condition_value=4, reassign_team_id=rot.id),
    ])
    tk = _ticket(db, agent_group_id=rot.id, resolution_by=NOW - H, agreement_status="Failed")
    for minutes in (0, 5, 10, 60):  # many sweeps in the same hours
        er.run(db, NOW + timedelta(minutes=minutes))
    db.expire_all()
    tk = db.get(HDTicket, tk.id)
    acts = _moves(db, tk)
    assert tk.agent_group_id == desk.id                     # the first rule routed it ...
    assert sum("moved to team" in a for a in acts) == 1     # ... and nothing moved it again
    assert any("team kept: it was moved less than 4 hours ago" in a for a in acts)
    assert db.query(HDEscalationFiring).filter(HDEscalationFiring.ticket_id == tk.id).count() == 3  # each once


def test_rule_does_not_undo_a_recent_tier_escalation(db):
    l1, l2, other = _team(db, "Net L1"), _team(db, "Net L2"), _team(db, "Desk")
    db.add(HDEscalationRule(tenant_id=1, name="Breach to Desk", condition_type="breached", condition_value=0,
                            reassign_team_id=other.id))
    tk = _ticket(db, agent_group_id=l2.id, resolution_by=NOW - H, agreement_status="Failed")
    db.add(HDTicketActivity(tenant_id=1, ticket_id=tk.id, created_at=NOW - timedelta(minutes=20),
                            action="SLA escalation L2: resolution SLA breached; moved to support group G-L2"))
    db.commit()
    assert er.run(db, NOW) == 1
    db.expire_all()
    assert db.get(HDTicket, tk.id).agent_group_id == l2.id
    assert db.emitted == []  # nothing changed: no escalation event


def test_rule_never_routes_a_ticket_back_to_a_team_a_rule_left(db):
    a, b = _team(db, "A"), _team(db, "B")
    r = HDEscalationRule(tenant_id=1, name="Back to A", condition_type="breached", condition_value=0,
                         reassign_team_id=a.id)
    db.add(r)
    tk = _ticket(db, agent_group_id=b.id, resolution_by=NOW - H, agreement_status="Failed")
    db.add(HDTicketActivity(tenant_id=1, ticket_id=tk.id, created_at=NOW - 10 * H,
                            action="Escalation rule 'Old': moved to team A"))
    db.commit()
    assert er._fire(db, 1, r, tk, NOW) is True
    db.expire_all()
    assert db.get(HDTicket, tk.id).agent_group_id == b.id
    assert "already routed it to A once" in _moves(db, tk)[-1]


def test_rule_moves_once_the_cooldown_has_passed(db):
    a, b = _team(db, "A"), _team(db, "B")
    r = HDEscalationRule(tenant_id=1, name="To B", condition_type="breached", condition_value=0,
                         reassign_team_id=b.id)
    db.add(r)
    tk = _ticket(db, agent_group_id=a.id, resolution_by=NOW - H, agreement_status="Failed")
    db.add(HDTicketActivity(tenant_id=1, ticket_id=tk.id, created_at=NOW - 5 * H, action="moved to team A"))
    db.commit()
    assert er._fire(db, 1, r, tk, NOW) is True
    db.expire_all()
    assert db.get(HDTicket, tk.id).agent_group_id == b.id
