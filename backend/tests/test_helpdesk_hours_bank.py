"""Contract hours bank: validation, which contract a billable worklog draws from (SLA
resolver order, suppliers skipped), per-period draw-down with and without rollover,
the 80% / 100% alerts (once per period) and tenant scoping."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-hours")

from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, HDTicketWorklog, ITAsset
from grc.models._34_workflow_automation_engine_standalone_config_driven import WorkflowNotification
from grc.models._60_helpdesk_native_models import (
    HDCustomer, HDDepartment, HDServiceLevelAgreement, HDServiceLevelPriority, HDTicket,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.contracts import hours as H
from grc.modules.contracts import service as S
from grc.modules.contracts.models import Contract, ContractAsset
from grc.modules.helpdesk_native import worklogs
from grc.modules.helpdesk_native.worklogs import WorklogBody

TID = 1
NOW = datetime(2026, 11, 25, 12, 0, 0)


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        GRCUser.__table__, ITAsset.__table__, HDCustomer.__table__, HDDepartment.__table__,
        HDServiceLevelAgreement.__table__, HDServiceLevelPriority.__table__, HDTicket.__table__,
        HDConfigurationItem.__table__, WorkflowNotification.__table__, Contract.__table__,
        ContractAsset.__table__, HDTicketWorklog.__table__,
    ])
    monkeypatch.setattr(S, "_now", lambda: NOW)
    monkeypatch.setattr(worklogs, "hd_audit", lambda *a, **k: None)
    s = sessionmaker(bind=engine)()
    s.add_all([GRCUser(id=7, username="owner", email="owner@x.test", is_active=True),
               HDCustomer(id=1, tenant_id=TID, customer_name="Acme"),
               HDCustomer(id=2, tenant_id=2, customer_name="Other tenant")])
    s.commit()
    yield s
    s.close()


def bank(db, **kw):
    d = dict(reference=f"H-{datetime.utcnow().timestamp()}", title="Support hours", kind="customer",
             customer_id=1, start_date="2026-01-01", end_date="2027-12-31", hours_total=10,
             hours_period="monthly", owner_user_id=7)
    d.update(kw)
    return S.create_contract(db, kw.pop("tid", TID), d, user="t@x")


def ticket(db, tid=TID, customer_id=1):
    t = HDTicket(tenant_id=tid, subject="Printer", customer_id=customer_id)
    db.add(t)
    db.commit()
    return t


def log(db, t, minutes, day, billable=True, tid=TID):
    return worklogs.add_worklog(db, tid, t.id, WorklogBody(minutes=minutes, billable=billable, work_date=day), "a@x")


def bells(db):
    return [n.subject for n in db.query(WorkflowNotification).order_by(WorkflowNotification.id)]


# ── validation ──────────────────────────────────────────────────────────────

def test_hours_validation(db):
    with pytest.raises(ValueError, match="supplier"):
        S.create_contract(db, TID, {"reference": "V1", "title": "x", "kind": "supplier", "supplier_name": "V",
                                    "hours_total": 5})
    with pytest.raises(ValueError, match="more than 0"):
        bank(db, hours_total=0)
    with pytest.raises(ValueError, match="hours_period"):
        bank(db, hours_period="weekly")
    with pytest.raises(ValueError, match="number"):
        bank(db, hours_total="lots")
    c = bank(db, hours_period="")
    assert c.hours_period == "one_off"      # a bank without a period is one-off
    S.update_contract(db, TID, c.id, {"hours_total": None})
    assert (c.hours_total, c.hours_period) == (None, None)


# ── draw-down ───────────────────────────────────────────────────────────────

def test_billable_worklog_draws_from_covering_bank_only(db):
    c = bank(db)
    t = ticket(db)
    wid = log(db, t, 60, date(2026, 11, 3))
    nb = log(db, t, 30, date(2026, 11, 3), billable=False)
    rows = {w.id: w.contract_id for w in db.query(HDTicketWorklog)}
    assert rows == {wid: c.id, nb: None}
    loose = ticket(db, customer_id=None)    # not covered -> billable time draws from nothing
    assert db.get(HDTicketWorklog, log(db, loose, 15, date(2026, 11, 3))).contract_id is None


def test_contract_without_bank_or_supplier_is_skipped(db):
    S.create_contract(db, TID, {"reference": "NB", "title": "No bank", "kind": "customer", "customer_id": 1})
    with_bank = bank(db, reference="WB")
    assert H.bank_contract_for_ticket(db, ticket(db)).id == with_bank.id


def test_monthly_periods_without_rollover(db):
    c = bank(db)
    t = ticket(db)
    log(db, t, 300, date(2026, 10, 10))
    log(db, t, 120, date(2026, 11, 2))
    log(db, t, 60, date(2026, 11, 20))
    b = H.bank(db, c)
    cur = b["current"]
    assert (cur["start"], cur["end"]) == ("2026-11-01", "2026-11-30")
    assert (cur["available_minutes"], cur["used_minutes"], cur["remaining_minutes"]) == (600, 180, 420)
    assert cur["carried_in_minutes"] == 0
    assert [h["start"] for h in b["history"][:2]] == ["2026-11-01", "2026-10-01"]
    assert b["history"][1]["used_minutes"] == 300
    assert b["tickets"] == [{"ticket_id": t.id, "subject": "Printer", "minutes": 480, "last_work_date": "2026-11-20"}]


def test_rollover_carries_unused_hours(db):
    c = bank(db, hours_rollover=True, start_date="2026-09-15")
    t = ticket(db)
    log(db, t, 200, date(2026, 9, 20))     # Sep 15 - Oct 14: 600 available, 400 unused
    log(db, t, 900, date(2026, 10, 20))    # Oct 15 - Nov 14: 1000 available, 100 unused
    cur = H.bank(db, c)["current"]          # Nov 15 - Dec 14
    assert (cur["start"], cur["carried_in_minutes"], cur["available_minutes"]) == ("2026-11-15", 100, 700)


def test_one_off_bank_and_early_worklog(db):
    c = bank(db, hours_period="one_off", hours_total=2, start_date="2026-06-01")
    t = ticket(db)
    log(db, t, 30, date(2026, 5, 1))        # dated before the start: counts in the only period
    log(db, t, 120, date(2026, 11, 1))
    b = H.bank(db, c)
    assert len(b["history"]) == 1 and b["current"]["end"] is None
    assert (b["current"]["used_minutes"], b["current"]["remaining_minutes"]) == (150, -30)


def test_month_end_anchor_clamps():
    assert H._add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert H._add_months(date(2026, 1, 31), 2) == date(2026, 3, 31)
    assert H._add_months(date(2026, 11, 30), 14) == date(2028, 1, 30)


# ── alerts ──────────────────────────────────────────────────────────────────

def test_alerts_at_80_and_100_once_per_period(db):
    c = bank(db, reference="ALR")
    t = ticket(db)
    log(db, t, 420, date(2026, 11, 2))     # 70%: nothing
    assert bells(db) == []
    log(db, t, 60, date(2026, 11, 3))      # 80%
    log(db, t, 30, date(2026, 11, 4))      # 85%: already told
    assert bells(db) == ["Contract ALR has used 80% of its pre-paid hours"]
    log(db, t, 120, date(2026, 11, 5))     # 105%
    assert bells(db)[-1] == "Contract ALR has used 100% of its pre-paid hours" and len(bells(db)) == 2
    log(db, t, 30, date(2026, 11, 6))
    assert len(bells(db)) == 2
    assert sorted(db.get(Contract, c.id).hours_alerts_sent) == ["2026-11-01:100", "2026-11-01:80"]


def test_jump_past_both_sends_one_alert(db):
    bank(db, reference="JMP")
    log(db, ticket(db), 700, date(2026, 11, 2))
    assert bells(db) == ["Contract JMP has used 100% of its pre-paid hours"]


def test_no_owner_no_alert_and_new_allowance_resets(db):
    c = bank(db, reference="NOW", owner_user_id=None)
    t = ticket(db)
    log(db, t, 600, date(2026, 11, 2))
    assert bells(db) == []
    S.update_contract(db, TID, c.id, {"accountable_type": "user", "accountable_id": 7, "hours_total": 20})
    log(db, t, 1, date(2026, 11, 2))       # 601 / 1200: under 80%
    assert bells(db) == []
    S.update_contract(db, TID, c.id, {"title": "renamed", "hours_total": 20})   # same allowance: ledger kept
    log(db, t, 400, date(2026, 11, 3))
    assert bells(db) == ["Contract NOW has used 80% of its pre-paid hours"]


# ── tenant scoping ──────────────────────────────────────────────────────────

def test_other_tenant_worklogs_never_count(db):
    c = bank(db)
    other = bank(db, reference="T2", customer_id=2, tid=2)
    log(db, ticket(db), 60, date(2026, 11, 2))
    log(db, ticket(db, tid=2, customer_id=2), 500, date(2026, 11, 2), tid=2)
    assert H.bank(db, c)["current"]["used_minutes"] == 60
    assert H.bank(db, other)["current"]["used_minutes"] == 500
    assert H.references(db, TID, [c.id, other.id]) == {c.id: c.reference}


def test_draws_from_for_the_worklog_panel(db):
    c = bank(db, reference="PNL")
    t = ticket(db)
    log(db, t, 90, date(2026, 11, 2))
    d = H.draws_from(db, t)
    assert (d["reference"], d["used_minutes"], d["remaining_minutes"], d["period"]) == ("PNL", 90, 510, "monthly")
    assert H.draws_from(db, ticket(db, customer_id=None)) is None
