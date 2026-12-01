"""Help Desk night-e: release management (lite) — create/update with validation,
add/remove changes (one release per change, changes only, tenant-scoped), readiness
gating In progress / Deployed, the change's release block, calendar rows, audit."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-releases")

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, HDChangeFreeze, HDCIRelationship, HDCIRelationshipType, HDConfigurationItem,
                        HDRelease, HDReleaseChange, HDTicket, HDTicketActivity, HDTicketCI, Tenant)
from grc.modules.helpdesk_native import change_calendar as cc
from grc.modules.helpdesk_native import releases as rel
from grc.modules.helpdesk_native.releases import ReleaseIn

T0 = datetime(2026, 12, 5, 22, 0)
H = timedelta(hours=1)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicket, HDTicketActivity, AuditLog, HDRelease, HDReleaseChange, HDChangeFreeze, HDTicketCI,
              HDConfigurationItem, HDCIRelationshipType, HDCIRelationship):  # the calendar walks the CMDB graph (r18)
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Acme", slug="acme"),
               HDTicket(id=1, tenant_id=1, subject="Patch core DB", process="change", approval_state="approved",
                        planned_start=T0, planned_end=T0 + 2 * H),
               HDTicket(id=2, tenant_id=1, subject="App deploy", process="change", approval_state="pending_approval"),
               HDTicket(id=3, tenant_id=1, subject="Printer", process="incident"),
               HDTicket(id=4, tenant_id=2, subject="Other tenant", process="change", approval_state="approved")])
    s.commit()
    yield s
    s.close()


def _new(db, **kw):
    body = ReleaseIn(**{"name": "December release", "version": "2026.12", "planned_start": T0,
                        "planned_end": T0 + 4 * H, "release_manager": "RM@x", **kw})
    return rel.create(db, 1, body, "admin@x")["release"]["id"]


def test_create_validates_and_audits(db):
    rid = _new(db)
    r = db.get(HDRelease, rid)
    assert (r.status, r.release_manager, r.created_by) == ("planned", "rm@x", "admin@x")
    for bad in ({"name": "  "}, {"release_manager": "bob"}, {"planned_start": T0, "planned_end": T0 - H},
                {"status": "deployed"}):
        with pytest.raises(HTTPException):
            rel.create(db, 1, ReleaseIn(**{"name": "x", **bad}), "admin@x")
    assert [a for (a,) in db.query(AuditLog.action)] == ["release.create"]


def test_add_and_remove_changes(db):
    rid = _new(db)
    other = _new(db, name="Other")
    res = rel.add_changes(db, 1, rid, [1, 2, 3, 4, 99, 1], "admin@x")
    assert res["added"] == ["1", "2"]
    assert {s["name"]: s["error"] for s in res["skipped"]} == {"3": "not a change", "4": "not found", "99": "not found"}
    again = rel.add_changes(db, 1, other, [1], "admin@x")
    assert again["skipped"] == [{"name": "1", "error": f"already in release #{rid}"}]
    assert rel.add_changes(db, 1, rid, [2], "admin@x")["skipped"][0]["error"] == "already in this release"
    d = rel.detail(db, 1, rid)
    assert {c["name"] for c in d["changes"]} == {"1", "2"}
    assert d["available_changes"] == []
    assert any("added to release" in a for (a,) in db.query(HDTicketActivity.action))

    rel.remove_change(db, 1, rid, 2, "admin@x")
    assert [c["name"] for c in rel.detail(db, 1, rid)["available_changes"]] == ["2"]
    with pytest.raises(HTTPException):
        rel.remove_change(db, 1, rid, 2, "admin@x")
    with pytest.raises(HTTPException):
        rel.detail(db, 2, rid)  # other tenant can't see it


def test_readiness_gates_deploy(db):
    rid = _new(db)
    upd = lambda **kw: rel.update(db, 1, rid, ReleaseIn(name="December release", **kw), "admin@x")  # noqa: E731
    with pytest.raises(HTTPException) as e:
        upd(status="in_progress")
    assert "no changes" in e.value.detail
    rel.add_changes(db, 1, rid, [1, 2], "admin@x")
    assert rel.readiness(rel._changes(db, 1, rid)) == {"ready": False, "blocking": ["2"], "total": 2}
    with pytest.raises(HTTPException) as e:
        upd(status="deployed")
    assert "#2 not approved or scheduled" in e.value.detail

    db.get(HDTicket, 2).approval_state = "scheduled"
    db.commit()
    upd(status="in_progress")
    db.get(HDTicket, 1).approval_state = "in_progress"  # changes move on while deploying
    db.commit()
    upd(status="deployed")
    assert db.get(HDRelease, rid).status == "deployed"
    assert upd(status="rolled_back")["release"]["status"] == "rolled_back"


def test_change_block_and_calendar(db):
    rid = _new(db)
    rel.add_changes(db, 1, rid, [1], "admin@x")
    block = rel.for_change(db, 1, db.get(HDTicket, 1))
    assert block["id"] == rid and block["readiness"]["ready"] is True
    assert rel.for_change(db, 1, db.get(HDTicket, 2)) is None
    assert rel.for_change(db, 1, db.get(HDTicket, 3)) is None
    cal = cc.calendar(db, 1, T0 - 24 * H, T0 + 24 * H)
    assert [(r["id"], r["version"]) for r in cal["releases"]] == [(rid, "2026.12")]
    assert cc.calendar(db, 1, T0 + 24 * H, T0 + 48 * H)["releases"] == []
