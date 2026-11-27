"""Workflow designer: read a process's statuses + transitions as a graph, save an
edited graph atomically, refuse invalid graphs, and enforce a role-gated arrow."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-workflow")

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDRoleMap, HDServiceLevelAgreement, HDSettings, HDStateTransition, HDTicket,
    HDTicketStatus, Role, UserRole,
)
from grc.modules.helpdesk_native import tickets
from grc.modules.helpdesk_native import workflow_designer as wd

T = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDStateTransition, HDTicket, HDServiceLevelAgreement, HDSettings, HDRoleMap,
              AuditLog, GRCUser, Role, UserRole):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _seed(db, tid=T):
    """incident: New -> Assigned -> In Progress <-> On Hold -> Resolved -> Closed."""
    rows = {}
    for i, (label, cat, proc) in enumerate([
        ("New", "Open", "shared"), ("Assigned", "Open", "incident"), ("In Progress", "Open", "incident"),
        ("On Hold", "Paused", "incident"), ("Resolved", "Resolved", "incident"), ("Closed", "Resolved", "shared"),
    ]):
        s = HDTicketStatus(tenant_id=tid, label_agent=label if tid == T else f"{label}-{tid}", category=cat,
                           order=i, enabled=True, process=proc)
        db.add(s)
        rows[label] = s
    db.flush()
    for a, b in [("New", "Assigned"), ("Assigned", "In Progress"), ("In Progress", "On Hold"),
                 ("On Hold", "In Progress"), ("In Progress", "Resolved"), ("Resolved", "Closed")]:
        db.add(HDStateTransition(tenant_id=tid, process="incident", from_status_id=rows[a].id,
                                 to_status_id=rows[b].id))
    db.commit()
    return rows


def _draft(wf):
    """The GET payload turned into a PUT body (what the designer sends unchanged)."""
    key = {s["id"]: str(s["id"]) for s in wf["statuses"]}
    return {
        "statuses": [{"key": str(s["id"]), "id": s["id"], "label": s["label"], "category": s["category"],
                      "order": s["order"]} for s in wf["statuses"]],
        "transitions": [{"from_key": key[t["from_status_id"]], "to_key": key[t["to_status_id"]],
                         "guard": t["guard"], "required_role": t["required_role"]} for t in wf["transitions"]],
    }


def _save(db, draft, **kw):
    return wd.save_workflow(db, T, "incident", wd.WorkflowPut(**draft), actor_email="admin@x", **kw)


def _edges(db):
    db.expire_all()
    return sorted((t.from_status.label_agent, t.to_status.label_agent, t.guard, t.required_role)
                  for t in db.query(HDStateTransition).filter_by(tenant_id=T, process="incident"))


def test_get_returns_graph_entry_and_no_problems(db):
    rows = _seed(db)
    _seed(db, tid=2)  # another tenant's identical workflow must not leak in
    wf = wd.get_workflow(db, T, "incident")
    assert [s["label"] for s in wf["statuses"]] == ["New", "Assigned", "In Progress", "On Hold", "Resolved", "Closed"]
    assert wf["entry_status_id"] == rows["New"].id and wf["enforced"] is True
    assert len(wf["transitions"]) == 6 and wf["problems"] == []
    assert "approved" in wf["guards"]


def test_unchanged_save_is_a_noop_and_edits_persist_atomically_with_audit(db):
    _seed(db)
    before = _edges(db)
    assert _save(db, _draft(wd.get_workflow(db, T, "incident")))["saved"] is True
    assert _edges(db) == before

    d = _draft(wd.get_workflow(db, T, "incident"))
    ids = {s["label"]: s["key"] for s in d["statuses"]}
    d["statuses"].append({"key": "new-1", "label": "Awaiting Vendor", "category": "Paused", "order": 3})
    d["statuses"][2]["label"] = "Work In Progress"  # rename
    d["transitions"] += [{"from_key": ids["In Progress"], "to_key": "new-1"},
                         {"from_key": "new-1", "to_key": ids["In Progress"]},
                         {"from_key": ids["Assigned"], "to_key": ids["Resolved"], "guard": "approved",
                          "required_role": "ROLE-SVCOWN"}]
    res = _save(db, d)
    assert res["saved"] is True and res["problems"] == []
    new = db.query(HDTicketStatus).filter_by(tenant_id=T, label_agent="Awaiting Vendor").one()
    assert new.process == "incident" and new.category == "Paused"
    assert ("Assigned", "Resolved", "approved", "ROLE-SVCOWN") in _edges(db)
    assert ("Work In Progress", "Awaiting Vendor", None, None) in _edges(db)
    audit = db.query(AuditLog).filter(AuditLog.action == "workflow.save").all()
    assert len(audit) == 2 and all(a.tenant_id == T for a in audit)  # every save is audited


def test_status_without_path_to_resolved_is_refused_and_nothing_saved(db):
    _seed(db)
    before = _edges(db)
    d = _draft(wd.get_workflow(db, T, "incident"))
    ids = {s["label"]: s["key"] for s in d["statuses"]}
    d["transitions"] = [t for t in d["transitions"] if t["from_key"] != ids["On Hold"]]
    res = _save(db, d)
    assert res["saved"] is False and any("'On Hold' has no path" in p for p in res["problems"])
    assert _edges(db) == before


def test_orphan_status_is_refused_and_not_created(db):
    _seed(db)
    d = _draft(wd.get_workflow(db, T, "incident"))
    d["statuses"].append({"key": "new-1", "label": "Limbo", "category": "Open", "order": 9})
    res = _save(db, d)
    assert any("'Limbo' can't be reached" in p for p in res["problems"])
    assert db.query(HDTicketStatus).filter_by(label_agent="Limbo").count() == 0


def test_missing_entry_status_is_a_problem(db):
    db.add_all([HDTicketStatus(tenant_id=T, label_agent="Pending", category="Paused", order=0, process="problem"),
                HDTicketStatus(tenant_id=T, label_agent="Done", category="Resolved", order=1, process="problem")])
    db.commit()
    assert any("no entry status" in p for p in wd.get_workflow(db, T, "problem")["problems"])


def test_delete_refused_while_tickets_use_it_allowed_once_unused(db):
    rows = _seed(db)
    db.add(HDTicket(tenant_id=T, subject="x", status_id=rows["On Hold"].id, process="incident"))
    db.commit()
    d = _draft(wd.get_workflow(db, T, "incident"))
    gone = str(rows["On Hold"].id)
    d["statuses"] = [s for s in d["statuses"] if s["key"] != gone]
    d["transitions"] = [t for t in d["transitions"] if gone not in (t["from_key"], t["to_key"])]
    res = _save(db, d)
    assert res["saved"] is False and any("used by 1 ticket" in p for p in res["problems"])
    assert db.query(HDTicketStatus).filter_by(id=rows["On Hold"].id).count() == 1

    db.query(HDTicket).delete()
    db.commit()
    assert _save(db, d)["saved"] is True
    assert db.query(HDTicketStatus).filter_by(label_agent="On Hold").count() == 0
    assert all("On Hold" not in e[:2] for e in _edges(db))


def test_dry_run_validates_without_saving(db):
    _seed(db)
    d = _draft(wd.get_workflow(db, T, "incident"))
    d["statuses"].append({"key": "new-1", "label": "Triage", "category": "Open", "order": 1})
    d["transitions"].append({"from_key": d["statuses"][0]["key"], "to_key": "new-1"})
    d["transitions"].append({"from_key": "new-1", "to_key": d["statuses"][1]["key"]})
    res = _save(db, d, dry_run=True)
    assert res == {"ok": True, "saved": False, "problems": [], "entry_key": d["statuses"][0]["key"]}
    assert db.query(HDTicketStatus).filter_by(label_agent="Triage").count() == 0


def test_label_clash_closed_rename_and_foreign_ids_are_refused(db):
    _seed(db)
    other = _seed(db, tid=2)
    d = _draft(wd.get_workflow(db, T, "incident"))
    d["statuses"][1]["label"] = "new"  # case-insensitive clash with the shared 'New'
    assert any("same name" in p for p in _save(db, d)["problems"])

    d = _draft(wd.get_workflow(db, T, "incident"))
    d["statuses"][-1]["label"] = "Finished"  # the 'Closed' status
    assert any("cannot be renamed" in p for p in _save(db, d)["problems"])

    d = _draft(wd.get_workflow(db, T, "incident"))
    d["statuses"].append({"key": "x", "id": other["New"].id, "label": "New-2", "category": "Open"})
    with pytest.raises(HTTPException) as e:
        _save(db, d)
    assert e.value.status_code == 400


def test_bad_guard_or_role_rejected_at_the_boundary():
    with pytest.raises(ValidationError):
        wd.TransitionEdge(from_key="1", to_key="2", guard="approved; DROP")
    with pytest.raises(ValidationError):
        wd.TransitionEdge(from_key="1", to_key="2", required_role="<script>")


def test_role_gated_arrow_blocks_a_person_without_the_role(db):
    rows = _seed(db)
    tr = db.query(HDStateTransition).filter_by(from_status_id=rows["In Progress"].id,
                                               to_status_id=rows["Resolved"].id).one()
    tr.required_role = "ROLE-SVCOWN"
    tk = HDTicket(tenant_id=T, subject="x", status_id=rows["In Progress"].id, process="incident")
    db.add(tk)
    db.commit()
    ok, reason = tickets.transition_allowed(db, T, tk, rows["Resolved"], "agent@x")
    assert not ok and "ROLE-SVCOWN" in reason
    assert tickets.transition_allowed(db, T, tk, rows["Resolved"])[0] is True  # system move: no actor

    u = GRCUser(username="owner", email="owner@x")
    r = Role(name="Service Owner")
    db.add_all([u, r]); db.flush()
    db.add_all([UserRole(user_id=u.id, role_id=r.id, tenant_id=T),
                HDRoleMap(tenant_id=T, code="ROLE-SVCOWN", name="Service owner", rbac_preset="Service Owner")])
    db.commit()
    assert tickets.transition_allowed(db, T, tk, rows["Resolved"], "owner@x")[0] is True
