"""Parent / child tickets on any process (ui-polish): link, create, unlink, set parent,
loop prevention, the per-parent "resolve children" cascade and its audit trail."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-family")

import pytest
from grc.models import GRCUser, HDTicketLinkStamp  # r14 G2: who-linked stamps
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicket, HDTicketActivity, HDTicketFamilyOption, HDTicketParentLink, HDTicketStatus
from grc.modules.helpdesk_native import ticket_family as fam
from grc.modules.helpdesk_native import tickets


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDTicketActivity, HDTicketParentLink, HDTicketFamilyOption,
              GRCUser, HDTicketLinkStamp):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved", process="shared", enabled=True, order=5))
    for i in range(1, 6):
        s.add(HDTicket(id=i, tenant_id=1, subject=f"T{i}", process="incident" if i < 4 else "service_request",
                       raised_by="req@bank.test", priority_id=3, location_id=7))
    s.add(HDTicket(id=99, tenant_id=2, subject="other tenant", process="incident"))
    s.commit()
    audits = []
    monkeypatch.setattr(fam, "hd_audit", lambda db, **kw: audits.append(kw))
    s.audits = audits
    yield s
    s.close()


def _fake_set_status(db, tid, name, label, actor_email=None, system=False):
    t = tickets._get_ticket(db, tid, name)
    t.status_category = "Resolved"
    db.commit()
    return {"ok": True}


def test_link_children_any_process_and_show_both_sides(db):
    res = fam.link_children(db, 1, "1", [2, 4], "agent@bank.test")
    assert res == {"ok": True, "linked": ["2", "4"], "skipped": []}
    b = fam.block(db, 1, tickets._get_ticket(db, 1, "1"))
    assert [c["name"] for c in b["children"]] == ["2", "4"] and b["parent"] is None
    assert b["children"][1]["process"] == "service_request"
    assert fam.block(db, 1, tickets._get_ticket(db, 1, "4"))["parent"]["name"] == "1"
    assert db.audits[-1]["action"] == "ticket.children.link" and db.audits[-1]["after"] == {"children": [2, 4]}


def test_loops_self_links_and_second_parents_are_refused(db):
    fam.link_children(db, 1, "1", [2], None)
    fam.link_children(db, 1, "2", [3], None)
    res = fam.link_children(db, 1, "3", [1, 3, 2, 99, 12345], None)  # 1 is 3's grandparent
    errs = {s["name"]: s["error"] for s in res["skipped"]}
    assert res["linked"] == []
    assert "loop" in errs["1"] and "own child" in errs["3"] and "already a child of #1" in errs["2"]
    assert errs["99"] == "not found" and errs["12345"] == "not found"  # other tenant's ticket is invisible
    assert fam.is_ancestor(db, 1, 1, 3) and not fam.is_ancestor(db, 1, 3, 1)


def test_relinking_to_the_same_parent_is_a_no_op(db):
    fam.link_children(db, 1, "1", [2], None)
    assert fam.link_children(db, 1, "1", [2], None) == {"ok": True, "linked": [], "skipped": []}
    assert db.query(HDTicketParentLink).count() == 1


def test_unlink_and_set_parent_from_the_child(db):
    fam.set_parent(db, 1, "2", 1, "a@b.test")
    assert fam.block(db, 1, tickets._get_ticket(db, 1, "2"))["parent"]["name"] == "1"
    with pytest.raises(HTTPException) as e:
        fam.set_parent(db, 1, "1", 2, None)  # 2 is 1's child: a loop
    assert e.value.status_code == 400 and "loop" in e.value.detail
    with pytest.raises(HTTPException):
        fam.unlink_child(db, 1, "3", "2", None)  # 2 is not 3's child
    fam.set_parent(db, 1, "2", None, "a@b.test")
    assert db.query(HDTicketParentLink).count() == 0
    assert db.audits[-1]["action"] == "ticket.children.unlink" and db.audits[-1]["before"] == {"child": 2}


def test_create_child_inherits_from_the_parent(db, monkeypatch):
    seen = {}

    def fake_create(db, tid, payload, raised_by=None, **k):
        seen.update(payload)
        t = HDTicket(tenant_id=tid, subject=payload["subject"], process=payload["process"])
        db.add(t)
        db.commit()
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(tickets, "create_ticket", fake_create)
    res = fam.create_child(db, 1, "4", " Order a monitor ", "<p>27 inch</p>", None, "agent@bank.test")
    assert seen["subject"] == "Order a monitor" and seen["process"] == "service_request"
    assert (seen["raised_by"], seen["priority_id"], seen["location_id"]) == ("req@bank.test", 3, 7)
    assert fam.block(db, 1, tickets._get_ticket(db, 1, res["name"]))["parent"]["name"] == "4"
    assert db.audits[-1]["action"] == "ticket.children.create"


def test_resolve_cascades_only_when_the_parent_asked(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", _fake_set_status)
    fam.link_children(db, 1, "1", [2, 3], None)
    fam.link_children(db, 1, "3", [4], None)  # grandchild: cascades through 3 only if 3 asked too
    assert tickets.resolve(db, 1, "1", "Duplicate", "dup", actor_email="a@b.test")["ok"]
    db.expire_all()
    assert db.get(HDTicket, 2).status_category is None  # no choice made: children untouched

    t = db.get(HDTicket, 1)
    t.status_category = None
    db.commit()
    fam.set_option(db, 1, "1", True, "a@b.test")
    assert db.audits[-1]["after"] == {"resolve_children": True}
    assert tickets.resolve(db, 1, "1", "Solved (permanently)", "Patched the switch\nfirmware 4.2", actor_email="a@b.test")["ok"]
    db.expire_all()
    for cid in (2, 3):
        c = db.get(HDTicket, cid)
        assert c.status_category == "Resolved" and c.resolution_code == "Solved (permanently)"
        assert c.resolution_details.startswith("<p>Resolved with parent ticket #1.</p>")
        assert "firmware 4.2" in c.resolution_details
    assert db.get(HDTicket, 4).status_category is None  # 3 didn't ask to resolve its own children
    cascade = [a for a in db.audits if a["action"] == "ticket.children.resolve"]
    assert cascade[-1]["entity_id"] == 1 and cascade[-1]["after"] == {"resolved": [2, 3], "refused": []}


def test_a_failing_cascade_never_breaks_the_parent_resolve(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", _fake_set_status)
    fam.link_children(db, 1, "1", [2], None)
    fam.set_option(db, 1, "1", True, None)
    monkeypatch.setattr(fam, "_children", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert tickets.resolve(db, 1, "1", "Duplicate", "dup")["ok"] is True
    db.expire_all()
    assert db.get(HDTicket, 1).status_category == "Resolved"


def test_option_is_per_parent_and_tenant_scoped(db):
    fam.set_option(db, 1, "1", True, None)
    assert fam.block(db, 1, tickets._get_ticket(db, 1, "1"))["resolve_children"] is True
    assert fam.block(db, 1, tickets._get_ticket(db, 1, "2"))["resolve_children"] is False
    with pytest.raises(HTTPException) as e:
        fam.set_option(db, 1, "99", True, None)
    assert e.value.status_code == 404
