"""r14 G3: files attached in the reply / note composer go with the reply (linked to it, named in it); another
ticket's file is never linked."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-reply-files")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDAttachment, HDCommunication, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus
from grc.modules.helpdesk_native import tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDTicketComment, HDTicketActivity, HDCommunication, HDAttachment):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicket(tenant_id=1, subject="VPN", process="incident"), HDTicket(tenant_id=1, subject="Other", process="incident")])
    s.commit()
    s.add_all([HDAttachment(tenant_id=1, ticket_id=1, filename="log<1>.txt", storage_key="a", content_type="text/plain", size_bytes=3),
               HDAttachment(tenant_id=1, ticket_id=2, filename="secret.pdf", storage_key="b", content_type="application/pdf", size_bytes=3)])
    s.commit()
    for name in ("hd_audit", "_emit", "_notify", "_watchers", "_chat_reply"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    yield s
    s.close()


def test_public_reply_links_its_files_and_names_them(db):
    assert tickets.reply(db, 1, "1", {"content": "<p>See attached</p>", "attachments": [1, 2]}, sender="a@x")["ok"]
    comm = db.query(HDCommunication).one()
    assert "Attached:</strong> log&lt;1&gt;.txt</p>" in comm.content and "secret.pdf" not in comm.content
    assert db.get(HDAttachment, 1).reply_id == comm.id
    assert db.get(HDAttachment, 2).reply_id is None, "another ticket's file is never linked"


def test_internal_note_names_its_files(db):
    assert tickets.reply(db, 1, "1", {"content": "<p>Logs</p>", "internal": True, "attachments": ["1"]}, sender="a@x")["ok"]
    assert "log&lt;1&gt;.txt" in db.query(HDTicketComment).one().content


def test_reply_without_files_is_unchanged(db):
    tickets.reply(db, 1, "1", {"content": "plain"}, sender="a@x")
    assert db.query(HDCommunication).one().content == "plain"
