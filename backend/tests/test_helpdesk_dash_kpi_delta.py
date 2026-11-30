"""Help Desk dashboard KPI change chips (r8-dashpolish): every window length (7 / 30 / 90 days)
compares with the same number of days right before it; a rate's change is in percentage points;
no previous data means no delta (the chip is hidden), never a fake 0% or "new"."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-dash-kpi-delta")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, HDTicket, HDTicketStatus, Tenant
from grc.modules.helpdesk_native import dashboard

_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_itsm_", "wf_")
NOW = datetime.utcnow()
TODAY = NOW.date()
H = timedelta(hours=1)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.add(HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved"))
    s.flush()
    s.st = s.query(HDTicketStatus).first()
    yield s
    s.close()


def resolved(db, days_ago, met, res_hours=2.0):
    """A resolved ticket created `days_ago` days back; met = resolved before its due time."""
    c = NOW - timedelta(days=days_ago, hours=1)
    db.add(HDTicket(tenant_id=1, subject="s", created_at=c, updated_at=c, status_id=db.st.id,
                    status_category="Resolved", first_responded_on=c + H, response_by=c + 2 * H,
                    resolution_date=c + res_hours * H,
                    resolution_by=c + (res_hours + 1 if met else res_hours - 1) * H))


def cards(db, days):
    nd = dashboard.NativeDashboard(db, 1, (TODAY - timedelta(days=days - 1)).isoformat(), TODAY.isoformat())
    return {c["title"]: c for c in nd.number_cards()}


@pytest.mark.parametrize("days", [7, 30, 90])
def test_previous_window_with_data_gives_a_real_change(db, days):
    # current window: 2 met + 2 breached (50%); the window just before it: 1 met + 3 breached (25%)
    for met in (True, True, False, False):
        resolved(db, 1, met, res_hours=4)
    for met in (True, False, False, False):
        resolved(db, days + 1, met, res_hours=2)
    db.flush()
    c = cards(db, days)
    assert c["Tickets"]["delta"] == 0                      # 4 vs 4 created
    assert c["% SLA Fulfilled"]["value"] == 50
    assert c["% SLA Fulfilled"]["delta"] == 25.0           # 50% - 25%, in points
    assert c["% SLA Fulfilled"]["deltaSuffix"].strip() == "pts"
    assert c["Avg. Resolution"]["delta"] == round(2 / 24, 4)  # 4h vs 2h, in days (to the minute)
    assert c["Avg. Resolution"]["previous"] == round(2 / 24, 4)  # the baseline the chip names
    assert c["% SLA Fulfilled"]["previous"] == 25.0
    assert c["% SLA Fulfilled"]["deltaCaption"] == f"vs prev. {days} days"


@pytest.mark.parametrize("days", [7, 90])
def test_no_previous_data_means_no_delta(db, days):
    for met in (True, False):
        resolved(db, 1, met)
    resolved(db, days * 3, True)  # far outside both windows
    db.flush()
    c = cards(db, days)
    for title in ("Tickets", "% SLA Fulfilled", "Avg. First Response", "Avg. Resolution"):
        assert c[title]["delta"] is None, title
        assert "deltaCaption" not in c[title]


def test_ticket_change_is_relative_percent(db):
    for _ in range(3):
        resolved(db, 1, True)
    resolved(db, 8, True)
    db.flush()
    c = cards(db, 7)
    assert c["Tickets"]["delta"] == 200 and c["Tickets"]["deltaSuffix"] == "%"  # 3 vs 1
