"""Portal priority: "Who is affected?" (impact) x "How urgent?" (urgency) -> the tenant's priority matrix.

All 9 answers map to the owner's workbook grid (sheet 07, P1 – Critical … P5 – Planning), the requester
preview says the same priority, and a portal submit stores exactly that priority. A cell an admin edits in
Governance -> Priority matrix wins over the workbook default (production had Low/Low set to P4).
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-portal-priority")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDPriorityMatrix, HDServiceLevelAgreement, HDServiceLevelPriority, HDSLATarget, HDTicket,
    HDTicketPriority, HDTicketStatus, Tenant,
)
from grc.modules.helpdesk_native import ai_assist, assignment, portal, sla, sla_unify, tickets

T = 1
# AVA_ServiceDesk_ITSM_enriched_v3.xlsx, sheet "07 – Priority Matrix" (impact, urgency) -> priority code
WORKBOOK = {
    ("high", "high"): "P1", ("high", "medium"): "P2", ("high", "low"): "P3",
    ("medium", "high"): "P2", ("medium", "medium"): "P3", ("medium", "low"): "P4",
    ("low", "high"): "P3", ("low", "medium"): "P4", ("low", "low"): "P5",
}
# portal words -> matrix level
AFFECTED = {"Just me": "low", "My team": "medium", "The whole branch or many people": "high"}
URGENCY = {"Whenever": "low", "Soon": "medium", "Right away": "high"}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, HDTicketStatus, HDTicket, HDTicketPriority, HDPriorityMatrix, HDSLATarget,
              HDServiceLevelAgreement, HDServiceLevelPriority):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=T, name="Acme", slug="acme"))
    s.commit()
    ids = sla_unify.ensure_canonical_priorities(s, T)  # P1 – Critical … P5 – Planning
    by_code = {sla_unify.code_for(n): i for n, i in ids.items()}
    # the workbook import stores the sheet's own capitalisation ("High"/"Low")
    for (imp, urg), code in WORKBOOK.items():
        s.add(HDPriorityMatrix(tenant_id=T, impact=imp.title(), urgency=urg.title(), priority_id=by_code[code]))
    s.commit()
    for mod in (sla_unify, portal):
        monkeypatch.setattr(mod, "tenant_id", lambda _db: T)
    monkeypatch.setattr(assignment, "auto_assign", lambda *a, **k: None)
    monkeypatch.setattr(sla, "recompute", lambda *a, **k: None)
    monkeypatch.setattr(ai_assist, "suggest_in_background", lambda *a, **k: None)
    for fn in ("_notify", "_event", "_emit"):
        monkeypatch.setattr(tickets, fn, lambda *a, **k: None)
    s.by_code = by_code
    yield s
    s.close()


def _expected(affected_word, urgency_word):
    return WORKBOOK[(AFFECTED[affected_word], URGENCY[urgency_word])]


@pytest.mark.parametrize("who", list(AFFECTED))
@pytest.mark.parametrize("when", list(URGENCY))
def test_portal_answers_map_to_the_matrix_and_submit_stores_it(db, who, when):
    code = _expected(who, when)
    imp, urg = AFFECTED[who], URGENCY[when]
    got = sla_unify.priority_preview(impact=imp, urgency=urg, process="incident", db=db, _=True)
    assert got["code"] == code and got["priority"] == sla_unify.NAMES[code]

    res = portal.create_request(portal.RequestCreate(subject=f"{who} / {when}", impact=imp, urgency=urg),
                                db=db, email="emp@acme.test", _=True)
    assert res["ok"]
    t = tickets._get_ticket(db, T, res["name"])
    assert t.priority_id == db.by_code[code]
    assert (t.impact, t.urgency) == (imp, urg)


def test_every_priority_is_reachable_from_the_portal(db):
    assert {_expected(w, u) for w in AFFECTED for u in URGENCY} == {"P1", "P2", "P3", "P4", "P5"}
    assert _expected("Just me", "Whenever") == "P5"
    assert _expected("The whole branch or many people", "Right away") == "P1"


def test_builtin_fallback_is_the_workbook_grid():
    for (imp, urg), code in WORKBOOK.items():
        assert sla_unify.code_for(tickets.priority_name_from_matrix(imp, urg)) == code


def test_an_admin_edited_cell_wins(db):
    cell = db.query(HDPriorityMatrix).filter(HDPriorityMatrix.impact == "Low", HDPriorityMatrix.urgency == "Low").one()
    cell.priority_id = db.by_code["P4"]  # what production's Governance -> Priority matrix says today
    db.commit()
    got = sla_unify.priority_preview(impact="low", urgency="low", process="service_request", db=db, _=True)
    assert got["code"] == "P4"


def test_unanswered_impact_has_no_priority(db):
    got = sla_unify.priority_preview(impact="", urgency="low", process="incident", db=db, _=True)
    assert got["priority"] is None
