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


# ─── qa5: a composer upload stays off the ticket until the reply / note that carries it is sent ──
def test_draft_upload_is_not_listed_until_sent_and_only_its_uploader_can_send_it(db, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from grc.modules.helpdesk_native import attachments as att
    t = db.get(HDTicket, 1)
    monkeypatch.setattr(att, "tenant_id", lambda db: 1)
    monkeypatch.setattr(att, "_gate_ticket", lambda db, tid, user, name, write: t)

    async def fake_write(tid, file):
        return "c" * 32, 5, file.filename
    monkeypatch.setattr(att, "write_upload", fake_write)
    me = SimpleNamespace(email="a@x")
    up = asyncio.run(att.upload_attachment("1", file=SimpleNamespace(filename="draft.txt", content_type="text/plain"),
                                           reply_id=None, draft=True, db=db, user=me))
    fid = up["attachment"]["id"]
    listed = lambda: [a["filename"] for a in att.list_attachments("1", db=db, user=me)["attachments"]]
    assert "draft.txt" not in listed(), "a draft's file is not on the ticket yet"
    assert tickets.reply(db, 1, "2", {"content": "<p>x</p>", "attachments": [fid]}, sender="b@x")["ok"]
    assert db.get(HDAttachment, fid).ticket_id is None, "someone else's draft file is never claimed"
    assert tickets.reply(db, 1, "1", {"content": "<p>Here</p>", "attachments": [fid]}, sender="A@x")["ok"]
    assert db.get(HDAttachment, fid).ticket_id == 1 and "draft.txt" in listed(), "sent: now on the ticket"
