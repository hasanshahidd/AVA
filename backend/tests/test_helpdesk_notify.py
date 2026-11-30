"""Help Desk notifications: who gets the bell for each ticket event, actor exclusion,
approver resolution fallbacks, email no-op without an account, and the inbound-mail
threading guard."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-notify")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDApproval, HDEmailAccount, HDRoleMap, HDSettings, HDTicket, Role, Team, UserRole,
    WorkflowNotification,
)
from grc.modules.helpdesk_native import mail, notify


@pytest.fixture
def db():
    # one shared in-memory connection, so the after-commit notifier's fresh session sees the data
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, HDTicket, WorkflowNotification, HDSettings, HDEmailAccount,
              HDApproval, HDRoleMap, Role, UserRole):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _users(db, *emails):
    us = [GRCUser(username=e.split("@")[0], email=e) for e in emails]
    db.add_all(us)
    db.flush()
    return us


def _bells(db):
    return sorted((n.user_id, n.subject) for n in db.query(WorkflowNotification).all())


def test_assigned_agent_gets_bell_but_not_the_actor(db):
    agent, req = _users(db, "agent@x", "req@x")
    tk = HDTicket(tenant_id=1, subject="VPN down", raised_by="req@x", assigned_agent="agent@x")
    db.add(tk); db.flush()

    res = notify.ticket_assigned(db, 1, tk, actor="req@x", created=True)
    assert res["in_app"] == 1
    assert _bells(db) == [(agent.id, f"New ticket #{tk.id} assigned to you")]
    # no outgoing account configured -> email is a guarded no-op, never an error
    assert res["email"] == {"sent": False, "reason": "no_account"}

    # self-assignment: the actor is the assignee -> nobody is notified
    db.query(WorkflowNotification).delete()
    assert notify.ticket_assigned(db, 1, tk, actor="AGENT@x")["in_app"] == 0


def test_team_only_ticket_notifies_team_lead(db):
    (lead,) = _users(db, "lead@x")
    team = Team(tenant_id=1, name="Network", lead_user_id=lead.id)
    db.add(team); db.flush()
    tk = HDTicket(tenant_id=1, subject="Switch flapping", agent_group_id=team.id)
    db.add(tk); db.flush()

    notify.ticket_assigned(db, 1, tk)
    assert _bells(db) == [(lead.id, f"Ticket #{tk.id} assigned to Network")]


def test_unassigned_no_team_notifies_nobody(db):
    tk = HDTicket(tenant_id=1, subject="Orphan")
    db.add(tk); db.flush()
    assert notify.ticket_assigned(db, 1, tk) is None
    assert _bells(db) == []


def test_customer_reply_bells_agent_not_sender(db):
    agent, req = _users(db, "agent@x", "req@x")
    tk = HDTicket(tenant_id=1, subject="Printer", raised_by="req@x", assigned_agent="agent@x")
    db.add(tk); db.flush()
    res = notify.customer_replied(db, 1, tk, sender="req@x")
    assert _bells(db) == [(agent.id, f"New reply on ticket #{tk.id}")]
    assert res["email"] is None  # the agent already gets mail.notify_reply_to_agents


def test_approval_goes_to_role_holders_never_the_requester(db):
    cab, req, other = _users(db, "cab@x", "req@x", "other@x")
    role = Role(name="Change Manager")
    db.add(role); db.flush()
    db.add_all([UserRole(tenant_id=1, user_id=cab.id, role_id=role.id),
                UserRole(tenant_id=1, user_id=req.id, role_id=role.id),
                HDRoleMap(tenant_id=1, code="ROLE-CAB", name="CAB member", rbac_preset="Change Manager")])
    tk = HDTicket(tenant_id=1, subject="Patch core switch", raised_by="req@x")
    db.add(tk); db.flush()
    ap = HDApproval(tenant_id=1, ticket_id=tk.id, kind="cab", state="pending",
                    required_role_codes=["ROLE-CAB"])
    db.add(ap); db.flush()

    notify.approval_requested(db, 1, tk, ap)
    assert [u for u, _ in _bells(db)] == [cab.id]  # requester holds the role but is excluded (SoD)


def test_approval_falls_back_to_administrators(db):
    admin, req = _users(db, "admin@x", "req@x")
    role = Role(name="Administrator")
    db.add(role); db.flush()
    db.add(UserRole(tenant_id=1, user_id=admin.id, role_id=role.id))
    tk = HDTicket(tenant_id=1, subject="Laptop", raised_by="req@x")
    db.add(tk); db.flush()
    ap = HDApproval(tenant_id=1, ticket_id=tk.id, kind="request", state="pending")
    db.add(ap); db.flush()

    notify.approval_requested(db, 1, tk, ap)
    assert [u for u, _ in _bells(db)] == [admin.id]


def test_requester_as_only_role_holder_falls_back_to_admins(db):
    req, admin = _users(db, "req@x", "admin@x")
    cm, adm = Role(name="Change Manager"), Role(name="Administrator")
    db.add_all([cm, adm]); db.flush()
    db.add_all([UserRole(tenant_id=1, user_id=req.id, role_id=cm.id),
                UserRole(tenant_id=1, user_id=admin.id, role_id=adm.id),
                HDRoleMap(tenant_id=1, code="ROLE-CAB", name="CAB", rbac_preset="Change Manager")])
    tk = HDTicket(tenant_id=1, subject="x", raised_by="req@x")
    db.add(tk); db.flush()
    ap = HDApproval(tenant_id=1, ticket_id=tk.id, kind="cab", state="pending", required_role_codes=["ROLE-CAB"])
    db.add(ap); db.flush()
    assert notify.approver_user_ids(db, 1, ap, tk) == [admin.id]


def test_approval_notified_only_after_commit_and_not_on_rollback(db):
    (approver,) = _users(db, "approver@x")
    adm = Role(name="Administrator")
    db.add(adm); db.flush()
    db.add(UserRole(tenant_id=1, user_id=approver.id, role_id=adm.id))
    db.commit()

    tk = HDTicket(tenant_id=1, subject="Laptop", raised_by="req@x")
    db.add(tk); db.flush()
    ap = HDApproval(tenant_id=1, ticket_id=tk.id, kind="request", state="pending")
    db.add(ap); db.flush()
    notify.approval_requested_after_commit(db, 1, tk.id, ap.id)
    assert _bells(db) == []          # nothing inside the approval's own transaction
    db.commit()
    assert [u for u, _ in _bells(db)] == [approver.id]

    db.query(WorkflowNotification).delete(); db.commit()
    tk2 = HDTicket(tenant_id=1, subject="Phone", raised_by="req@x")
    db.add(tk2); db.flush()
    ap2 = HDApproval(tenant_id=1, ticket_id=tk2.id, kind="request", state="pending")
    db.add(ap2); db.flush()
    notify.approval_requested_after_commit(db, 1, tk2.id, ap2.id)
    db.rollback()                    # approval never happened
    db.commit()                      # a later unrelated commit must not notify about it
    assert _bells(db) == []


def test_skip_email_workflow_suppresses_email_not_bell(db):
    (agent,) = _users(db, "agent@x")
    db.add(HDSettings(tenant_id=1, skip_email_workflow=True))
    tk = HDTicket(tenant_id=1, subject="x", assigned_agent="agent@x")
    db.add(tk); db.flush()
    res = notify.ticket_assigned(db, 1, tk)
    assert res["in_app"] == 1 and res["email"] is None


def test_csat_rating_persists_even_when_close_is_refused(db, monkeypatch):
    tk = HDTicket(tenant_id=1, subject="x", key="k" * 32)
    db.add(tk); db.commit()
    monkeypatch.setattr(mail, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(mail.tickets, "set_status",
                        lambda *a, **k: {"ok": False, "error": "illegal transition"})

    assert mail.submit_feedback(mail.FeedbackBody(key="k" * 32, rating=1.5), db)["ok"] is False
    res = mail.submit_feedback(mail.FeedbackBody(key="k" * 32, rating=0.8, extra="great"), db)
    assert res == {"ok": True, "name": str(tk.id), "closed": False}
    db.expire_all()
    assert db.get(HDTicket, tk.id).feedback_rating == 0.8  # saved despite the refused close
    again = mail.submit_feedback(mail.FeedbackBody(key="k" * 32, rating=0.2), db)
    assert again == {"ok": False, "error": "already submitted"}


def test_sla_contract_hook_wins_and_never_breaks_selection(monkeypatch):
    from types import SimpleNamespace
    from grc.models import HDServiceLevelAgreement, HDServiceLevelPriority
    from grc.modules.contracts import service as contracts_service
    from grc.modules.helpdesk_native import sla

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDServiceLevelAgreement, HDServiceLevelPriority):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    default = HDServiceLevelAgreement(tenant_id=1, service_level="Default", enabled=True, default_sla=True)
    s.add(default); s.commit()
    tk = SimpleNamespace(id=1, tenant_id=1, priority_id=None)

    contract_sla = SimpleNamespace(id=99)
    monkeypatch.setattr(contracts_service, "contract_sla_for_ticket", lambda db, t: contract_sla)
    assert sla._get_sla(s, tk) is contract_sla                 # a covering contract's SLA wins

    def boom(db, t):
        raise RuntimeError("no contracts table on this tenant")
    monkeypatch.setattr(contracts_service, "contract_sla_for_ticket", boom)
    assert sla._get_sla(s, tk).id == default.id                # failure falls back to normal choice
    s.close()


def test_outbound_emit_hook_maps_events_and_never_raises(db, monkeypatch):
    import sys, types
    from grc.modules.helpdesk_native import tickets
    tk = HDTicket(tenant_id=1, subject="x", raised_by="req@x")
    db.add(tk); db.flush()

    tickets._emit("ticket_created", db, 1, tk)  # integrations module absent -> silent no-op

    seen = []
    fake = types.ModuleType("grc.modules.itsm_integrations.dispatch")
    fake.emit = lambda _db, tid, event, t: seen.append((tid, event, t.id))
    pkg = types.ModuleType("grc.modules.itsm_integrations")
    pkg.dispatch = fake
    monkeypatch.setitem(sys.modules, "grc.modules.itsm_integrations", pkg)
    monkeypatch.setitem(sys.modules, "grc.modules.itsm_integrations.dispatch", fake)

    tickets._event("customer_replied", db, 1, tk, sender="req@x")
    tk.status_category = "Resolved"
    tickets._emit_status(db, 1, tk, old_category="Open")
    assert [e for _, e, _ in seen] == ["reply_added", "status_changed", "ticket_resolved"]

    def boom(*a):
        raise RuntimeError("webhook down")
    fake.emit = boom
    tickets._emit("ticket_created", db, 1, tk)  # a failing integration never breaks the caller


def test_send_skips_non_address_recipients(db):
    assert mail.send(db, 1, ["integration:wazuh"], "s", "<p/>") == {"sent": False, "reason": "no_recipients"}


def test_mail_selfcheck_including_threading_guard():
    mail._selfcheck()  # asserts strict [#id] tag + sender-must-be-on-ticket rule
