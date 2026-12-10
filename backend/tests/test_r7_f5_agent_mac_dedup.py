"""r7 #8 leftover: an endpoint agent must attach to the EXISTING asset for its
machine (matched MAC-first), not create a second 'Agentless' duplicate row.

Covers _reported_mac (MAC picked + normalised) and the dedup branch in
_upsert_asset_from_report: same MAC -> no new asset, different MAC -> new asset,
no MAC -> behaviour as today (hostname match / create)."""
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ComplianceAgent, ITAsset
import grc.routers.agents_router as ar


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    for t in (ITAsset.__table__, ComplianceAgent.__table__, AuditLog.__table__):
        t.create(eng, checkfirst=True)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _sweep_asset(db, mac):
    a = ITAsset(tenant_id=1, name="10.99.0.70", asset_type="infrastructure",
                ip_address="10.99.0.70", primary_mac=mac, origin_source="network_sweep",
                discovery_state="unmanaged")
    db.add(a); db.commit()
    return a


def _agent(db, hostname="agent01"):
    ag = ComplianceAgent(tenant_id=1, agent_name="linux agent", hostname=hostname,
                         status="pending", kind="single")
    db.add(ag); db.commit()
    return ag


def _net(mac, gateway=True):
    nic = {"name": "eth0", "mac": mac, "gateway": ["10.99.0.1"] if gateway else []}
    return {"network": {"status": "available", "data": {"interfaces": [nic]}}}


def test_reported_mac_normalises_and_prefers_gateway_nic():
    sections = {"network": {"data": {"interfaces": [
        {"name": "lo", "mac": "00:00:00:00:00:00", "gateway": []},
        {"name": "eth0", "mac": "EE-43-43-1E-19-29", "gateway": ["10.99.0.1"]},
    ]}}}
    assert ar._reported_mac(sections) == "ee:43:43:1e:19:29"
    assert ar._reported_mac({}) is None


def test_same_mac_attaches_to_existing_asset_no_duplicate(db, monkeypatch):
    sweep = _sweep_asset(db, "ee:43:43:1e:19:29")
    ag = _agent(db)
    # Agent reports the SAME machine, MAC in a different casing/format.
    monkeypatch.setattr(ar, "_parse_deep_sections", lambda body: _net("EE:43:43:1E:19:29"))
    body = ar.ReportIn(hostname="agent01", os_family="linux")
    aid = ar._upsert_asset_from_report(db, ag, body, datetime.utcnow())
    db.commit()
    assert aid == sweep.id
    assert db.query(ITAsset).count() == 1


def test_different_mac_creates_new_asset(db, monkeypatch):
    _sweep_asset(db, "ee:43:43:1e:19:29")
    ag = _agent(db, hostname="other-host")
    monkeypatch.setattr(ar, "_parse_deep_sections", lambda body: _net("11:22:33:44:55:66"))
    body = ar.ReportIn(hostname="other-host", os_family="linux")
    aid = ar._upsert_asset_from_report(db, ag, body, datetime.utcnow())
    db.commit()
    assert db.query(ITAsset).count() == 2
    new = db.get(ITAsset, aid)
    assert new.primary_mac == "11:22:33:44:55:66"


def test_no_mac_falls_back_to_hostname_match(db, monkeypatch):
    # No MAC reported: behaviour as today — matches the existing row by host_name.
    sweep = ITAsset(tenant_id=1, name="agent01", asset_type="infrastructure",
                    host_name="agent01", origin_source="network_sweep",
                    discovery_state="unmanaged")
    db.add(sweep); db.commit()
    ag = _agent(db)
    monkeypatch.setattr(ar, "_parse_deep_sections", lambda body: {})
    body = ar.ReportIn(hostname="agent01", os_family="linux")
    aid = ar._upsert_asset_from_report(db, ag, body, datetime.utcnow())
    db.commit()
    assert aid == sweep.id
    assert db.query(ITAsset).count() == 1


def test_agent_coverage_marks_the_sweep_row_of_an_agent_machine():
    """r8 port: a separate sweep row for an agent's machine reads 'Agent: <name>' (MAC first, IP only
    when the row has no MAC); the agent's own row and an unrelated host are not marked."""
    from types import SimpleNamespace
    from grc.routers.assets_router import _agent_coverage_for
    cov = {"asset_id": 7, "name": "DESKTOP-1"}
    index = ({"aa:bb:cc:dd:ee:ff": cov}, {"10.0.0.5": cov}, {7})
    row = lambda **kw: SimpleNamespace(**{"id": 1, "primary_mac": None, "ip_address": None, **kw})  # noqa: E731
    assert _agent_coverage_for(row(primary_mac="AA-BB-CC-DD-EE-FF"), index) == cov
    assert _agent_coverage_for(row(ip_address="10.0.0.5"), index) == cov
    assert _agent_coverage_for(row(primary_mac="11:22:33:44:55:66", ip_address="10.0.0.5"), index) is None
    assert _agent_coverage_for(row(id=7, ip_address="10.0.0.5"), index) is None
