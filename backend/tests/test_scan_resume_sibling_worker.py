"""Start-up scan resume with several uvicorn workers (Docker runs --workers 2).

Every worker runs resume_inflight_scans when its own start-up ends, which can be minutes after a sibling began serving. A scan job that
sibling started meanwhile is live, so the late worker must leave it alone; a job left over from before the restart is still failed.
"""
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.db as grc_db
from grc.models import PentestScanJob
from grc.modules.pentest import service


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    PentestScanJob.__table__.create(eng, checkfirst=True)
    s = sessionmaker(bind=eng)()
    monkeypatch.setattr(s, "close", lambda: None)
    monkeypatch.setattr(grc_db, "open_tenant_session", lambda slug: s)
    yield s
    object.__getattribute__(s, "__class__").close(s)


def _job(db, created_at, mcp="hexstrike"):
    job = PentestScanJob(tenant_id=1, asset_id=3, lane="linux", find_mcp=mcp, target="10.0.0.3",
                         status="running", created_at=created_at)
    db.add(job)
    db.commit()
    return job


def test_a_job_a_live_sibling_started_after_this_worker_booted_is_left_running(db):
    sibling = _job(db, grc_db.PROCESS_STARTED_AT + timedelta(minutes=2))
    left_over = _job(db, grc_db.PROCESS_STARTED_AT - timedelta(minutes=5))

    handled = service.resume_inflight_scans("t")

    db.refresh(sibling)
    db.refresh(left_over)
    assert handled == 1
    assert sibling.status == "running" and sibling.error is None
    assert left_over.status == "failed" and "backend restart" in left_over.error


def test_made_after_this_process_started():
    assert grc_db.made_after_this_process_started(grc_db.PROCESS_STARTED_AT) is True
    assert grc_db.made_after_this_process_started(grc_db.PROCESS_STARTED_AT - timedelta(seconds=1)) is False
    assert grc_db.made_after_this_process_started(None) is False
