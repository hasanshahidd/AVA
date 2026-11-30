"""Round 12: a Help Desk admin's pages open, and the agent-performance report's SLA figure
is the dashboard leaderboard's (one rule, sla_state, over the same tickets)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r12")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Permission, Role, RolePermission
from grc.modules.helpdesk_native import common, contacts, dashboard, itsm_seed, std_reports
from grc.modules.helpdesk_native import router as hd_router
from grc.modules.helpdesk_native.rca import router as rca_router

T = 1
NOW = datetime(2026, 11, 30, 12, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Role, Permission, RolePermission):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _perms(db, role):
    return {p.name for p in db.query(Permission).join(RolePermission, RolePermission.permission_id == Permission.id)
            .filter(RolePermission.role_id == role.id)}


# ─── the Help Desk Admin preset heals to its full permission set ─────────────
def test_role_seed_adds_ticket_view_to_a_settings_only_help_desk_admin(db):
    role = Role(tenant_id=T, name="Help Desk Admin")
    db.add(role)
    db.flush()
    for name in ("helpdesk:settings:manage", "helpdesk:settings:view"):
        p = Permission(name=name, resource=name.rsplit(":", 1)[0], action=name.rsplit(":", 1)[1])
        db.add(p)
        db.flush()
        db.add(RolePermission(role_id=role.id, permission_id=p.id))
    db.commit()

    itsm_seed.seed_hd_roles(db, T)
    itsm_seed.seed_hd_roles(db, T)  # idempotent: no duplicate links

    assert _perms(db, role) == set(itsm_seed._HD_ROLES["Help Desk Admin"]["permissions"])
    assert "helpdesk:tickets:view" in _perms(db, role)
    assert db.query(RolePermission).filter(RolePermission.role_id == role.id).count() == len(_perms(db, role))


def test_boot_heal_runs_the_role_seed_on_an_established_tenant(db, monkeypatch):
    seen = []
    monkeypatch.setattr(itsm_seed, "seed_hd_roles", lambda d, tid: seen.append(tid))
    itsm_seed.seed_if_empty(db, T)  # the other heals fail on this bare db and are skipped
    assert seen == [T]


# ─── Service Desk Admin pages read with the permission their sidebar item needs ─
def _deps(routes, path, method="GET"):
    rt = next(r for r in routes if getattr(r, "path", "") == path and method in r.methods)
    return {d.call for d in rt.dependant.dependencies}


@pytest.mark.parametrize("routes,path", [
    (hd_router.router.routes, "/helpdesk/customers"),
    (contacts.router.routes, "/helpdesk/contacts"),
    (contacts.router.routes, "/helpdesk/contacts/search"),
    (contacts.router.routes, "/helpdesk/contacts/{name}/info"),
    (rca_router.router.routes, "/helpdesk/rca/memory/episodes"),
    (rca_router.router.routes, "/helpdesk/rca/memory/playbooks"),
    (rca_router.router.routes, "/helpdesk/rca/memory/backfill"),
])
def test_admin_page_reads_accept_settings_manage(routes, path):
    deps = _deps(routes, path)
    assert common.require_view_or_admin in deps and common.require_view not in deps


def test_admin_page_writes_still_need_settings_manage():
    assert common.require_settings_manage in _deps(contacts.router.routes, "/helpdesk/contacts", "POST")
    assert common.require_settings_manage in _deps(rca_router.router.routes, "/helpdesk/rca/memory/backfill", "POST")


# ─── agent performance: report SLA == dashboard leaderboard SLA ──────────────
def _t(i, agent, created, resolved, agreement="Fulfilled", **kw):
    base = dict(id=i, tenant_id=T, assigned_agent=agent, created_at=created, first_responded_on=created,
                resolution_date=resolved, response_by=created + timedelta(hours=1),
                resolution_by=created + timedelta(hours=8), agreement_status=agreement,
                status_category="Resolved", status=None, process="incident", approval_state=None, sla=None, sla_id=None,
                service_level_agreement_creation=None, on_hold_since=None,
                feedback_rating=None, ticket_type=None, department=None, team=None, priority=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_report_sla_matches_the_dashboard_leaderboard(monkeypatch):
    from grc.modules.helpdesk_native import agent_metrics
    monkeypatch.setattr(agent_metrics, "for_agents", lambda *a, **k: {})
    monkeypatch.setattr(std_reports, "_names", lambda db, rows: {"bob@x": "Bob", "ann@x": "Ann"})
    c = NOW - timedelta(days=2)
    rows = [
        # Bob resolved both inside the resolution target but missed first response: the
        # agreement is Failed, so both are breached (the old report said 100%)
        _t(1, "bob@x", c, c + timedelta(hours=2), agreement="Failed"),
        _t(2, "bob@x", c, c + timedelta(hours=3), agreement="Failed"),
        _t(3, "ann@x", c, c + timedelta(hours=2)),
        _t(4, "ann@x", c, c + timedelta(hours=12)),                          # resolved late
        _t(5, "ann@x", c, None, status_category="Open", resolution_by=NOW + timedelta(hours=5),
           response_by=NOW + timedelta(hours=1), first_responded_on=None),  # in progress: no verdict
        _t(6, "ann@x", NOW - timedelta(days=45), c),                         # created before the window
    ]
    report = {r["agent"]: r["sla_pct"] for r in std_reports.agent_performance(None, rows, NOW)}
    board = {a: dashboard._window_metrics([t for t in rows if t.assigned_agent == a
                                           and t.created_at >= NOW - timedelta(days=29, hours=12)], set(), NOW)
             for a in ("bob@x", "ann@x")}
    assert report["Bob"] == board["bob@x"]["sla_fulfilled_pct"] == 0.0
    assert report["Ann"] == board["ann@x"]["sla_fulfilled_pct"] == 50.0
