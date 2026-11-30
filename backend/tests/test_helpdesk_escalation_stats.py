"""r13: the Escalation rules page KPI strip — each number equals its drill list."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-escalation-stats")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDClusterSuggestion, HDEscalationFiring, HDEscalationRule, HDTicket, HDTicketPriority, HDTicketStatus,
    Team, Tenant,
)
from grc.modules.helpdesk_native import escalation_stats as es

NOW = datetime(2026, 11, 30, 12, 0)
D = timedelta(days=1)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, HDTicketStatus, HDTicketPriority, HDTicket, HDEscalationRule,
              HDEscalationFiring, HDClusterSuggestion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Acme", slug="acme"), Tenant(id=2, name="Other", slug="other")])
    s.commit()
    yield s
    s.close()


def _t(db, subject, tid=1):
    t = HDTicket(tenant_id=tid, subject=subject, status_category="Open", process="incident", created_at=NOW - 3 * D)
    db.add(t)
    db.flush()
    return t


def test_counts_match_records_and_window(db):
    on = HDEscalationRule(tenant_id=1, name="Warn lead at 80%", enabled=True, sort_order=10,
                          condition_type="sla_elapsed_pct", condition_value=80)
    off = HDEscalationRule(tenant_id=1, name="Off rule", enabled=False, sort_order=20,
                           condition_type="breached", condition_value=0)
    db.add_all([on, off])
    db.flush()
    a, b, c, d, other = _t(db, "VPN down"), _t(db, "Printer"), _t(db, "Old one"), _t(db, "Warned only"), _t(db, "X", 2)
    db.add_all([
        HDEscalationFiring(tenant_id=1, ticket_id=a.id, key="breach", created_at=NOW - D),
        HDEscalationFiring(tenant_id=1, ticket_id=a.id, key=f"rule:{on.id}", rule_id=on.id, created_at=NOW - 2 * D),
        HDEscalationFiring(tenant_id=1, ticket_id=b.id, key=f"rule:{on.id}", rule_id=on.id, created_at=NOW - D),
        HDEscalationFiring(tenant_id=1, ticket_id=c.id, key="breach", created_at=NOW - 9 * D),  # outside 7 days
        HDEscalationFiring(tenant_id=1, ticket_id=d.id, key="warn1:resolution", created_at=NOW - D),  # a notice
        HDEscalationFiring(tenant_id=2, ticket_id=other.id, key="breach", created_at=NOW - D),  # other tenant
        HDClusterSuggestion(tenant_id=1, rule_id=on.id, ticket_id=b.id, member_ids=[a.id, b.id, c.id],
                            status="accepted", created_at=NOW - D),
        HDClusterSuggestion(tenant_id=1, rule_id=None, ticket_id=c.id, member_ids=[c.id], created_at=NOW - 8 * D),
    ])
    db.commit()

    out = es.stats(db, 1, now=NOW)

    assert out["rules_enabled"] == 1 and out["rules_total"] == 2
    esc = out["escalated"]
    assert esc["total"] == len(esc["records"]) == 2
    by = {r["subject"]: r for r in esc["records"]}
    assert set(by) == {"VPN down", "Printer"}
    assert by["VPN down"]["why"] == ["SLA tier escalation", "Warn lead at 80%"]
    out_ = out["outages"]
    assert out_["total"] == len(out_["records"]) == 1
    assert out_["records"][0] == {"name": str(b.id), "subject": "Printer", "incidents": 3, "status": "Declared",
                                  "rule": "Warn lead at 80%", "at": out_["records"][0]["at"]}


def test_empty_tenant(db):
    out = es.stats(db, 1, now=NOW)
    assert out["rules_enabled"] == 0 and out["escalated"]["total"] == 0 and out["outages"]["records"] == []
