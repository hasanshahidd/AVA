"""Round 16: a cancelled ticket of any process ends in a real "Cancelled" status (seeded per tenant, old cancels
healed), the risk matrix keeps one row per cell whatever the case, a service request raised in the agent console
gets its catalogue item the way a portal request does, the portal raises only requests and issues, and an old
ticket link names who linked it from the audit log."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r16")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDChangeRiskMatrix, HDCustomField, HDRequestItem, HDStateTransition, HDTicket, HDTicketActivity, HDTicketStatus,
)
from grc.modules.helpdesk_native import (
    approvals, approver_resolve, cancelled_end, fulfilment, governance_admin, itsm_seed, portal, relations,
    resolution_gate, router as hd_router, tickets,
)

T = 1


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketActivity, HDStateTransition, AuditLog, HDChangeRiskMatrix,
              HDRequestItem, HDCustomField):  # r18: the portal reads the item's form
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _status(db, label, category, process="shared", order=0):
    st = HDTicketStatus(tenant_id=T, label_agent=label, category=category, process=process, order=order, enabled=True)
    db.add(st)
    db.flush()
    return st


def _ticket(db, st, **kw):
    t = HDTicket(tenant_id=T, subject="VPN down", process=kw.pop("process", "change"), status_id=st.id,
                 status_category=st.category, **kw)
    db.add(t)
    db.commit()
    return t


# ─── 1. Cancelled for every process ────────────────────────────────────────
def test_a_tenant_without_cancelled_gets_one_shared_resolved_and_reachable(db):
    new, impl, closed = _status(db, "New", "Open"), _status(db, "Implement", "Open", "change", 4), \
        _status(db, "Closed", "Resolved", order=5)
    db.add_all([HDStateTransition(tenant_id=T, process="change", from_status_id=new.id, to_status_id=impl.id),
                HDStateTransition(tenant_id=T, process="change", from_status_id=impl.id, to_status_id=closed.id)])
    db.commit()
    st = cancelled_end.cancelled_status(db, T)
    assert (st.label_agent, st.category, st.process, st.is_terminal, st.order) == ("Cancelled", "Resolved", "shared", True, 6)
    assert not resolution_gate.resolves(st)  # Cancelled never needs Resolve, SLA reads it as not applicable
    moves = {(m.process, m.from_status_id) for m in db.query(HDStateTransition).filter_by(to_status_id=st.id)}
    assert moves == {("change", new.id), ("change", impl.id)}  # from every open status, never from Closed
    assert cancelled_end.cancelled_status(db, T).id == st.id  # idempotent
    assert db.query(HDTicketStatus).filter_by(label_agent="Cancelled").count() == 1


def test_an_existing_canceled_spelling_is_reused(db):
    st = _status(db, "Canceled", "Resolved")
    assert cancelled_end.cancelled_status(db, T).id == st.id


def test_boot_heal_moves_cancelled_tickets_shown_as_closed(db):
    closed, opened = _status(db, "Closed", "Resolved", order=5), _status(db, "Open", "Open")
    ended = datetime(2026, 11, 30, 9)
    change = _ticket(db, closed, cancelled_on=ended, agreement_status="Fulfilled")
    withdrawn = _ticket(db, closed, process="service_request", resolution_date=ended, resolution_code="Cancelled by requester")
    db.add(HDTicketActivity(tenant_id=T, ticket_id=withdrawn.id, action=cancelled_end.REQUESTER_CANCELLED))
    really_closed = _ticket(db, closed, process="incident", resolution_date=ended)
    still_open = _ticket(db, opened, process="incident")
    db.commit()
    assert cancelled_end.heal_status(db, T) == 2
    assert cancelled_end.heal_status(db, T) == 0  # idempotent
    for t in (change, withdrawn, really_closed, still_open):
        db.refresh(t)
    assert change.status.label_agent == withdrawn.status.label_agent == "Cancelled"
    assert (change.cancelled_on, change.agreement_status) == (ended, "Not Applicable")
    assert (withdrawn.cancelled_on, withdrawn.resolution_date) == (ended, None)  # no longer counted as resolved
    assert really_closed.status.label_agent == "Closed" and really_closed.resolution_date == ended
    assert still_open.status.label_agent == "Open"


# ─── 4. risk matrix: one row per cell ──────────────────────────────────────
def test_risk_matrix_duplicates_are_merged_into_the_oldest_row_and_cannot_return(db):
    # the seed's lower-case cells, then the same cells saved again in another case (the old index is case-sensitive)
    rows = [("high", "high", "very_high"), ("low", "low", "low"), ("High", "High", "High"), ("Low", "LOW", "low")]
    db.add_all([HDChangeRiskMatrix(tenant_id=T, impact=i, likelihood=lk, risk_level=lv) for i, lk, lv in rows])
    db.add(HDChangeRiskMatrix(tenant_id=2, impact="high", likelihood="high", risk_level="low"))  # another tenant
    db.commit()
    first_high = db.query(HDChangeRiskMatrix).filter_by(tenant_id=T, impact="high").one().id
    assert itsm_seed.dedupe_risk_matrix(db, T) == 2
    cells = db.query(HDChangeRiskMatrix).filter_by(tenant_id=T).order_by(HDChangeRiskMatrix.id).all()
    assert [(c.id, c.impact, c.likelihood, c.risk_level) for c in cells] == [
        (first_high, "high", "high", "High"), (cells[1].id, "low", "low", "low")]  # oldest kept, newest level
    assert db.query(HDChangeRiskMatrix).filter_by(tenant_id=2).count() == 1
    assert itsm_seed.dedupe_risk_matrix(db, T) == 0

    # saving "High" again edits the cell instead of adding a row
    out = governance_admin.put_risk_cell(db, T, governance_admin.RiskMatrixPut(impact="High ", likelihood="HIGH",
                                                                            risk_level="high"))
    assert out["created"] is False and db.query(HDChangeRiskMatrix).filter_by(tenant_id=T).count() == 2
    db.add(HDChangeRiskMatrix(tenant_id=T, impact="LOW", likelihood="Low", risk_level="low"))
    with pytest.raises(IntegrityError):  # the case-blind unique index
        db.commit()
    db.rollback()


# ─── 5 + 9. catalogue items from the agent console; the portal raises only requests and issues ─────────────────
@pytest.fixture
def created(db, monkeypatch):
    """create_ticket stubbed: a bare ticket row; records what it was given and what the item set off."""
    seen = {"payloads": [], "approvals": [], "tasks": []}

    def fake_create(_db, tid, data, raised_by=None, **_):
        seen["payloads"].append(dict(data))
        t = HDTicket(tenant_id=tid, subject=data["subject"], process=data.get("process") or "incident",
                     agent_group_id=data.get("agent_group_id"), raised_by=raised_by)
        _db.add(t)
        _db.commit()
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(tickets, "create_ticket", fake_create)
    monkeypatch.setattr(approvals, "request_item_needs_approval", lambda _db, tid, ri: bool(ri.approval_required))
    monkeypatch.setattr(approvals, "open_approval", lambda _db, tid, t, **k: seen["approvals"].append(t.id))
    monkeypatch.setattr(approver_resolve, "request_stages", lambda *a, **k: [])
    monkeypatch.setattr(fulfilment, "ensure_tasks", lambda _db, tid, t: seen["tasks"].append(t.id))
    monkeypatch.setattr(portal.sla, "recompute", lambda *a, **k: None)
    from grc.modules.helpdesk_native import ai_assist
    monkeypatch.setattr(ai_assist, "suggest_in_background", lambda *a, **k: None)
    item = HDRequestItem(tenant_id=T, code="REQ-1", name="New laptop", approval_required=True, fulfilment_team_id=7)
    other = HDRequestItem(tenant_id=2, code="REQ-9", name="Other tenant's item")
    db.add_all([item, other])
    db.commit()
    return SimpleNamespace(seen=seen, item=item, other=other)


def _agent_create(db, **body):
    return hd_router.create_ticket(hd_router.TicketCreate(subject="Laptop for Sam", **body), db,
                                   SimpleNamespace(email="agent@x"), True)


def test_an_agent_service_request_gets_the_portal_item_link_team_approval_and_checklist(db, created, monkeypatch):
    monkeypatch.setattr(hd_router, "tenant_id", lambda _db: T)
    res = _agent_create(db, process="service_request", request_item_id=created.item.id)
    t = db.get(HDTicket, int(res["name"]))
    assert t.request_item_id == created.item.id and t.agent_group_id == 7
    assert created.seen["approvals"] == [t.id] and created.seen["tasks"] == [t.id]
    assert "request_item_id" not in created.seen["payloads"][0]

    with pytest.raises(Exception) as e:  # another tenant's item is refused, never linked
        _agent_create(db, process="service_request", request_item_id=created.other.id)
    assert getattr(e.value, "status_code", None) == 400
    plain = _agent_create(db, process="incident", request_item_id=created.item.id)  # only a service request takes one
    assert db.get(HDTicket, int(plain["name"])).request_item_id is None


@pytest.mark.parametrize("sent,kept", [("change", "incident"), ("problem", "incident"), (None, "incident"),
                                       ("incident", "incident"), ("service_request", "service_request")])
def test_the_portal_raises_only_requests_and_issues(db, created, monkeypatch, sent, kept):
    monkeypatch.setattr(portal, "tenant_id", lambda _db: T)
    body = portal.RequestCreate(subject="Help", **({"process": sent} if sent else {}))
    portal.create_request(body, db, "req@x", True)
    assert created.seen["payloads"][-1]["process"] == kept


def test_a_portal_request_still_gets_its_item(db, created, monkeypatch):
    monkeypatch.setattr(portal, "tenant_id", lambda _db: T)
    res = portal.create_request(portal.RequestCreate(subject="Laptop", process="service_request",
                                                     request_item_id=created.item.id), db, "req@x", True)
    t = db.get(HDTicket, int(res["name"]))
    assert (t.request_item_id, t.agent_group_id, t.via_customer_portal) == (created.item.id, 7, True)
    assert created.seen["approvals"] == [t.id] and created.seen["tasks"] == [t.id]


# ─── 6. "Linked by" for links made before the stamps ──────────────────────
def test_an_old_link_names_its_linker_from_the_audit_log(db):
    problem = HDTicket(tenant_id=T, subject="Root cause", process="problem")
    db.add(problem)
    db.commit()
    when = datetime(2026, 11, 20, 10)
    db.add(AuditLog(tenant_id=T, action="problem.link_incident", resource_type="helpdesk:problem",
                    resource_id=problem.id, timestamp=when,
                    changes={"actor": "lead@x", "snapshot": {"after": {"incident_id": 41, "linked_count": 1}}}))
    db.commit()
    linked, unknown = {"name": "41"}, {"name": "42"}
    out = relations._unstamped(db, T, [(linked, problem.id, 41), (unknown, problem.id, 42)])
    assert out == [(linked, "lead@x", when)]  # 42 has no record: the page says "Linked earlier"
