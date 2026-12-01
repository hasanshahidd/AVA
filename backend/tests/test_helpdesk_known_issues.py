"""r18 known errors on the portal: a KB author publishes a known-error problem with a workaround; the portal feed
shows only published, active known errors with requester-safe fields; it drops off when the problem ends; the
report form's match; permissions and tenant isolation."""
import json
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-hd-known-issues")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDBusinessService, HDTicket
from grc.modules.helpdesk_native import common, itsm_seed
from grc.modules.helpdesk_native import known_issues as ki
from grc.modules.helpdesk_native import router as hd_router


class _U:
    email = "kb.author@bank.com"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDBusinessService, HDTicket):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDBusinessService(id=1, tenant_id=1, code="SVC-1", name="Corporate Email"),
               HDBusinessService(id=2, tenant_id=2, code="SVC-1", name="Their Email")])
    s.commit()
    monkeypatch.setattr(ki, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(ki, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _problem(db, tid=1, **kw):
    t = HDTicket(**{"tenant_id": tid, "process": "problem", "subject": "Outlook cannot connect to mailbox",
                    "known_error": True, "workaround": "<p>Use webmail at mail.bank.com</p>",
                    "root_cause": "INTERNAL: expired cert on cas-02", "symptom": "INTERNAL symptom",
                    "description": "INTERNAL description", "business_service_id": 1, "status_category": "Open", **kw})
    db.add(t)
    db.commit()
    return t


def _publish(db, t):
    return ki.r_publish(t.id, db=db, user=_U(), _=True)


def _feed(db):
    return ki.r_portal_feed(db=db, _=True)["issues"]


def test_publish_puts_it_on_the_portal_with_safe_fields_only(db):
    t = _problem(db)
    st = _publish(db, t)
    assert st["on_portal"] and st["published_by"] == _U.email
    [row] = _feed(db)
    assert set(row) == {"id", "title", "service", "workaround", "updated"}
    assert (row["title"], row["service"]) == ("Outlook cannot connect to mailbox", "Corporate Email")
    assert "webmail" in row["workaround"] and row["updated"].endswith("Z")
    assert "INTERNAL" not in json.dumps(row)


def test_only_published_active_known_errors_show(db):
    shown = _problem(db, subject="Shown")
    _publish(db, shown)
    _problem(db, subject="Never published")
    not_known = _problem(db, subject="Not known")
    _publish(db, not_known)
    not_known.known_error = False  # un-marked after publishing
    for subject, field in (("Resolved", "status_category"), ("Cancelled", "cancelled_on")):
        t = _problem(db, subject=subject)
        _publish(db, t)
        setattr(t, field, "Resolved" if field == "status_category" else datetime.utcnow())
    no_wa = _problem(db, subject="Workaround cleared")
    _publish(db, no_wa)
    no_wa.workaround = "<p> </p>"
    db.add(HDTicket(tenant_id=1, process="incident", subject="An incident", known_error=True, workaround="x",
                    known_issue_published_at=datetime.utcnow()))
    _problem(db, tid=2, subject="Other tenant", known_issue_published_at=datetime.utcnow())
    db.commit()
    assert [r["title"] for r in _feed(db)] == ["Shown"]


def test_it_disappears_when_the_problem_is_resolved(db):
    t = _problem(db)
    _publish(db, t)
    t.status_category = "Resolved"  # Resolved and Closed share the category
    db.commit()
    assert _feed(db) == []
    assert ki.r_state(t.id, db=db, _=True) == {**ki.state(t), "on_portal": False}


@pytest.mark.parametrize("change, msg", [
    ({"known_error": False}, "known error"),
    ({"workaround": None}, "workaround"),
    ({"status_category": "Resolved"}, "resolved"),
])
def test_publish_needs_an_active_known_error_with_a_workaround(db, change, msg):
    t = _problem(db, **{k: v for k, v in change.items() if k != "known_error"})
    if "known_error" in change:
        t.known_error = False
        db.commit()
    with pytest.raises(HTTPException) as e:
        _publish(db, t)
    assert e.value.status_code == 400 and msg in e.value.detail
    assert t.known_issue_published_at is None


def test_unpublish_takes_it_off(db):
    t = _problem(db)
    _publish(db, t)
    st = ki.r_unpublish(t.id, db=db, user=_U(), _=True)
    assert not st["published"] and _feed(db) == []


def test_the_workaround_is_sanitized(db):
    t = _problem(db, workaround='<p onclick="x()">Use webmail<script>alert(1)</script></p>')
    _publish(db, t)
    wa = _feed(db)[0]["workaround"]
    assert "script" not in wa and "onclick" not in wa and "Use webmail" in wa


def test_report_form_match(db):
    _publish(db, _problem(db))
    hits = ki.r_portal_match(ki.MatchBody(text="My Outlook keeps saying it cannot connect"), db=db, _=True)["issues"]
    assert [h["title"] for h in hits] == ["Outlook cannot connect to mailbox"]
    assert ki.r_portal_match(ki.MatchBody(text="printer jam on floor 3"), db=db, _=True)["issues"] == []
    assert ki.r_portal_match(ki.MatchBody(text="  "), db=db, _=True)["issues"] == []


def test_another_tenants_problem_is_not_found(db):
    theirs = _problem(db, tid=2)
    inc = HDTicket(tenant_id=1, process="incident", subject="Incident", known_error=True, workaround="x")
    db.add(inc)
    db.commit()
    for pid in (theirs.id, inc.id):
        for call in (lambda: ki.r_state(pid, db=db, _=True), lambda: _publish(db, db.get(HDTicket, pid)),
                     lambda: ki.r_unpublish(pid, db=db, user=_U(), _=True)):
            with pytest.raises(HTTPException) as e:
                call()
            assert e.value.status_code == 404


def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_route_permissions():
    assert common.require_processes_view in _deps("/helpdesk/problems/{pid}/known-issue", "GET")
    for verb in ("publish", "unpublish"):  # one KB author's approval, as for portal articles
        deps = _deps(f"/helpdesk/problems/{{pid}}/known-issue/{verb}", "POST")
        assert common.require_kb_author in deps and common.require_requester not in deps
    assert common.require_requester in _deps("/helpdesk/portal/known-issues", "GET")
    assert common.require_requester in _deps("/helpdesk/portal/known-issues/match", "POST")


def test_boot_heal_adds_the_columns():
    cols = {c for c, _ in itsm_seed._ALTER_COLUMNS + itsm_seed._TICKET_ITSM_ALTER_COLUMNS}
    assert {"known_issue_published_at", "known_issue_published_by"} <= cols
