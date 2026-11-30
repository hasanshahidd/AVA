"""Newly affected advisories: one bell per recipient, email only for critical/high,
announced once, and nothing for an empty list. sqlite; the mailer is faked."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    GRCUser, HDSettings, Permission, Role, RolePermission, UserRole, WorkflowNotification,
)
from grc.modules.advisories.models import Advisory, AdvisoryCve, AdvisoryEvent
from grc.modules.advisories.notify import notify_newly_affected
from grc.modules.helpdesk_native import mail

T = 1


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [m.__table__ for m in (GRCUser, Role, UserRole, Permission, RolePermission, HDSettings,
                                    WorkflowNotification, Advisory, AdvisoryCve, AdvisoryEvent)]
    GRCUser.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False)()
    yield s
    s.close()


@pytest.fixture()
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send", lambda db, tid, to, subject, html, **kw: sent.append((to, subject))
                        or {"sent": True})
    return sent


def _user(db, name, role):
    u = GRCUser(username=name, email=f"{name}@x.io")
    db.add(u)
    db.flush()
    db.add(UserRole(user_id=u.id, role_id=role.id, tenant_id=T))
    db.flush()
    return u


def _people(db):
    admin, vuln, other = Role(name="Administrator"), Role(name="Vuln Analyst"), Role(name="Approver")
    perm = Permission(name="vulnerabilities:vulnerability_register:view", resource="vulnerabilities", action="view")
    db.add_all([admin, vuln, other, perm])
    db.flush()
    db.add(RolePermission(role_id=vuln.id, permission_id=perm.id))
    return _user(db, "boss", admin), _user(db, "ana", vuln), _user(db, "bob", other)


def _advisory(db, severity, cves=("CVE-2024-1", "CVE-2024-2"), affected=3):
    a = Advisory(tenant_id=T, title="OpenSSL flaw", severity=severity, asset_affected_count=affected)
    db.add(a)
    db.flush()
    db.add_all(AdvisoryCve(tenant_id=T, advisory_id=a.id, cve_id=c) for c in cves)
    db.flush()
    return a


def test_newly_affected_notifies_admin_and_vuln_role_once(db, mails):
    boss, ana, bob = _people(db)
    a = _advisory(db, "critical")

    assert notify_newly_affected(db, T, [a.id]) == 1
    rows = db.query(WorkflowNotification).all()
    assert sorted(r.user_id for r in rows) == [boss.id, ana.id]   # not the Approver
    assert rows[0].subject == "Advisory affects your assets: OpenSSL flaw"
    assert rows[0].message == f"CVE-2024-1, CVE-2024-2. 3 assets affected. Open /advisories/{a.id}"
    assert mails == [(["ana@x.io", "boss@x.io"], "Advisory affects your assets: OpenSSL flaw")]
    assert db.query(AdvisoryEvent).filter_by(advisory_id=a.id, event="notified").count() == 1

    assert notify_newly_affected(db, T, [a.id]) == 0                # second call: already announced
    assert db.query(WorkflowNotification).count() == 2
    assert len(mails) == 1


def test_medium_gets_bell_but_no_email(db, mails):
    _people(db)
    a = _advisory(db, "medium", affected=1)
    assert notify_newly_affected(db, T, [a.id]) == 1
    assert db.query(WorkflowNotification).count() == 2
    assert "1 asset affected" in db.query(WorkflowNotification).first().message
    assert mails == []


def test_empty_list_does_nothing(db, mails):
    _people(db)
    assert notify_newly_affected(db, T, []) == 0
    assert notify_newly_affected(db, T, None) == 0
    assert db.query(WorkflowNotification).count() == 0
    assert db.query(AdvisoryEvent).count() == 0
