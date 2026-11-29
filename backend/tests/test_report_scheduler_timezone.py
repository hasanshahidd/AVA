"""Scheduled reports run in the WORKSPACE time zone (RFP row 36, round-3 reports): default
Asia/Karachi, an admin-only setting stored on the Help Desk settings row, wall-clock
`start_local` conversion, DST-stable stepping, the claim path and the email's time line.
In-memory SQLite; the real export path; no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-report-scheduler-tz")

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.models as m
from grc.modules.license_management.models import LicenseEntitlement
from grc.modules.report_scheduler import router as R, service as S, tenant_tz
from grc.modules.report_scheduler.models import ScheduledReport

NOW = datetime(2026, 10, 15, 12, 0, 0)


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _r: setattr(c, "isolation_level", None))
    event.listen(engine, "begin", lambda c: c.exec_driver_sql("BEGIN"))
    for cls in (m.Tenant, m.GRCUser, m.Role, m.UserRole, m.Permission, m.RolePermission, m.AuditLog,
                m.ReportDefinition, ScheduledReport, m.HDSettings, LicenseEntitlement):
        cls.__table__.create(bind=engine, checkfirst=True)
    monkeypatch.setattr(S, "_utcnow", lambda: NOW)
    S._ENSURED.clear()
    db = sessionmaker(bind=engine, autoflush=False, future=True)()
    t = m.Tenant(name="Acme", slug="acme", primary_contact_email="admin@acme.test")
    db.add(t)
    db.flush()
    admin = m.GRCUser(username="admin", email="admin@acme.test", is_active=True)
    viewer = m.GRCUser(username="viewer", email="viewer@acme.test", is_active=True)
    db.add_all([admin, viewer])
    db.add(LicenseEntitlement(tenant_id=t.id, publisher="MS", product="SQL", license_type="perpetual",
                              license_metric="per_device", total_quantity=1, currency="USD", status="active"))
    db.commit()
    yield SimpleNamespace(db=db, tid=t.id, admin=admin, viewer=viewer)
    db.close()


def make(env, **over):
    body = {"name": "Licences", "dataset": "licenses", "recipients": ["boss@acme.test"],
            "frequency": "daily", "format": "csv"}
    body.update(over)
    return S.create_schedule(env.db, env.admin, env.tid, body)


def test_default_is_karachi_even_without_a_settings_row(env):
    assert tenant_tz.tenant_tz_name(env.db, env.tid) == "Asia/Karachi"
    env.db.add(m.HDSettings(tenant_id=env.tid, time_zone="Not/AZone"))
    env.db.commit()
    assert tenant_tz.tenant_tz_name(env.db, env.tid) == "Asia/Karachi"     # unusable value -> default


def test_missing_settings_table_reads_as_default():
    engine = create_engine("sqlite://")
    db = sessionmaker(bind=engine)()
    assert tenant_tz.tenant_tz_name(db, 1) == "Asia/Karachi"
    db.close()


def test_start_local_is_wall_clock_in_the_workspace_zone(env):
    row = make(env, start_local="2026-10-16T08:00")
    assert row.start_at == datetime(2026, 10, 16, 3, 0)                    # 08:00 PKT = 03:00 UTC
    assert row.next_run == datetime(2026, 10, 16, 3, 0)
    with pytest.raises(S.ScheduleError, match="date and time"):
        make(env, name="bad", start_local="tomorrow")


def test_default_first_send_is_0600_local(env):
    row = make(env)                                                          # no start given
    assert row.start_at == datetime(2026, 10, 16, 1, 0)                    # next 06:00 PKT after 12:00 UTC (17:00 PKT)


def test_dst_zone_keeps_local_time_of_day(env):
    ny = ZoneInfo("America/New_York")
    anchor = datetime(2026, 10, 30, 12, 0)                                  # 08:00 EDT
    nxt = S.next_occurrence(anchor, "weekly", datetime(2026, 11, 2), ny)    # after the 1 Nov DST change
    assert nxt == datetime(2026, 11, 6, 13, 0)                              # still 08:00 local (EST)
    assert S.next_occurrence(anchor, "weekly", datetime(2026, 11, 2)) == datetime(2026, 11, 6, 12, 0)  # UTC stepping


def test_claim_steps_in_the_tenant_zone(env):
    env.db.add(m.HDSettings(tenant_id=env.tid, time_zone="America/New_York"))
    env.db.commit()
    row = make(env, frequency="weekly", start_local="2026-10-30T08:00")
    assert row.start_at == datetime(2026, 10, 30, 12, 0)
    assert S.claim_due(env.db, datetime(2026, 11, 2)) == [row.id]
    env.db.refresh(row)
    assert row.next_run == datetime(2026, 11, 6, 13, 0)


def test_email_states_the_local_time_and_zone(env):
    row = make(env)
    gen = S.GeneratedReport("x.csv", "text/csv", b"a", 1, 1)
    spec = {"dataset": "licenses"}
    subject, text, _ = S.build_email(row, spec, gen, tenant_name="Acme", now=datetime(2026, 10, 15, 21, 0),
                                     trigger="scheduled", actor=None, tz_name="Asia/Karachi")
    assert "2026-10-16 02:00 Asia/Karachi" in text and subject.endswith("2026-10-16")


def test_time_zone_endpoint_admin_only_and_audited(env):
    got = R.get_time_zone(db=env.db, current_user=env.viewer)
    assert got == {"time_zone": "Asia/Karachi", "default": "Asia/Karachi", "can_edit": False}
    with pytest.raises(HTTPException) as e:
        R.set_time_zone(R.TimeZoneBody(time_zone="Europe/London"), db=env.db, current_user=env.viewer)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        R.set_time_zone(R.TimeZoneBody(time_zone="Mars/Base"), db=env.db, current_user=env.admin)
    assert e.value.status_code == 400
    assert R.set_time_zone(R.TimeZoneBody(time_zone="Europe/London"), db=env.db,
                           current_user=env.admin) == {"time_zone": "Europe/London"}
    assert R.get_time_zone(db=env.db, current_user=env.admin)["time_zone"] == "Europe/London"
    assert R.list_schedules(db=env.db, current_user=env.admin)["time_zone"] == "Europe/London"
    assert env.db.query(m.AuditLog).count() == 1
