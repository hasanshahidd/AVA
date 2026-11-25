"""Regression: adding a mailbox used to INSERT before the required `name` was set, so every
create failed on a NOT NULL constraint (the owner could not add the Gmail mailbox)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-mailbox")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDEmailAccount
from grc.modules.helpdesk_native import mail


def test_create_mailbox_sets_name_before_insert(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    HDEmailAccount.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    monkeypatch.setattr(mail, "tenant_id", lambda _db: 1)
    monkeypatch.setattr(mail, "hd_audit", lambda *a, **k: None)
    body = mail.EmailAccountBody(name="Help Desk", email_id="hd@example.com",
                                 smtp_host="smtp.example.com", smtp_port=587)
    mail.create_account(body, request=None, db=db, actor="admin@example.com", _=True)
    acc = db.query(HDEmailAccount).one()
    assert (acc.name, acc.email_id, acc.tenant_id) == ("Help Desk", "hd@example.com", 1)
