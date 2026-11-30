"""SLA policy -> holiday list picker (Settings -> SLA list).

The list's inline picker sends a partial PUT; it must change only the holiday list
(not reset Default/Enabled), it must be able to clear the list (null), and it must
not accept another tenant's list.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-sla-holiday-pick")

from datetime import time

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    HDHoliday, HDServiceDay, HDServiceHolidayList, HDServiceLevelAgreement, HDServiceLevelPriority,
    HDSLATarget, HDTicket, HDTicketPriority,
)
from grc.modules.helpdesk_native import sla

T = 1


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketPriority, HDSLATarget, HDServiceHolidayList, HDHoliday,
              HDServiceLevelAgreement, HDServiceLevelPriority, HDServiceDay):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(sla, "tenant_id", lambda _db: T)
    yield s
    s.close()


def _setup(db):
    p = HDTicketPriority(tenant_id=T, name="P2 – High", level="High", code="P2", rank=2)
    mine = HDServiceHolidayList(tenant_id=T, holiday_list_name="Pakistan 2026")
    theirs = HDServiceHolidayList(tenant_id=2, holiday_list_name="Other tenant")
    db.add_all([p, mine, theirs])
    db.commit()
    pol = HDServiceLevelAgreement(tenant_id=T, service_level="Standard", enabled=True, default_sla=True,
                                  apply_sla_for_resolution=True, holiday_list_id=mine.id)
    pol.priorities = [HDServiceLevelPriority(priority_id=p.id, default_priority=True,
                                             response_time=3600.0, resolution_time=14400.0)]
    pol.service_days = [HDServiceDay(workday="Monday", start_time=time(9), end_time=time(17))]
    db.add(pol)
    db.commit()
    return pol, mine, theirs


def _put(db, pol, **fields):
    body = sla.SLAConfigIn(service_level=pol.service_level, **fields)
    return sla.update_sla_ep(str(pol.id), body, db=db, _=True)


def test_partial_put_changes_only_the_holiday_list(db):
    pol, mine, _ = _setup(db)
    _put(db, pol, holiday_list_id=None)
    db.refresh(pol)
    assert pol.holiday_list_id is None, "picking 'No holiday list' clears it"
    assert pol.default_sla is True and pol.enabled is True, "a partial edit keeps Default and Enabled"
    assert len(pol.priorities) == 1 and len(pol.service_days) == 1
    _put(db, pol, holiday_list_id=mine.id)
    db.refresh(pol)
    assert pol.holiday_list_id == mine.id


def test_put_without_holiday_list_keeps_it(db):
    pol, mine, _ = _setup(db)
    _put(db, pol, description="Office hours")
    db.refresh(pol)
    assert pol.holiday_list_id == mine.id


def test_other_tenants_holiday_list_is_refused(db):
    pol, mine, theirs = _setup(db)
    with pytest.raises(HTTPException) as e:
        _put(db, pol, holiday_list_id=theirs.id)
    assert e.value.status_code == 400
    assert "holiday list" in e.value.detail
    db.rollback()
    db.refresh(pol)
    assert pol.holiday_list_id == mine.id


def test_new_policy_with_another_tenants_list_is_refused(db):
    _, _, theirs = _setup(db)
    p = db.query(HDTicketPriority).first()
    with pytest.raises(HTTPException) as e:
        sla.create_sla(db, T, {"service_level": "Night", "holiday_list_id": theirs.id, "apply_sla_for_resolution": True,
                               "priorities": [{"priority_id": p.id, "default_priority": True, "response_time": 60, "resolution_time": 120}]})
    assert e.value.status_code == 400
    assert db.query(HDServiceLevelAgreement).count() == 1


def test_edit_does_not_recheck_an_unchanged_holiday_list(db):
    pol, _, theirs = _setup(db)
    pol.holiday_list_id = theirs.id  # a stale id from before the check existed
    db.commit()
    _put(db, pol, enabled=False)  # an unrelated edit still saves
    db.refresh(pol)
    assert pol.enabled is False
