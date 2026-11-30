"""r14 G2: every relation on the Related tab and the parent/child card says who linked it and when.
Each create path stamps (linked_by, linked_at); the related / family blocks return linked_by_name /
linked_at; a link made before stamps existed uses what the tickets recorded (qa5), else neither."""
import os

os.environ.setdefault("SESSION_SECRET", "test-link-stamps")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDChangeCategory, HDIncidentCategory, HDPriorityMatrix, HDProblemCategory, HDTicket,
    HDTicketActivity, HDTicketFamilyOption, HDTicketLinkStamp, HDTicketParentLink, HDTicketPriority, HDTicketStatus,
)
from grc.modules.helpdesk_native import change as change_mod
from grc.modules.helpdesk_native import convert, problem as problem_mod, relations, root_cause
from grc.modules.helpdesk_native import ticket_family as fam

T = 1
ME = "admin@x.com"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketStatus, HDTicketPriority, HDPriorityMatrix, AuditLog, GRCUser, HDTicketActivity,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDTicketParentLink, HDTicketFamilyOption,
              HDTicketLinkStamp):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(GRCUser(email=ME, username="admin", display_name="Admin User"))
    s.commit()
    monkeypatch.setattr(problem_mod, "tenant_id", lambda db: T)
    yield s
    s.close()


def _t(db, process="incident", **kw):
    t = HDTicket(tenant_id=T, subject=f"{process} one", process=process, **kw)
    db.add(t)
    db.commit()
    return t


def _rel(db, t):
    return relations.related_block(db, T, t)["related"]


def _stamped(ref):
    return ref["linked_by_name"] == "Admin User" and ref["linked_at"].endswith("Z")


def test_convert_to_problem_and_raise_change_stamp_both_sides(db):
    inc = _t(db)
    prb = db.get(HDTicket, int(convert.convert_ticket(db, T, str(inc.id), "problem", ME)["name"]))
    chg = db.get(HDTicket, int(convert.convert_ticket(db, T, str(prb.id), "change", ME)["name"]))
    assert _stamped(_rel(db, inc)["problems"][0])
    assert _stamped(_rel(db, prb)["incidents"][0]) and _stamped(_rel(db, prb)["changes"][0])
    assert _stamped(_rel(db, chg)["origin"])


def test_link_incident_to_problem_stamps_once(db):
    prb, inc = _t(db, "problem"), _t(db)
    user = SimpleNamespace(email=ME)
    problem_mod.link_incident(prb.id, problem_mod.IncidentLink(incident_id=inc.id), db=db, current_user=user, _=True)
    first = db.query(HDTicketLinkStamp).one().linked_at
    problem_mod.link_incident(prb.id, problem_mod.IncidentLink(incident_id=inc.id), db=db, current_user=user, _=True)
    assert db.query(HDTicketLinkStamp).one().linked_at == first  # an already-linked incident keeps its stamp
    assert _stamped(_rel(db, prb)["incidents"][0]) and _stamped(_rel(db, inc)["problems"][0])


def test_set_origin_on_a_change_stamps(db):
    inc, chg = _t(db), _t(db, "change", approval_state="draft")
    change_mod.set_origin(db, T, chg.id, inc.id, ME)
    assert _stamped(_rel(db, chg)["origin"]) and _stamped(_rel(db, inc)["changes"][0])


def test_find_root_cause_new_and_existing_problem_stamp(db, monkeypatch):
    monkeypatch.setattr(root_cause, "_start_rca", lambda *a: (False, None))
    monkeypatch.setattr(root_cause, "_prefill_from_rca", lambda *a: [])
    chg = _t(db, "change", pir='{"outcome": "failed"}', approval_state="review")
    out = root_cause.find_root_cause(db, T, str(chg.id), None, ME)
    assert out["created"] and _stamped(_rel(db, chg)["problems"][0])
    prb, inc = _t(db, "problem"), _t(db)
    root_cause._link(db, T, prb, inc, ME)
    db.commit()
    assert _stamped(_rel(db, inc)["problems"][0])


def test_parent_and_child_links_show_who(db):
    a, b, c = _t(db), _t(db), _t(db)
    fam.link_children(db, T, str(a.id), [b.id], ME)          # set child
    fam.set_parent(db, T, str(c.id), a.id, ME)               # set parent (from the child)
    new = fam.create_child(db, T, str(a.id), "part two", None, None, ME)["name"]
    block = fam.block(db, T, a)
    assert [r["name"] for r in block["children"]] == [str(b.id), str(c.id), new]
    assert all(_stamped(r) for r in block["children"])
    assert _stamped(fam.block(db, T, b)["parent"])


def test_links_made_before_stamps_use_what_the_ticket_recorded(db):
    """qa5: a link from before stamps still says who/when where the tickets record it: a raised ticket was linked
    by its raiser as it was made; a later link has its time from the activity log; nothing when neither is known."""
    inc = _t(db)
    prb = _t(db, "problem", linked_incident_ids=f"[{inc.id}]")  # no stamp, no log: unknown
    chg = _t(db, "change", origin_ticket_id=inc.id, origin_process="incident", raised_by=ME)  # raised from inc
    logged = _t(db, "problem", linked_incident_ids=f"[{inc.id}]")
    db.add(HDTicketActivity(tenant_id=T, ticket_id=logged.id, action=f"linked incident #{inc.id}"))
    db.add(HDTicketParentLink(tenant_id=T, child_id=chg.id, parent_id=inc.id, created_by=None))
    db.commit()
    unknown = _rel(db, prb)["incidents"][0]
    assert "linked_by_name" not in unknown and "linked_at" not in unknown
    for ref in (fam.block(db, T, chg)["parent"], _rel(db, logged)["incidents"][0]):  # the time is known, not who
        assert "linked_by_name" not in ref and ref["linked_at"].endswith("Z")
    assert _stamped(_rel(db, chg)["origin"])
    assert _stamped(next(c for c in _rel(db, inc)["changes"] if c["name"] == str(chg.id)))
