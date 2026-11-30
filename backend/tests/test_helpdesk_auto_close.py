"""Help Desk gaps sweep: auto-close of inactive tickets (Settings → General, run by the
5-minute beat sweep), its settings validation, and the audited email-settings save."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-auto-close")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDCommunication, HDSettings, HDTicket, HDTicketActivity, HDTicketStatus, Tenant,
)
from grc.modules.helpdesk_native import settings, tickets

D = timedelta(days=1)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, HDTicketStatus, HDTicket, HDTicketActivity, HDCommunication, HDSettings, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.add_all([
        HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open", enabled=True),
        HDTicketStatus(id=2, tenant_id=1, label_agent="Resolved", category="Resolved", enabled=True),
        HDTicketStatus(id=3, tenant_id=1, label_agent="Closed", category="Resolved", enabled=True),
        HDTicketStatus(id=9, tenant_id=2, label_agent="Resolved", category="Resolved", enabled=True),
    ])
    s.commit()
    from grc.services import itsm_service
    monkeypatch.setattr(itsm_service, "reflect_native_ticket_status", lambda *a, **k: None)
    yield s
    s.close()


def _settings(db, **kw):
    row = HDSettings(tenant_id=1, auto_close_tickets=True, auto_close_after_days=7, auto_close_status_id=2,
                     enable_email_ticket_feedback=False, default_agent_status_id=None)
    for k, v in kw.items():
        setattr(row, k, v)
    db.add(row)
    db.commit()
    return row


def _ticket(db, *, created_days, resolved_days=None, last_msg_days=None, tenant_id=1, status_id=2):
    now = datetime.utcnow()
    t = HDTicket(tenant_id=tenant_id, subject="VPN", status_id=status_id, status_category="Resolved",
                 created_at=now - created_days * D,
                 resolution_date=None if resolved_days is None else now - resolved_days * D)
    db.add(t)
    db.flush()
    if last_msg_days is not None:
        db.add(HDCommunication(tenant_id=tenant_id, reference_ticket_id=t.id, sent_or_received="Sent",
                               content="done", communication_date=now - last_msg_days * D))
    db.commit()
    return t


def test_auto_close_off_closes_nothing(db):
    _settings(db, auto_close_tickets=False)
    t = _ticket(db, created_days=30, resolved_days=20, last_msg_days=20)
    assert tickets.close_tickets_after_n_days(db, 1) == {"closed": 0}
    assert db.get(HDTicket, t.id).status_id == 2


def test_auto_close_closes_only_inactive_resolved_tickets(db):
    _settings(db)
    stale = _ticket(db, created_days=30, resolved_days=10, last_msg_days=10)
    recent_msg = _ticket(db, created_days=30, resolved_days=10, last_msg_days=2)
    fresh_resolve = _ticket(db, created_days=30, resolved_days=3)        # no messages, resolved 3 days ago
    no_msgs_old = _ticket(db, created_days=30, resolved_days=10)         # no messages at all, still closes
    still_open = _ticket(db, created_days=30, last_msg_days=10, status_id=1)
    other_tenant = _ticket(db, created_days=30, resolved_days=10, last_msg_days=10, tenant_id=2, status_id=9)

    assert tickets.close_tickets_after_n_days(db, 1) == {"closed": 2}
    status = {t.id: db.get(HDTicket, t.id).status_id
              for t in (stale, recent_msg, fresh_resolve, no_msgs_old, still_open, other_tenant)}
    assert status == {stale.id: 3, recent_msg.id: 2, fresh_resolve.id: 2, no_msgs_old.id: 3,
                      still_open.id: 1, other_tenant.id: 9}
    acts = [a.action for a in db.query(HDTicketActivity).filter(HDTicketActivity.ticket_id == stale.id)]
    assert "automatically closed the ticket after 7 days of inactivity" in acts


def test_validate_requires_a_status_of_this_tenant(db):
    row = _settings(db, auto_close_status_id=None)
    with pytest.raises(HTTPException) as e:
        settings._validate(db, 1, row)
    assert "status auto-close" in e.value.detail
    row.auto_close_status_id = 9  # another tenant's status
    with pytest.raises(HTTPException):
        settings._validate(db, 1, row)
    row.auto_close_status_id = 2
    row.ticket_reopen_status_id = 9
    with pytest.raises(HTTPException):
        settings._validate(db, 1, row)
    row.ticket_reopen_status_id = 1
    settings._validate(db, 1, row)  # valid now


def test_email_settings_save_is_audited_by_field_name_only(db):
    _settings(db, auto_close_tickets=False)
    body = settings.EmailSettingsBody(send_acknowledgement_email=True, acknowledgement_email_content="Hi {{ subject }}",
                                      instantly_send_email=True)
    assert settings.update_email_settings(body, db=db, user=SimpleNamespace(email="admin@x"), _=True) == {"ok": True}
    log = db.query(AuditLog).one()
    text = str(log.changes)
    assert "acknowledgement_email_content" in text and "Hi {{" not in text
    assert "instantly_send_email" not in text  # no longer a setting: nothing reads it
    assert "instantly_send_email" not in settings.get_email_settings(db=db, _=True)["flags"]


def test_settings_nothing_reads_can_no_longer_be_saved(db):
    """Sweep: Frappe-era settings no engine code reads are not writable (saving them did nothing)."""
    row = _settings(db)
    body = settings.SettingsBody(enable_comment_reactions=True, brand_logo="x.png", persona_captured=True,
                                 auto_close_after_days=3)
    assert settings.update_settings(body, db=db, user=SimpleNamespace(email="admin@x"), _=True) == {"ok": True}
    db.refresh(row)
    assert row.auto_close_after_days == 3 and not row.enable_comment_reactions and not row.brand_logo
    assert "brand_logo" not in settings.settings_row(row)
    assert not any(getattr(r, "path", "") == "/helpdesk/config" for r in settings.router.routes)
