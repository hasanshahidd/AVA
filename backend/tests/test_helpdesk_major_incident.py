"""Major incident: declare, link children, broadcast update (reply fan-out emails
only AFTER the commit, agents belled), cascade resolve with partial refusal."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-major")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDCommunication, HDSettings, HDTicket, HDTicketActivity, HDTicketComment,
    HDTicketStatus, WorkflowNotification,
)
from grc.modules.helpdesk_native import major_incident as mi
from grc.modules.helpdesk_native import tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDTicketStatus, HDTicket, HDTicketComment, HDTicketActivity, HDCommunication,
              WorkflowNotification, HDSettings, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([GRCUser(username="lead", email="lead@x"), GRCUser(username="a1", email="a1@x"),
               GRCUser(username="a2", email="a2@x")])
    s.add(HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved", process="shared",
                         enabled=True, order=5))
    s.add_all([
        HDTicket(tenant_id=1, subject="Core switch down", process="incident", assigned_agent="lead@x"),  # 1
        HDTicket(tenant_id=1, subject="No email", process="incident", assigned_agent="a1@x",
                 raised_by="u1@x"),                                                                  # 2
        HDTicket(tenant_id=1, subject="No VPN", process="incident", assigned_agent="a2@x",
                 raised_by="u2@x"),                                                                  # 3
        HDTicket(tenant_id=1, subject="Laptop", process="service_request"),                          # 4
        HDTicket(tenant_id=2, subject="Other tenant", process="incident"),                           # 5
    ])
    s.commit()
    monkeypatch.setattr(tickets, "_emit", lambda ev, db, tid, t: emitted.append((ev, t.id)))
    emitted.clear()
    yield s
    s.close()


emitted: list = []


def _declare_and_link(db):
    mi.declare(db, 1, "1", "lead@x", comms_owner="Comms@x", bridge_url="https://meet.example/war-room")
    return mi.link_children(db, 1, "1", [2, 3, 4, 5, 1], "lead@x")


def test_declare_and_link_children(db):
    res = _declare_and_link(db)
    major = db.get(HDTicket, 1)
    assert major.is_major and major.major_declared_by == "lead@x" and major.major_comms_owner == "comms@x"
    assert ("major_incident_declared", 1) in emitted
    assert res["linked"] == ["2", "3"]
    errs = {s["name"]: s["error"] for s in res["skipped"]}
    assert errs == {"4": "not an incident", "5": "not found", "1": "is the major itself"}  # 5 = other tenant
    assert [db.get(HDTicket, i).major_parent_id for i in (2, 3)] == [1, 1]

    child_block = mi.block(db, 1, db.get(HDTicket, 2))
    assert child_block == {"is_major": False, "parent": {"name": "1", "subject": "Core switch down"}}
    assert [c["name"] for c in mi.block(db, 1, major)["children"]] == ["2", "3"]
    # a child can't become a major, and a major can't be linked under another
    with pytest.raises(HTTPException):
        mi.declare(db, 1, "2", "lead@x")
    assert tickets.ticket_row(db.get(HDTicket, 2))["major_parent_id"] == 1


def test_declare_rejects_non_incident(db):
    with pytest.raises(HTTPException) as e:
        mi.declare(db, 1, "4", "lead@x")
    assert e.value.status_code == 400


def test_broadcast_update_fans_out_after_commit_and_bells_agents(db, monkeypatch):
    _declare_and_link(db)
    order = []
    event.listen(db, "after_commit", lambda s: order.append("commit"))
    monkeypatch.setattr(tickets, "_notify", lambda fn, db, tid, t, *a: order.append(f"mail:{t.id}"))

    res = mi.post_update(db, 1, "1", "Vendor engaged <b>ETA</b> 30m", "comms@x")
    assert res == {"ok": True, "children": 2, "replied": 2}
    # requester emails only after the replies committed
    assert order.index("commit") < order.index("mail:2") and "mail:3" in order
    replies = db.query(HDCommunication).order_by(HDCommunication.reference_ticket_id).all()
    assert [r.reference_ticket_id for r in replies] == [2, 3]
    assert "&lt;b&gt;ETA&lt;/b&gt;" in replies[0].content  # agent text escaped
    note = db.query(HDTicketComment).filter_by(reference_ticket_id=1).one()
    assert "Major incident #1 update" in note.content
    belled = {n.user_id for n in db.query(WorkflowNotification).all()}
    assert belled == {db.query(GRCUser.id).filter_by(email=e).scalar() for e in ("a1@x", "a2@x")}
    assert ("major_incident_updated", 1) in emitted


def test_update_without_fan_out_and_owner_only(db, monkeypatch):
    _declare_and_link(db)
    monkeypatch.setattr(tickets, "_notify", lambda *a: pytest.fail("no requester email expected"))
    assert mi.post_update(db, 1, "1", "Still investigating", "lead@x", notify_children=False)["replied"] == 0
    assert db.query(HDCommunication).count() == 0
    with pytest.raises(HTTPException) as e:
        mi.post_update(db, 1, "1", "hi", "a1@x")  # not owner / declarer / comms owner
    assert e.value.status_code == 403


def test_cascade_resolve_reports_partial_refusal(db, monkeypatch):
    _declare_and_link(db)
    with pytest.raises(HTTPException):  # major not resolved yet
        mi.resolve_children(db, 1, "1", "lead@x")
    major = db.get(HDTicket, 1)
    major.status_category, major.resolution_code, major.resolution_details = \
        "Resolved", "Solved (permanently)", "Replaced the switch"
    db.commit()

    def fake_set_status(db, tid, name, label, actor_email=None, system=False):
        if name == "3":
            return {"ok": False, "error": "transition not allowed"}
        t = tickets._get_ticket(db, tid, name)
        t.status_category = "Resolved"
        db.commit()
        return {"ok": True}
    monkeypatch.setattr(tickets, "set_status", fake_set_status)

    res = mi.resolve_children(db, 1, "1", "lead@x")
    assert res["results"] == [
        {"name": "2", "ok": True, "error": None},
        {"name": "3", "ok": False, "error": "transition not allowed"},
    ]
    db.expire_all()
    c2, c3 = db.get(HDTicket, 2), db.get(HDTicket, 3)
    assert c2.resolution_code == "Solved (permanently)" and "major incident #1" in c2.resolution_details
    assert c3.resolution_code is None and c3.status_category != "Resolved"  # refused, not forced


def test_bridge_url_must_be_http():
    with pytest.raises(ValueError):
        mi.DeclareBody(bridge_url="javascript:alert(1)")
    assert mi.DeclareBody(bridge_url="https://teams.example/x").bridge_url


def test_bulk_reply_refuses_attachments_instead_of_dropping_them(db):
    with pytest.raises(HTTPException) as e:
        tickets.bulk_reply(db, 1, ["2", "3"], "hello", attachments=["file-1"])
    assert e.value.status_code == 400
    assert db.query(HDCommunication).count() == 0  # nothing half-sent
