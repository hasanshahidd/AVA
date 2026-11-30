"""Per-agent notification preferences (notify_users honours them; locked events keep a
channel; defaults = the old behaviour) and the daily digest (hour, once a day, no-op
without a mailbox)."""
import os
from datetime import date, datetime, timedelta

os.environ.setdefault("SESSION_SECRET", "test-hd-notify-prefs")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDEmailAccount, HDEscalationFiring, HDNotifyPref, HDSettings, HDTicket, Team, WorkflowNotification,
)
from grc.modules.helpdesk_native import mail, notify, notify_prefs


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Team, HDTicket, WorkflowNotification, HDSettings, HDEmailAccount, HDNotifyPref,
              HDEscalationFiring):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    sent = []
    monkeypatch.setattr(mail, "send", lambda db_, tid, to, subject, html, **k: sent.append((sorted(to), subject, html))
                        or {"sent": True})
    monkeypatch.setattr(notify_prefs, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(notify_prefs, "tenant_id", lambda _db: 1)
    s.sent = sent
    yield s
    s.close()


def _user(db, email):
    u = GRCUser(username=email.split("@")[0], email=email)
    db.add(u)
    db.flush()
    return u


def _pref(db, u, **prefs):
    db.add(HDNotifyPref(tenant_id=1, user_id=u.id, prefs=prefs))
    db.flush()


def _bells(db):
    return [n.user_id for n in db.query(WorkflowNotification)]


def _call(db, event, **kw):
    return notify.notify_users(db, 1, subject="s", message="m", event=event, **kw)


def test_defaults_keep_the_old_behaviour(db):
    a = _user(db, "a@x")
    assert _call(db, "assigned", emails=["a@x"])["in_app"] == 1
    assert db.sent[-1][0] == ["a@x"]
    # major incident updates were bell-only before preferences: still bell-only by default
    db.sent.clear()
    assert _call(db, "major_incident", emails=["a@x", "nobody@ext"])["in_app"] == 1
    assert db.sent == []


def test_bell_only_email_only_and_off(db):
    a, b, c = _user(db, "a@x"), _user(db, "b@x"), _user(db, "c@x")
    _pref(db, a, assigned={"bell": True, "email": False})
    _pref(db, b, assigned={"bell": False, "email": True})
    _pref(db, c, assigned={"bell": False, "email": False})
    res = _call(db, "assigned", emails=["a@x", "b@x", "c@x"], user_ids=[c.id])
    assert res["in_app"] == 1 and _bells(db) == [a.id]
    assert db.sent[-1][0] == ["b@x"]


def test_prefs_only_apply_to_their_event_and_external_addresses_get_defaults(db):
    a = _user(db, "a@x")
    _pref(db, a, assigned={"bell": False, "email": False})
    _call(db, "reply", emails=["a@x", "watcher@ext.com"])
    assert _bells(db) == [a.id] and db.sent[-1][0] == ["a@x", "watcher@ext.com"]


def test_opt_in_email_for_major_incident(db):
    a = _user(db, "a@x")
    _pref(db, a, major_incident={"bell": True, "email": True})
    _call(db, "major_incident", emails=["a@x"])
    assert db.sent[-1][0] == ["a@x"]


def test_no_event_means_no_filtering(db):
    a = _user(db, "a@x")
    _pref(db, a, assigned={"bell": False, "email": False})
    assert notify.notify_users(db, 1, subject="s", message="m", emails=["a@x"])["in_app"] == 1


def test_missing_pref_table_falls_back_to_defaults():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    for m in (GRCUser, WorkflowNotification, HDSettings, HDEmailAccount):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(GRCUser(username="a", email="a@x"))
    s.flush()
    assert notify.notify_users(s, 1, subject="s", message="m", emails=["a@x"], event="assigned")["in_app"] == 1


def test_reply_email_to_agent_respects_preference(db):
    a = _user(db, "agent@x")
    db.add(HDSettings(tenant_id=1, enable_reply_email_to_agent=True))
    tk = HDTicket(tenant_id=1, subject="VPN", raised_by="req@x", assigned_agent="agent@x")
    db.add(tk)
    db.flush()
    _pref(db, a, reply={"bell": True, "email": False})
    assert mail.notify_reply_to_agents(db, 1, tk, "hi") == {"sent": False, "reason": "agent_preference"}


def test_api_round_trip_and_locked_events(db):
    u = _user(db, "a@x")
    view = notify_prefs.get_my_notifications(user=u, db=db, _=True)
    keys = {e["key"]: e for e in view["events"]}
    assert set(keys) == set(notify.EVENTS) and keys["approval_requested"]["locked"]
    assert view["mailbox_configured"] is False and view["digest_enabled"] is False

    body = notify_prefs.PrefsBody(prefs={"assigned": {"bell": True, "email": False},
                                         "reply": {"bell": True, "email": True}},  # = default: not stored
                                  digest_enabled=True, digest_hour=9)
    out = notify_prefs.put_my_notifications(body, request=None, user=u, db=db, _=True)
    row = db.query(HDNotifyPref).one()
    assert row.prefs == {"assigned": {"bell": True, "email": False}} and row.digest_hour == 9
    assert {e["key"]: e["email"] for e in out["events"]}["assigned"] is False

    for bad in ({"approval_requested": {"bell": False, "email": False}}, {"bogus": {"bell": True, "email": True}}):
        with pytest.raises(HTTPException) as e:
            notify_prefs.put_my_notifications(notify_prefs.PrefsBody(prefs=bad), request=None, user=u, db=db, _=True)
        assert e.value.status_code == 400
    with pytest.raises(Exception):
        notify_prefs.PrefsBody(digest_hour=24)


# ─── digest ───────────────────────────────────────────────────────────────────
NOW = datetime(2026, 11, 28, 4, 10)  # 09:10 in Asia/Karachi (the default tenant time zone)


def _digest_setup(db, hour=9):
    u = _user(db, "agent@x")
    db.add(HDNotifyPref(tenant_id=1, user_id=u.id, prefs={}, digest_enabled=True, digest_hour=hour))
    open_t = HDTicket(tenant_id=1, subject="Open one", assigned_agent="Agent@x", status_category="Open")
    done_t = HDTicket(tenant_id=1, subject="Done", assigned_agent="agent@x", status_category="Resolved")
    risky = HDTicket(tenant_id=1, subject="Risky", assigned_agent="agent@x", status_category="Open")
    breached = HDTicket(tenant_id=1, subject="Late", assigned_agent="agent@x", status_category="Open",
                        agreement_status="Failed")
    other = HDTicket(tenant_id=1, subject="Not mine", assigned_agent="someone@x", status_category="Open")
    db.add_all([open_t, done_t, risky, breached, other])
    db.flush()
    db.add_all([HDEscalationFiring(tenant_id=1, ticket_id=risky.id, key="warn1:resolution"),
                HDEscalationFiring(tenant_id=1, ticket_id=breached.id, key="breach", created_at=NOW - timedelta(hours=2))])
    db.commit()
    return u


def _mailbox(db):
    db.add(HDEmailAccount(tenant_id=1, name="hd", enable_outgoing=True, smtp_host="smtp.x"))
    db.commit()


def test_build_digest_sections(db):
    _digest_setup(db)
    d = notify_prefs.build_digest(db, 1, "agent@x", NOW)
    assert d["open"]["count"] == 3 and d["at_risk"]["count"] == 1 and d["breached"]["count"] == 1
    assert d["at_risk"]["tickets"][0]["subject"] == "Risky" and d["breached"]["tickets"][0]["subject"] == "Late"
    html = notify_prefs.render_digest(d)
    assert "Risky" in html and "My notifications" in html


def test_digest_noop_without_mailbox(db):
    _digest_setup(db)
    assert notify_prefs.run_digests(db, NOW) == 0 and db.sent == []


def test_digest_sends_once_in_its_hour(db):
    _digest_setup(db)
    _mailbox(db)
    assert notify_prefs.run_digests(db, NOW - timedelta(hours=1)) == 0  # 08:10 local: not yet
    assert notify_prefs.run_digests(db, NOW) == 1
    (to, subject, html), = db.sent
    assert to == ["agent@x"] and "3 open, 1 at risk, 1 breached" in subject
    assert db.query(HDNotifyPref).one().digest_last_sent_on == date(2026, 11, 28)
    assert notify_prefs.run_digests(db, NOW + timedelta(minutes=30)) == 0  # same day: once only
    assert notify_prefs.run_digests(db, NOW + timedelta(days=1)) == 1


def test_digest_skips_quiet_day_and_email_switched_off(db):
    u = _user(db, "idle@x")
    db.add(HDNotifyPref(tenant_id=1, user_id=u.id, prefs={}, digest_enabled=True, digest_hour=9))
    _mailbox(db)
    assert notify_prefs.run_digests(db, NOW) == 0 and db.sent == []
    db.add(HDSettings(tenant_id=1, skip_email_workflow=True))
    db.commit()
    _digest_setup(db)
    assert notify_prefs.run_digests(db, NOW) == 0
