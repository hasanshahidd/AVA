"""Round 13 production fixes: approval-pending gate (#14), relation tags on convert (#17), risk card and text
agree (#20), KB-capture counts resolution notes and reports its real outcome (#15)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r13-prod")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDCommunication, HDKBCaptureSettings, HDTicket, HDTicketComment, HDTicketKBLink
from grc.modules.helpdesk_native import change_risk_ai, convert, kb_capture, relations, resolution_gate

RESOLVED = SimpleNamespace(category="Resolved", label_agent="Resolved")
CLOSED = SimpleNamespace(category="Resolved", label_agent="Closed")
CANCELLED = SimpleNamespace(category="Resolved", label_agent="Cancelled")


# ─── #14: a pending approval blocks Resolve / Close, never Cancel ────────────
@pytest.mark.parametrize("state", ["pending", "pending_approval"])
def test_pending_approval_blocks_resolve_and_close(state):
    t = SimpleNamespace(approval_state=state)
    assert resolution_gate.approval_refusal(t, RESOLVED) == resolution_gate.NEEDS_DECISION
    assert resolution_gate.approval_refusal(t, CLOSED) == resolution_gate.NEEDS_DECISION
    assert resolution_gate.approval_refusal(t, CANCELLED) is None


@pytest.mark.parametrize("state", [None, "approved", "rejected", "withdrawn"])
def test_no_pending_approval_no_block(state):
    assert resolution_gate.approval_refusal(SimpleNamespace(approval_state=state), RESOLVED) is None


# ─── #17: relation tags ──────────────────────────────────────────────────────
def test_convert_to_problem_records_its_origin():
    src = SimpleNamespace(id=12, process="incident", subject="VPN down", description=None, priority_id=None,
                          impact="high", urgency="high", ci_id=None, business_service_id=None, department_id=None,
                          customer_id=None, contact=None, support_group_code=None, agent_group_id=None)
    p = convert.convert_payload(src, "problem")
    assert (p["origin_ticket_id"], p["origin_process"], p["linked_incident_ids"]) == (12, "incident", [12])


def test_related_tags_say_where_it_came_from():
    inc = SimpleNamespace(id=12)
    assert relations._converted(inc, SimpleNamespace(origin_ticket_id=12, process="change")) == "Change raised from #12"
    assert relations._converted(inc, SimpleNamespace(origin_ticket_id=12, process="problem")) == "Converted from #12"
    assert relations._converted(inc, SimpleNamespace(origin_ticket_id=99, process="change")) is None


# ─── #20: the risk words follow the stored values ────────────────────────────
def test_risk_text_matches_the_card():
    vals = {"impact": "High", "likelihood": "Low", "level": "High"}
    assert change_risk_ai.consistent("A medium impact change with medium likelihood.", vals) == \
        "A high impact change with low likelihood."
    assert change_risk_ai.consistent("Impact is medium; risk: low.", vals) == "Impact is high; risk: high."
    assert change_risk_ai.consistent("Touches the core switch.", vals) == "Touches the core switch."


# ─── #15: resolution notes count as agent work; real outcome ─────────────────
@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDCommunication, HDTicketComment, HDTicketKBLink):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _ticket(db, notes, code="Solved (permanently)"):
    t = HDTicket(tenant_id=1, subject="Printer jams", resolution_code=code, resolution_details=notes)
    db.add(t)
    db.commit()
    return t


SETTINGS = HDKBCaptureSettings(tenant_id=1, min_agent_replies=1, skip_codes=["Cancelled by requester"])


def test_resolution_notes_count_as_agent_work(db):
    t = _ticket(db, "<p>Cleared the jam and replaced the worn roller in tray 2.</p>")
    assert kb_capture.skip_reason(db, 1, t, SETTINGS) is None


def test_thin_notes_and_no_replies_are_skipped_with_the_reason(db):
    t = _ticket(db, "done")
    assert kb_capture.skip_reason(db, 1, t, SETTINGS) == "Fewer than 1 agent reply or notes"


def test_skipped_code_says_so(db):
    t = _ticket(db, "<p>Requester withdrew the request before we started.</p>", code="Cancelled by requester")
    assert "set to be skipped" in kb_capture.skip_reason(db, 1, t, SETTINGS)


# ─── #27: an approved RCA becomes the article, section by section ────────────
def test_rca_article_has_every_section():
    from grc.modules.helpdesk_native import kb_draft
    t = SimpleNamespace(symptom="Redis refuses connections", description=None, subject="Redis down",
                        workaround="Fail over to the replica")
    report = {"probable_cause": {"statement": "maxclients reached after the pool leak"},
              "fix_steps": [{"action": "Raise maxclients", "kind": "configuration", "command": "CONFIG SET maxclients 20000"},
                            {"action": "Patch the pool leak", "kind": "command", "command": ""},
                            {"action": "Check connected_clients stays under 5000", "kind": "verification", "command": ""}]}
    body = kb_draft.rca_content(t, report, "Connection pool leak exhausted maxclients")
    assert [l for l in body.splitlines() if l.startswith("## ")] == \
        ["## Symptom", "## Root cause", "## Workaround", "## Fix steps", "## Verification"]
    assert "Connection pool leak exhausted maxclients" in body          # the APPROVED cause wins
    assert "1. Raise maxclients `CONFIG SET maxclients 20000`\n2. Patch the pool leak" in body
    assert "1. Check connected_clients stays under 5000" in body
    assert kb_draft.rca_content(t, {}, None) is None                     # nothing to say: no article from it


# ─── #24: a "cause" that only repeats the symptom is not a cause ─────────────
def test_rca_cause_that_restates_the_symptom_is_flagged():
    from grc.modules.helpdesk_native.rca.rca import report
    said = "Users cannot log in to the core banking portal since 09:00"
    assert report.restates_symptom("Users cannot log in to the core banking portal", said)
    assert not report.restates_symptom("The LDAP bind certificate expired at 08:58, so authentication fails", said)
    assert not report.restates_symptom("Portal down", "")  # nothing to compare with: left alone
