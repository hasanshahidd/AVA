"""Service request fulfilment (r14): catalogue task templates, checklist generation (template or
default 3), lazy + idempotent generation, task writes, non-SR refusal, the portal block (names only)
and the requester's Confirm."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-fulfilment")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (HDAgent, HDApproval, HDRequestItem, HDTicket, HDTicketActivity, HDTicketStatus,
                        HDTicketTask)
from grc.modules.helpdesk_native import catalogue_admin as cat
from grc.modules.helpdesk_native import fulfilment as ful
from grc.modules.helpdesk_native import portal, tickets, workable


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDTicketActivity, HDTicketTask, HDRequestItem, HDAgent, HDApproval):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(HDRequestItem(id=1, tenant_id=1, code="REQ-1", name="New laptop",
                        task_template=["Order laptop", "Image laptop", "Hand over"]))
    s.add(HDRequestItem(id=2, tenant_id=1, code="REQ-2", name="Mailbox"))
    s.add(HDTicket(id=1, tenant_id=1, subject="Laptop", process="service_request", request_item_id=1))
    s.add(HDTicket(id=2, tenant_id=1, subject="Mailbox", process="service_request", request_item_id=2))
    s.add(HDTicket(id=3, tenant_id=1, subject="Printer down", process="incident"))
    s.add(HDTicket(id=4, tenant_id=2, subject="Other tenant", process="service_request"))
    s.add(HDAgent(tenant_id=1, user="ali@bank.test", agent_name="Ali Khan", is_active=True))
    s.add(HDAgent(tenant_id=1, user="gone@bank.test", agent_name="Gone", is_active=False))
    s.commit()
    audits = []
    monkeypatch.setattr(ful, "hd_audit", lambda db, **kw: audits.append(kw))
    monkeypatch.setattr(workable, "can_work", lambda db, email: True)
    s.audits = audits
    yield s
    s.close()


def _acts(db, ticket_id):
    return [a.action for a in db.query(HDTicketActivity).filter_by(ticket_id=ticket_id).order_by(HDTicketActivity.id)]


# ── catalogue task template ─────────────────────────────────────────────────
def test_template_validation_trims_drops_blanks_and_caps():
    assert ful.clean_task_template(["  Order ", "", "   ", "Hand over"]) == ["Order", "Hand over"]
    assert ful.clean_task_template([]) is None and ful.clean_task_template(None) is None
    assert ful.clean_task_template(["x"] * 20) == ["x"] * 20
    for bad in (["x"] * 21, ["y" * 121], "Order, Hand over", [1, 2]):
        with pytest.raises(HTTPException) as e:
            ful.clean_task_template(bad)
        assert e.value.status_code == 400


def test_catalogue_item_saves_the_task_template(db):
    res = cat.create_request_item(db, 1, cat.RequestItemCreate(code="REQ-9", name="Desk phone",
                                                               task_template=[" Order phone ", "", "Install"]))
    assert res["request"]["task_template"] == ["Order phone", "Install"]
    rid = res["request"]["id"]
    upd = cat.update_request_item(db, 1, rid, cat.RequestItemUpdate(task_template=["Install"]))
    assert upd["request"]["task_template"] == ["Install"]
    assert cat.update_request_item(db, 1, rid, cat.RequestItemUpdate(task_template=[]))["request"]["task_template"] == []
    with pytest.raises(HTTPException):
        cat.update_request_item(db, 1, rid, cat.RequestItemUpdate(task_template=["z" * 130]))


# ── generation ──────────────────────────────────────────────────────────────
def test_tasks_come_from_the_item_template_or_the_default_three(db):
    laptop = ful.list_tasks(db, 1, tickets._get_ticket(db, 1, "1"))
    assert [t["title"] for t in laptop["tasks"]] == ["Order laptop", "Image laptop", "Hand over"]
    assert (laptop["done"], laptop["total"], laptop["next"]) == (0, 3, "Order laptop")
    mailbox = ful.list_tasks(db, 1, tickets._get_ticket(db, 1, "2"))
    assert [t["title"] for t in mailbox["tasks"]] == ["Prepare", "Deliver", "Confirm with requester"]


def test_lazy_generation_is_idempotent_even_after_removing_every_task(db):
    t = tickets._get_ticket(db, 1, "1")
    first = ful.list_tasks(db, 1, t)
    assert ful.list_tasks(db, 1, t)["tasks"] == first["tasks"]
    assert db.query(HDTicketTask).filter_by(ticket_id=1).count() == 3
    for task in first["tasks"]:
        ful.remove_task(db, 1, "1", task["id"], "ali@bank.test")
    again = ful.list_tasks(db, 1, t)
    assert again["tasks"] == [] and (again["done"], again["total"], again["next"]) == (0, 0, None)
    assert db.query(HDTicketTask).filter_by(ticket_id=1).count() == 3  # removed rows kept, nothing regenerated


def test_patch_done_stamps_and_reopen_clears(db):
    tasks = ful.list_tasks(db, 1, tickets._get_ticket(db, 1, "1"))["tasks"]
    res = ful.update_task(db, 1, "1", tasks[0]["id"], {"status": "done"}, "ali@bank.test")
    first = res["tasks"][0]
    assert first["status"] == "done" and first["done_at"] and first["done_by"] == "ali@bank.test"
    assert first["done_by_name"] == "Ali Khan"
    assert (res["done"], res["total"], res["next"]) == (1, 3, "Image laptop")
    assert "Task done: Order laptop" in _acts(db, 1)
    assert db.audits[-1]["action"] == "ticket.task.update" and db.audits[-1]["after"]["status"] == "done"
    back = ful.update_task(db, 1, "1", tasks[0]["id"], {"status": "in_progress"}, "ali@bank.test")["tasks"][0]
    assert back["status"] == "in_progress" and back["done_at"] is None and back["done_by"] is None
    with pytest.raises(HTTPException) as e:
        ful.update_task(db, 1, "1", tasks[0]["id"], {"status": "finished"}, "ali@bank.test")
    assert e.value.status_code == 400


def test_owner_must_be_an_active_agent_and_add_rename_work(db):
    tasks = ful.list_tasks(db, 1, tickets._get_ticket(db, 1, "2"))["tasks"]
    res = ful.update_task(db, 1, "2", tasks[1]["id"], {"owner": "ali@bank.test", "title": " Ship it "}, "a@b.test")
    row = res["tasks"][1]
    assert (row["owner"], row["owner_name"], row["title"]) == ("ali@bank.test", "Ali Khan", "Ship it")
    for who in ("gone@bank.test", "nobody@bank.test"):
        with pytest.raises(HTTPException) as e:
            ful.update_task(db, 1, "2", tasks[1]["id"], {"owner": who}, "a@b.test")
        assert e.value.status_code == 400
    added = ful.add_task(db, 1, "2", "  Label the box ", None, "a@b.test")
    assert added["tasks"][-1]["title"] == "Label the box" and added["total"] == 4
    assert "Task added: Label the box" in _acts(db, 2)
    with pytest.raises(HTTPException):
        ful.add_task(db, 1, "2", "   ", None, "a@b.test")


def test_non_service_requests_and_other_tenants_are_refused(db):
    with pytest.raises(HTTPException) as e:
        ful.add_task(db, 1, "3", "Something", None, "a@b.test")
    assert e.value.status_code == 400 and "service requests" in e.value.detail
    assert ful.summary(db, 1, tickets._get_ticket(db, 1, "3")) is None
    assert db.query(HDTicketTask).filter_by(ticket_id=3).count() == 0
    with pytest.raises(HTTPException) as e:
        ful.add_task(db, 1, "4", "Something", None, "a@b.test")  # tenant 2's ticket is invisible
    assert e.value.status_code == 404


# ── portal ──────────────────────────────────────────────────────────────────
def test_portal_block_has_stages_and_task_names_only(db):
    t = tickets._get_ticket(db, 1, "1")
    tasks = ful.list_tasks(db, 1, t)["tasks"]
    ful.update_task(db, 1, "1", tasks[0]["id"], {"status": "done", "owner": "ali@bank.test"}, "ali@bank.test")
    b = ful.portal_block(db, 1, t)
    assert b["stages"] == ["Submitted", "Fulfilment", "Confirm", "Closed"]  # no approval -> no Approval stage
    assert b["stage"] == "Fulfilment" and (b["done"], b["total"]) == (1, 3)
    assert b["tasks"] == [{"title": "Order laptop", "done": True}, {"title": "Image laptop", "done": False},
                          {"title": "Hand over", "done": False}]
    assert "ali@bank.test" not in repr(b) and "Ali Khan" not in repr(b)
    db.add(HDApproval(tenant_id=1, ticket_id=1, kind="request", state="pending"))
    t.approval_state = "pending_approval"
    db.commit()
    b = ful.portal_block(db, 1, t)
    assert b["stages"][1] == "Approval" and b["stage"] == "Approval"
    assert ful.portal_block(db, 1, tickets._get_ticket(db, 1, "3")) is None


def test_requester_confirm_closes_a_resolved_request(db, monkeypatch):
    db.add(HDTicketStatus(id=10, tenant_id=1, label_agent="Closed", category="Resolved", process="shared", enabled=True))
    db.commit()
    t = tickets._get_ticket(db, 1, "2")
    monkeypatch.setattr(portal, "hd_audit", lambda db, **kw: None)
    monkeypatch.setattr(tickets, "_emit_status", lambda *a, **k: None)
    monkeypatch.setattr(tickets, "_watchers", lambda *a, **k: None)

    def fake_apply(db, tid, ticket, status):
        ticket.status_id, ticket.status_category = status.id, status.category
    monkeypatch.setattr(tickets, "_apply_status_change", fake_apply)
    with pytest.raises(HTTPException) as e:
        portal.confirm_request(db, 1, t, "req@bank.test")  # still open
    assert e.value.status_code == 400
    t.status_category = "Resolved"
    db.commit()
    assert ful.portal_block(db, 1, t)["stage"] == "Confirm"
    assert portal.confirm_request(db, 1, t, "req@bank.test") == {"ok": True, "status": "Closed"}
    db.expire_all()
    assert ful.portal_block(db, 1, tickets._get_ticket(db, 1, "2"))["stage"] == "Closed"
    assert "confirmed done by the requester" in _acts(db, 2)


# ── qa5 #314: every task ticked = the request can be resolved from any open status ──
def test_all_tasks_done_lets_a_submitted_request_resolve(db):
    from grc.models import HDStateTransition
    HDStateTransition.__table__.create(db.get_bind())
    sub = HDTicketStatus(tenant_id=1, label_agent="Submitted", category="Open")
    ful_ = HDTicketStatus(tenant_id=1, label_agent="In Fulfilment", category="Open")
    res = HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved")
    db.add_all([sub, ful_, res])
    db.flush()
    db.add(HDStateTransition(tenant_id=1, process="service_request", from_status_id=sub.id, to_status_id=ful_.id))
    t = tickets._get_ticket(db, 1, "1")
    t.status_id = sub.id
    db.commit()
    ful.list_tasks(db, 1, t)  # generates the 3 tasks
    assert tickets.transition_allowed(db, 1, t, res)[0] is False, "tasks left: the state machine still rules"
    for task in db.query(HDTicketTask).filter_by(ticket_id=1):
        task.status = "done"
    db.commit()
    assert ful.all_done(db, 1, t) and tickets.transition_allowed(db, 1, t, res) == (True, None)
    assert tickets.transition_allowed(db, 1, t, HDTicketStatus(id=999, tenant_id=1, label_agent="X", category="Open"))[0] is False
