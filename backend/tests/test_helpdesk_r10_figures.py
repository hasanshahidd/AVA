"""QA r10 (dashboards / reports): one duration definition everywhere, change chips name their
baseline, contract days left is one calculation, exports carry no float noise or raw codes."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r10-figures")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, HDTicket, HDTicketStatus, Tenant
from grc.modules.contracts.service import days_left
from grc.modules.helpdesk_native import dashboard, std_reports, tat

_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_itsm_", "wf_")
NOW = datetime.utcnow()
TODAY = NOW.date()
AGENT = "agent@x.io"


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


def quick_tickets(db, minutes=(3, 3, 3, 2)):
    """Tickets created an hour ago, answered after 1 minute, resolved `m` minutes after creation."""
    c = NOW - timedelta(hours=1)
    for m in minutes:
        db.add(HDTicket(tenant_id=1, subject="s", created_at=c, updated_at=c, status_id=db.st.id,
                        status_category="Resolved", assigned_agent=AGENT,
                        first_responded_on=c + timedelta(minutes=1), resolution_date=c + timedelta(minutes=m)))
    db.flush()
    return db.query(HDTicket).all()


def test_short_resolution_is_the_same_minutes_on_every_widget(db):
    # QA r10 #3: #288 raised 05:12, resolved 05:15 showed "0m" on My / Agent performance, 2m on TAT
    rows = quick_tickets(db)
    win = ((TODAY - timedelta(days=6)).isoformat(), TODAY.isoformat())
    tat_h = tat.figures(rows)["avg_resolution_hours"]
    kpi_h = dashboard.analytics(db, 1, *win)["avg_resolution_days"] * 24
    agent_h = dashboard.agent_performance(db, 1, *win)["agents"][0]["avg_resolution_days"] * 24
    card = {c["title"]: c for c in dashboard.NativeDashboard(db, 1, *win, agent=AGENT).number_cards()}
    mine_h = card["Avg. Resolution"]["value"] * 24
    for h in (kpi_h, agent_h, mine_h, tat_h):
        assert round(h * 60) == 3, h  # 2.75 minutes: never "0m"
    assert round(card["Avg. First Response"]["value"] * 60) == 1


def test_sla_card_value_matches_the_kpi_strip_to_one_place(db):
    c = NOW - timedelta(hours=1)
    for met in (True, False, False):
        db.add(HDTicket(tenant_id=1, subject="s", created_at=c, updated_at=c, status_id=db.st.id,
                        status_category="Resolved", resolution_date=c + timedelta(hours=2),
                        resolution_by=c + timedelta(hours=3 if met else 1)))
    db.flush()
    win = ((TODAY - timedelta(days=6)).isoformat(), TODAY.isoformat())
    card = {c["title"]: c for c in dashboard.NativeDashboard(db, 1, *win).number_cards()}
    assert card["% SLA Fulfilled"]["value"] == dashboard.analytics(db, 1, *win)["sla_fulfilled_pct"] == 33.3
    assert card["% SLA Fulfilled"]["previous"] is None and card["% SLA Fulfilled"]["delta"] is None


def test_contract_days_left_counts_from_the_workspace_today():
    # QA r10 #12: list said 19 (instant maths at 00:45 UTC), CSV 20. Workspace zone is Asia/Karachi
    # by default (UTC+5): at 00:45 UTC on 30 Nov it is 05:45 on 30 Nov there; 30 Nov -> 20 Dec = 20.
    c = SimpleNamespace(tenant_id=None)
    end = datetime(2026, 12, 20)
    assert days_left(c, end, datetime(2026, 11, 30, 0, 45)) == 20
    assert days_left(c, end, datetime(2026, 11, 29, 20, 0)) == 20  # already 30 Nov in Karachi
    assert days_left(c, end, datetime(2026, 11, 29, 18, 0)) == 21  # still 29 Nov there
    assert days_left(c, None, datetime(2026, 11, 30)) is None


def test_report_hours_are_one_decimal_and_codes_are_humanised():
    a = datetime(2026, 11, 25, 15, 29)
    assert std_reports._hours(a, a + timedelta(hours=92.20999999999999)) == 92.2
    assert std_reports._mean([1.04, 1.05, 1.06]) == 1.1
    assert std_reports._human("incident") == "Incident"
    assert std_reports._human("service_request") == "Service request"
    assert std_reports._human("supplier") == "Supplier"
    assert std_reports._human(None) is None


def test_export_cells_drop_float_noise_but_keep_real_precision():
    from grc.routers.reporting_router import _cell_text
    assert _cell_text(92.20999999999999) == 92.21
    assert _cell_text(0.00043) == 0.00043
    assert _cell_text(7) == 7 and _cell_text(True) == "Yes"


def test_help_desk_code_words_are_humanised_in_files_but_names_are_not():
    from grc.routers.reporting_router import _hd_code_cell
    assert _hd_code_cell("incident") == "Incident"
    assert _hd_code_cell("service_request") == "Service request"
    assert _hd_code_cell("confirmed") == "Confirmed"
    for keep in ("agent@x.io", "Open", "P1 – Critical", "30 Nov 2026, 05:46", "printer broken", 3):
        assert _hd_code_cell(keep) == keep
