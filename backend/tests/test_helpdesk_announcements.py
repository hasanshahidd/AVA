"""r15: portal announcements — admin CRUD, the active window, the audience, dismissal per user, RBAC and
tenant isolation."""
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SESSION_SECRET", "test-hd-announcements")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import GRCUser, HDAnnouncement, HDAnnouncementDismissal, HDDepartment
from grc.modules.helpdesk_native import announcements as ann
from grc.modules.helpdesk_native import common, itsm_seed
from grc.modules.helpdesk_native import router as hd_router

NOW = datetime.utcnow()


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDDepartment, HDAnnouncement, HDAnnouncementDismissal):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDDepartment(id=1, tenant_id=1, name="Finance", code="FIN"),
               HDDepartment(id=2, tenant_id=1, name="HR"),
               HDDepartment(id=9, tenant_id=2, name="Other tenant")])
    s.add_all([GRCUser(id=1, username="admin", email="admin@bank.com", password_hash="x"),
               GRCUser(id=2, username="fin", email="Fin@bank.com", password_hash="x", department="finance"),
               GRCUser(id=3, username="hr", email="hr@bank.com", password_hash="x", department="HR")])
    s.commit()
    monkeypatch.setattr(ann, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(ann, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _user(db, uid):
    return db.get(GRCUser, uid)


def _new(db, **kw):
    body = {"title": "Email outage", "body": "<p>Mail is down</p>", "severity": "outage",
            "starts_at": NOW - timedelta(hours=1), "ends_at": NOW + timedelta(hours=1), **kw}
    return ann.create_announcement(ann.AnnouncementIn(**body), db=db, user=_user(db, 1), _=True)["id"]


def _seen(db, uid):
    return [a["title"] for a in ann.portal_announcements(db=db, user=_user(db, uid), _=True)["announcements"]]


# ─── CRUD ────────────────────────────────────────────────────────────────────
def test_create_list_update_delete(db):
    aid = _new(db)
    rows = ann.list_announcements(db=db, _=True)["announcements"]
    assert rows[0]["title"] == "Email outage" and rows[0]["state"] == "active" and rows[0]["audience"] == "Everyone"
    assert rows[0]["starts_at"].endswith("Z")
    ann.update_announcement(aid, ann.AnnouncementIn(title="Email back soon", severity="warning",
                                                    starts_at=NOW, ends_at=NOW + timedelta(days=1), department_id=2),
                            db=db, user=_user(db, 1), _=True)
    row = ann.list_announcements(db=db, _=True)["announcements"][0]
    assert (row["title"], row["severity"], row["audience"], row["body"]) == ("Email back soon", "warning", "HR", "")
    ann.delete_announcement(aid, db=db, user=_user(db, 1), _=True)
    assert ann.list_announcements(db=db, _=True)["announcements"] == []


def test_the_body_is_sanitized(db):
    _new(db, body='<p onclick="x()">Hi<script>alert(1)</script></p>')
    body = ann.list_announcements(db=db, _=True)["announcements"][0]["body"]
    assert "script" not in body and "onclick" not in body and "Hi" in body


@pytest.mark.parametrize("bad, msg", [
    ({"title": "   "}, "title"),
    ({"ends_at": NOW - timedelta(hours=2)}, "end time"),
    ({"department_id": 9}, "department"),  # another tenant's department
    ({"body": "x" * 2001}, "2000"),
])
def test_bad_input_is_refused(db, bad, msg):
    with pytest.raises(HTTPException) as e:
        _new(db, **bad)
    assert e.value.status_code == 400 and msg in e.value.detail


def test_unknown_severity_is_refused():
    with pytest.raises(Exception):
        ann.AnnouncementIn(title="x", severity="critical", starts_at=NOW, ends_at=NOW + timedelta(hours=1))


def test_aware_times_are_stored_as_utc(db):
    pk = timezone(timedelta(hours=5))
    _new(db, starts_at=datetime(2030, 1, 1, 10, tzinfo=pk), ends_at=datetime(2030, 1, 1, 12, tzinfo=pk))
    row = ann.list_announcements(db=db, _=True)["announcements"][0]
    assert row["starts_at"] == "2030-01-01T05:00:00Z" and row["state"] == "scheduled"


def test_another_tenants_announcement_is_not_found(db):
    db.add(HDAnnouncement(id=50, tenant_id=2, title="theirs", severity="info", starts_at=NOW - timedelta(hours=1),
                          ends_at=NOW + timedelta(hours=1)))
    db.commit()
    assert ann.list_announcements(db=db, _=True)["announcements"] == []
    assert _seen(db, 2) == []
    for call in (lambda: ann.delete_announcement(50, db=db, user=_user(db, 1), _=True),
                 lambda: ann.dismiss_announcement(50, db=db, user=_user(db, 2), _=True)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404


# ─── active window + audience ────────────────────────────────────────────────
def test_only_announcements_inside_their_window_show(db):
    _new(db, title="now")
    _new(db, title="later", starts_at=NOW + timedelta(hours=1), ends_at=NOW + timedelta(hours=2))
    _new(db, title="over", starts_at=NOW - timedelta(hours=3), ends_at=NOW - timedelta(minutes=1))
    assert _seen(db, 2) == ["now"]
    states = {r["title"]: r["state"] for r in ann.list_announcements(db=db, _=True)["announcements"]}
    assert states == {"now": "active", "later": "scheduled", "over": "ended"}


def test_department_audience(db):
    _new(db, title="all")
    _new(db, title="finance only", department_id=1)
    _new(db, title="hr only", department_id=2)
    assert sorted(_seen(db, 2)) == ["all", "finance only"]  # profile "finance" matches the name, any case
    assert sorted(_seen(db, 3)) == ["all", "hr only"]
    assert _seen(db, 1) == ["all"]  # no department on the profile: everyone-announcements only


def test_department_code_matches_too(db):
    db.get(GRCUser, 3).department = "fin"
    db.commit()
    _new(db, title="finance only", department_id=1)
    assert _seen(db, 3) == ["finance only"]


def test_outage_comes_first(db):
    _new(db, title="info", severity="info")
    _new(db, title="outage", severity="outage")
    _new(db, title="warning", severity="warning")
    assert _seen(db, 2) == ["outage", "warning", "info"]


def test_dismissal_is_per_user_and_idempotent(db):
    aid = _new(db)
    ann.dismiss_announcement(aid, db=db, user=_user(db, 2), _=True)
    ann.dismiss_announcement(aid, db=db, user=_user(db, 2), _=True)
    assert _seen(db, 2) == []
    assert _seen(db, 3) == ["Email outage"]
    assert db.query(HDAnnouncementDismissal).count() == 1


# ─── RBAC + boot heal ────────────────────────────────────────────────────────
def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_requester_cannot_write_announcements():
    for path, method in (("/helpdesk/announcements", "POST"), ("/helpdesk/announcements/{aid}", "PUT"),
                         ("/helpdesk/announcements/{aid}", "DELETE")):
        deps = _deps(path, method)
        assert common.require_settings_manage in deps and common.require_requester not in deps
    assert common.require_settings_view in _deps("/helpdesk/announcements", "GET")
    assert common.require_requester in _deps("/helpdesk/portal/announcements", "GET")
    assert common.require_requester in _deps("/helpdesk/portal/announcements/{aid}/dismiss", "POST")


def test_boot_heal_creates_the_tables():
    names = {m.__tablename__ for m in itsm_seed._ITSM_MODELS}
    assert {"grc_hd_announcement", "grc_hd_announcement_dismissal"} <= names
