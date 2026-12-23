"""Defender's extra reports (antivirus health, software inventory, open CVEs) land where the host agent puts
the same data: platform_properties.defender, detected_software_json and the vulnerability register.

Real HTTP against the strict vendor mock (an unknown path / query parameter fails the request), the real sync
runner and a real SQLAlchemy session. The register writer itself (_write_rows, Postgres-only) is captured.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-defender-extra-reads")

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.defender import DefenderAdapter
from grc.services import connector_asset

from tests.vendor_mock import VendorMock

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
MACHINES = [{"id": "m1", "computerDnsName": "ws1.bank.local", "lastIpAddress": "10.0.0.1", "osPlatform": "Windows11",
             "healthStatus": "Active", "lastSeen": NOW, "onboardingStatus": "Onboarded", "ipAddresses": []}]
AV = {"id": "x", "machineId": "m1", "computerDnsName": "ws1.bank.local", "avMode": "0",
      "avEngineVersion": "1.1.24090.11", "avSignatureVersion": "1.419.1", "avPlatformVersion": "4.18.24090.11",
      "avIsSignatureUpToDate": "False", "avIsEngineUpToDate": "True", "avIsPlatformUpToDate": "True",
      "avSignaturePublishTime": "2026-12-01T00:00:00Z", "dataRefreshTimestamp": "2026-12-11T00:00:00Z",
      "quickScanResult": "Completed", "quickScanTime": NOW, "fullScanResult": "Completed", "fullScanTime": NOW}
SOFTWARE = [{"deviceId": "m1", "softwareVendor": "google", "softwareName": "chrome", "softwareVersion": "120.0.1",
             "endOfSupportStatus": "None", "numberOfWeaknesses": 2},
            {"deviceId": "m1", "softwareVendor": "microsoft", "softwareName": "office", "softwareVersion": "16.0",
             "endOfSupportStatus": "EOS Version", "numberOfWeaknesses": 0}]
CVES = [{"id": "m1_chrome_CVE-2026-0001", "deviceId": "m1", "cveId": "CVE-2026-0001", "softwareVendor": "google",
         "softwareName": "chrome", "softwareVersion": "120.0.1", "vulnerabilitySeverityLevel": "High",
         "cvssScore": 9.8, "exploitabilityLevel": "ExploitIsPublic", "recommendedSecurityUpdate": "Update Chrome"},
        {"id": "m1_chrome_CVE-2026-0002", "deviceId": "m1", "cveId": "CVE-2026-0002", "softwareVendor": "google",
         "softwareName": "chrome", "softwareVersion": "120.0.1", "vulnerabilitySeverityLevel": "Medium"}]


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


@pytest.fixture()
def register(monkeypatch):
    """Capture what reaches the vulnerability register (the real writer needs Postgres)."""
    from grc.modules.pentest import service
    got = {"rows": [], "closed": [], "closed_all": []}
    monkeypatch.setattr(service, "_write_rows", lambda db, tid, aid, rows: got["rows"].extend(rows) or len(rows))
    monkeypatch.setattr(service, "_close_fixed_agent_findings", lambda *a, **k: got["closed"].append(a[2]) or 0)
    monkeypatch.setattr(connector_asset, "_close_all_from", lambda *a: got["closed_all"].append(a[2]))
    got["state"] = ({}, {})  # ({vid: status} already in the register, {CVE: another source's open finding})
    monkeypatch.setattr(connector_asset, "_register_state", lambda *a: got["state"])
    return got


def _mde(monkeypatch, *, software=True, cves=True):
    def auth(r):
        return r.headers.get("authorization") == "Bearer tok1"

    m = VendorMock("login.microsoftonline.com", "api.securitycenter.microsoft.com")
    m.route("POST", "/ten-1/oauth2/v2.0/token", reply=lambda r: {"token_type": "Bearer", "expires_in": 3599,
                                                                   "access_token": "tok1"})
    odata = {"$top", "$filter", "$orderby"}
    m.route("GET", "/api/alerts", auth=auth, query=odata, reply=lambda r: {"value": []})
    m.route("GET", "/api/machines", auth=auth, query=odata, reply=lambda r: {"value": MACHINES})
    m.route("GET", "/api/machineactions", auth=auth, query=odata, reply=lambda r: {"value": []})
    m.route("GET", "/api/deviceavinfo", auth=auth, query={"$top"}, reply=lambda r: {"value": [AV]})
    if software:  # without the route the mock answers 404, like an app that lacks Software.Read.All
        m.route("GET", "/api/machines/SoftwareInventoryByMachine", auth=auth, query={"pageSize"},
                reply=lambda r: {"value": SOFTWARE})
    if cves:
        m.route("GET", "/api/machines/SoftwareVulnerabilitiesByMachine", auth=auth, query={"pageSize"},
                reply=lambda r: {"value": CVES})
    m.start(monkeypatch)
    return m


def _sync(db):
    adapter = DefenderAdapter(console_url=None, credentials={"client_id": "app-1", "client_secret": "s"},
                              config={"tenant_id": "ten-1"})
    conn = SimpleNamespace(id=7, tenant_id=1, category="edr", integration_type="defender", provider_config={},
                           last_sync_at=None)
    return sync_runner._dispatch_sync(adapter, conn, db)


def test_defender_reports_land_where_the_agent_puts_them(monkeypatch, db, register):
    m = _mde(monkeypatch)
    try:
        res = _sync(db)
    finally:
        m.stop()
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    pp = a.platform_properties
    av = pp["defender"]                                         # the agent's block, same keys
    assert av["status"] == "discovered" and av["source"] == "connector"
    assert av["data"]["antivirus_enabled"] is True and av["data"]["signature_age_days"] == 10
    data = pp["connector_defender"]["data"]
    assert (data["av_signatures_current"], data["open_cves"], data["critical_cves"], data["programs"],
            data["end_of_support_programs"]) == ("False", 2, 1, 2, 1)
    names = {s["name"] for s in a.detected_software_json}
    assert {"Google Chrome", "Microsoft Office"} <= names
    assert all(s["source"] == "defender" for s in a.detected_software_json)
    rows = register["rows"]
    assert sorted(r["cve_id"] for r in rows) == ["CVE-2026-0001", "CVE-2026-0002"]
    assert {r["fields"]["source"] for r in rows} == {"connector:defender"}
    assert next(r for r in rows if r["cve_id"] == "CVE-2026-0001")["fields"]["severity"] == "critical"  # CVSS 9.8
    assert register["closed"] and res.details["extra_reads"]["vulnerabilities"] == "2 rows"
    assert res.details["assets"]["vulnerabilities"] == 2

    register["rows"].clear()                                    # same CVEs next sync: nothing rewritten
    m = _mde(monkeypatch)
    try:
        assert _sync(db).success
    finally:
        m.stop()
    assert register["rows"] == []


def test_a_refused_report_leaves_the_asset_as_it_was(monkeypatch, db, register):
    agent_sw = [{"name": "Google Chrome", "version": "121.0", "source": "registry"}]
    a = ITAsset(tenant_id=1, name="WS1", asset_type="workstation", host_name="ws1.bank.local",
                detected_software_json=agent_sw,
                platform_properties={"defender": {"status": "discovered", "data": {"antivirus_enabled": True,
                                                                                   "realtime_protection": False}}})
    db.add(a)
    db.commit()
    m = _mde(monkeypatch, software=True, cves=False)
    try:
        res = _sync(db)
    finally:
        m.stop()
    assert res.success, res.errors
    db.refresh(a)
    assert a.detected_software_json == agent_sw                 # the agent's list wins
    assert a.platform_properties["defender"]["data"] == {"antivirus_enabled": True, "realtime_protection": False}
    assert register["rows"] == [] and register["closed_all"] == []
    assert res.details["extra_reads"]["vulnerabilities"].startswith("not read")


def test_passive_defender_drops_only_the_block_it_wrote():
    from grc.modules.connectors.providers.defender import _av_block
    assert _av_block({**AV, "avMode": "1"}) == {"defender": None}   # another antivirus is primary: not measured
    mine = SimpleNamespace(platform_properties={"defender": {"status": "discovered", "source": "connector", "data": {}}})
    agent = SimpleNamespace(platform_properties={"defender": {"status": "discovered", "data": {"realtime_protection": True}}})
    connector_asset.land_host_reads(mine, {"defender": None})
    connector_asset.land_host_reads(agent, {"defender": None})
    assert "defender" not in mine.platform_properties and agent.platform_properties["defender"]["data"]


def test_an_analysts_decision_and_another_sources_cve_are_kept(db, register):
    from grc.modules.connectors.providers.defender import _cve
    a = ITAsset(tenant_id=1, name="WS1", asset_type="workstation")
    db.add(a)
    db.commit()
    cves = [_cve(c) for c in CVES]
    connector_asset.write_connector_vulns(db, tenant_id=1, provider="defender", label="Defender",
                                          batches=[(a, "ws1", cves)], complete=True)
    first = {r["cve_id"]: r["vid"] for r in register["rows"]}
    register["rows"].clear()
    a.platform_properties = {}                                  # force a rewrite
    agents = SimpleNamespace(status="open", source="agent:recon", seen_by=None)
    register["state"] = ({first["CVE-2026-0001"]: "risk_accepted"}, {"CVE-2026-0002": agents})
    connector_asset.write_connector_vulns(db, tenant_id=1, provider="defender", label="Defender",
                                          batches=[(a, "ws1", cves)], complete=True)
    (row,) = register["rows"]                                   # 0002 is the agent's already: not added twice
    assert row["cve_id"] == "CVE-2026-0001"
    assert "connector:defender" in agents.seen_by               # ... the connector is listed on it instead
    assert "status" not in row["fields"] and "severity" not in row["fields"]   # the decision stays


def test_an_empty_vulnerability_export_wipes_nothing(monkeypatch, db, register):
    global CVES
    saved, CVES = CVES, []
    try:
        m = _mde(monkeypatch)
        try:
            res = _sync(db)
        finally:
            m.stop()
    finally:
        CVES = saved
    assert res.details["extra_reads"]["vulnerabilities"].startswith("empty")
    assert register["closed_all"] == [] and register["rows"] == []


def test_the_sync_history_keeps_the_worst_events_when_there_are_many(monkeypatch):
    from grc.modules.connectors import base
    from grc.modules.connectors.base import SecurityEvent, SiemAdapter
    monkeypatch.setattr(base, "EVENTS_KEPT", 2)

    class Feed(SiemAdapter):
        provider = "x"

        def test_connection(self):
            return None

        def fetch_events(self, *, since=None, limit=500):
            return [SecurityEvent(source_event_id=str(i), severity=s, rule_name="r", timestamp=datetime(2026, 1, i + 1))
                    for i, s in enumerate(("low", "critical", "medium", "high"))]

    res = Feed(console_url=None, credentials={}, config={}).run_sync()
    assert [e["id"] for e in res.details["events"]] == ["1", "3"] and res.details["events_total"] == 4


def test_a_host_with_no_open_cves_left_closes_the_connectors_findings(db, register):
    a = ITAsset(tenant_id=1, name="WS1", asset_type="workstation",
                platform_properties={"connector_vulns": {"defender": {"digest": "old", "open": 2}}})
    db.add(a)
    db.commit()
    connector_asset.write_connector_vulns(db, tenant_id=1, provider="defender", label="Defender",
                                          batches=[(a, "ws1", [])], complete=True)
    assert register["closed_all"] == [a.id]
    register["closed_all"].clear()
    connector_asset.write_connector_vulns(db, tenant_id=1, provider="defender", label="Defender",  # cut short:
                                          batches=[(a, "ws1", [{"cve": "CVE-1"}])], complete=False)  # never close
    assert register["closed"] == [] and register["closed_all"] == []
