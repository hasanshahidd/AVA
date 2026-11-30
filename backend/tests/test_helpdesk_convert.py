"""One-click convert (B13/B19): a ticket raises a Problem / Change pre-filled and
linked to it. Pure payload rules + an in-memory SQLite round trip."""
import os

os.environ.setdefault("SESSION_SECRET", "test-convert")

from types import SimpleNamespace

import pytest
from grc.models import HDTicketLinkStamp  # r14 G2: who-linked stamps
from fastapi import HTTPException

from grc.modules.helpdesk_native.convert import convert_payload


def _src(process, **kw):
    base = dict(id=7, process=process, subject="VPN drops", description="every hour",
                impact="high", urgency="medium", ci_id=3, business_service_id=None,
                department_id=None, customer_id=None, contact="", support_group_code=None,
                agent_group_id=None)
    return SimpleNamespace(**{**base, **kw})


def test_incident_to_problem_links_incident():
    p = convert_payload(_src("incident"), "problem")
    assert p["process"] == "problem"
    assert p["linked_incident_ids"] == [7]
    assert (p["subject"], p["impact"], p["urgency"], p["ci_id"]) == ("VPN drops", "high", "medium", 3)
    assert "contact" not in p and "change_type" not in p  # blanks / change-only fields skipped
    assert (p["origin_ticket_id"], p["origin_process"]) == (7, "incident")  # r13: Related "Converted from #7"


def test_problem_to_change_sets_origin():
    p = convert_payload(_src("problem"), "change")
    assert (p["origin_ticket_id"], p["origin_process"], p["process"]) == (7, "problem", "change")
    assert "linked_incident_ids" not in p


@pytest.mark.parametrize("process,target", [
    ("problem", "problem"), ("change", "problem"), ("change", "change"),
    ("service_request", "change"), ("incident", "bogus"),
])
def test_disallowed_conversions_raise_400(process, target):
    with pytest.raises(HTTPException) as e:
        convert_payload(_src(process), target)
    assert e.value.status_code == 400


def test_null_process_treated_as_incident():
    assert convert_payload(_src(None), "change")["origin_process"] == "incident"


# ─── DB round trip: create + link in one call, category mapped by key ─────────
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import (
    AuditLog, GRCUser, HDChangeCategory, HDTicketActivity, HDIncidentCategory, HDPriorityMatrix,
    HDProblemCategory, HDTicket, HDTicketPriority, HDTicketStatus,
)
from grc.modules.helpdesk_native.convert import convert_ticket

TENANT = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (HDTicket, HDTicketStatus, HDTicketPriority, HDPriorityMatrix, AuditLog, GRCUser,
              HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDTicketActivity, HDTicketLinkStamp):  # r13: convert logs activity
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_convert_incident_to_problem_and_change(db):
    db.add(HDTicketPriority(tenant_id=TENANT, name="P2 – High", level="High", code="P2"))
    inc_cat = HDIncidentCategory(tenant_id=TENANT, key="network/vpn", name="VPN", level="category")
    prb_cat = HDProblemCategory(tenant_id=TENANT, key="network/vpn", name="VPN", level="category")
    db.add_all([inc_cat, prb_cat]); db.flush()
    inc = HDTicket(tenant_id=TENANT, subject="VPN drops", description="hourly", process="incident",
                   impact="high", urgency="medium", incident_category_id=inc_cat.id)
    db.add(inc); db.commit()

    r = convert_ticket(db, TENANT, str(inc.id), "problem", "agent@x.com")
    prb = db.get(HDTicket, int(r["name"]))
    assert prb.process == "problem" and prb.subject == "VPN drops"
    assert prb.linked_incident_ids == f"[{inc.id}]"
    assert prb.problem_category_id == prb_cat.id
    assert prb.priority.name == "P2 – High"  # high x medium via the built-in matrix

    r2 = convert_ticket(db, TENANT, str(prb.id), "change", "agent@x.com")
    chg = db.get(HDTicket, int(r2["name"]))
    assert (chg.process, chg.origin_ticket_id, chg.origin_process) == ("change", prb.id, "problem")
    assert chg.approval_state == "draft"

    assert convert_ticket(db, TENANT + 1, str(inc.id), "problem")["ok"] is False  # cross-tenant
