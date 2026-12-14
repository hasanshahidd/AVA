"""AI Observability: a PC whose new agent checks in but has sent no AI history yet is listed as "waiting for the
first AI read" (the page is never blank while data is on its way); it drops off once its history arrives, when the
agent is old, offline or revoked, and other tenants' PCs never show."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import ComplianceAgent, ITAsset, Tenant
from grc.modules.ai_observability import stats
from grc.modules.ai_observability.models import AiObsSource

NOW = datetime(2026, 12, 14, 11, 0, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, ITAsset, ComplianceAgent, AiObsSource):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email="a@bank.local", settings={}),
               Tenant(id=2, name="Bank B", slug="bank-b", primary_contact_email="b@bank.local", settings={})])
    names = {1: "PC-NEW", 2: "PC-HAS-DATA", 3: "PC-OLD-AGENT", 4: "PC-OFFLINE", 5: "PC-REVOKED", 6: "PC-OTHER-BANK"}
    s.add_all([ITAsset(id=i, tenant_id=2 if i == 6 else 1, name=n, host_name=n, asset_type="infrastructure") for i, n in names.items()])

    def agent(i, asset, created, beat, status="active", tenant=1):
        return ComplianceAgent(id=i, tenant_id=tenant, asset_id=asset, agent_name=names[asset], hostname=names[asset],
                               status=status, agent_version="1.4.8", created_at=created, enrolled_at=created,
                               last_heartbeat_at=beat)
    s.add_all([agent(1, 1, NOW - timedelta(minutes=10), NOW - timedelta(minutes=1)),
               agent(2, 2, NOW - timedelta(minutes=10), NOW - timedelta(minutes=1)),
               agent(3, 3, NOW - timedelta(days=3), NOW - timedelta(minutes=1)),
               agent(4, 4, NOW - timedelta(hours=2), NOW - timedelta(hours=1)),
               agent(5, 5, NOW - timedelta(minutes=10), NOW - timedelta(minutes=1), status="revoked"),
               agent(6, 6, NOW - timedelta(minutes=10), NOW - timedelta(minutes=1), tenant=2)])
    s.add(AiObsSource(id=1, tenant_id=1, fingerprint="f", service_name="claude-code", host_asset_id=2, first_seen=NOW, last_seen=NOW))
    s.commit()
    yield s
    s.close()


def test_only_a_new_checking_in_pc_without_ai_history_is_waiting(db):
    rows = stats.waiting_pcs(db, 1, now=NOW)
    assert [r["name"] for r in rows] == ["PC-NEW"]
    assert rows[0]["host_id"] == 1 and rows[0]["installed_at"].startswith("2026-12-14T10:50")


def test_it_drops_off_once_its_history_arrives(db):
    db.add(AiObsSource(id=2, tenant_id=1, fingerprint="g", service_name="codex", host_asset_id=1, first_seen=NOW, last_seen=NOW))
    db.commit()
    assert stats.waiting_pcs(db, 1, now=NOW) == []


def test_other_tenants_pcs_never_show(db):
    assert [r["name"] for r in stats.waiting_pcs(db, 2, now=NOW)] == ["PC-OTHER-BANK"]
