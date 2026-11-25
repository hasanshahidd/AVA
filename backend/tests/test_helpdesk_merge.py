"""Merge (duplicate INTO target: copies conversation + attachments, closes the duplicate,
links both, tenant-scoped, never into itself / an already-merged ticket) and split
(a reply or comment becomes a new linked ticket)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-merge")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    HDAttachment, HDCommunication, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus,
)
from grc.modules.helpdesk_native import merge, tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDCommunication, HDTicketComment, HDTicketActivity, HDAttachment):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", enabled=True, order=1),
               HDTicketStatus(tenant_id=1, label_agent="Closed", category="Resolved", enabled=True, order=9)])
    s.flush()
    s.add_all([
        HDTicket(tenant_id=1, subject="Printer jam", raised_by="req@x", status_id=1, status_category="Open"),  # 1 target
        HDTicket(tenant_id=1, subject="Printer jam again", raised_by="req@x", status_id=1, status_category="Open"),  # 2 dup
        HDTicket(tenant_id=2, subject="Other tenant"),  # 3
    ])
    s.flush()
    s.add_all([
        HDCommunication(tenant_id=1, reference_ticket_id=2, sent_or_received="Received", sender="req@x", content="tray 2"),
        HDTicketComment(tenant_id=1, reference_ticket_id=2, content="check fuser", commented_by="a@x"),
        HDAttachment(tenant_id=1, ticket_id=2, filename="jam.png", storage_key="ab" * 16),
    ])
    s.commit()
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)
    for name in ("_emit", "_watchers", "_notify", "_event", "hd_audit"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(merge, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _acts(db, tkid):
    return [a.action for a in db.query(HDTicketActivity).filter_by(ticket_id=tkid).all()]


def test_merge_copies_closes_and_links(db):
    res = merge.merge_ticket(db, 1, "2", "1", "a@x")
    assert res == {"ok": True, "name": "1", "replies": 1, "notes": 1, "attachments": 1}
    db.expire_all()
    dup, target = db.get(HDTicket, 2), db.get(HDTicket, 1)
    assert (dup.is_merged, dup.merged_with_id, dup.status.label_agent) == (True, 1, "Closed")
    assert (dup.resolution_code, dup.resolution_details) == ("Duplicate", "Merged into #1")
    assert db.query(HDCommunication).filter_by(reference_ticket_id=1).one().content == "tray 2"
    assert db.query(HDTicketComment).filter_by(reference_ticket_id=1).one().content == "check fuser"
    assert db.query(HDAttachment).filter_by(ticket_id=1).one().storage_key == "ab" * 16
    assert "merged into #1" in _acts(db, 2) and "merged #2 into this ticket" in _acts(db, 1)
    assert merge.links_block(db, 1, target)["merged_from"] == [2]
    assert merge.links_block(db, 1, dup)["merged_into"] == 1


@pytest.mark.parametrize("src,target,code", [
    ("1", "1", 400),   # into itself
    ("1", "3", 404),   # target in another tenant
    ("3", "1", 404),   # source in another tenant
    ("1", "99", 404),
])
def test_merge_rejects(db, src, target, code):
    with pytest.raises(HTTPException) as e:
        merge.merge_ticket(db, 1, src, target, "a@x")
    assert e.value.status_code == code
    db.expire_all()
    assert not db.get(HDTicket, 1).is_merged


def test_cannot_merge_twice_or_into_a_merged_ticket(db):
    merge.merge_ticket(db, 1, "2", "1", "a@x")
    with pytest.raises(HTTPException):
        merge.merge_ticket(db, 1, "2", "1", "a@x")
    with pytest.raises(HTTPException):
        merge.merge_ticket(db, 1, "1", "2", "a@x")  # 2 is merged: would make a cycle


def test_split_reply_into_linked_ticket(db, monkeypatch):
    monkeypatch.setattr(tickets.assignment, "auto_assign", lambda *a, **k: None)
    reply_id = db.query(HDCommunication).filter_by(reference_ticket_id=2).one().id
    res = merge.split_ticket(db, 1, "2", "reply", reply_id, "Tray 2 broken", "a@x")
    db.expire_all()
    new = db.get(HDTicket, int(res["name"]))
    assert (new.subject, new.description, new.raised_by, new.ticket_split_from_id) == \
        ("Tray 2 broken", "tray 2", "req@x", 2)
    assert f"split a reply into #{new.id}" in _acts(db, 2)
    assert merge.links_block(db, 1, db.get(HDTicket, 2))["split_into"] == [new.id]


def test_split_only_from_this_tickets_messages(db):
    note_id = db.query(HDTicketComment).filter_by(reference_ticket_id=2).one().id
    with pytest.raises(HTTPException) as e:
        merge.split_ticket(db, 1, "1", "comment", note_id, "x", "a@x")  # note belongs to #2
    assert e.value.status_code == 404
