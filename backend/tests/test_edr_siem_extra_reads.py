"""The extra per-device reports of the EDR and SIEM connectors land on the RIGHT existing asset (no duplicate),
their CVEs reach the vulnerability register as connector:<provider> linked to that asset, and report rows whose
device the device list does not hold are counted in the sync history (details["unmatched"]), never dropped.

One family each over real HTTP against the strict vendor mock (an unknown path answers 404, like a missing
permission): CrowdStrike (EDR: online state, Spotlight, Discover) and Wazuh (SIEM: syscollector bulk inventory,
the vulnerability state index). The register writer itself (Postgres-only) is captured.
"""
import os
import re

os.environ.setdefault("SESSION_SECRET", "test-edr-siem-extra-reads")

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import _device_reports, wazuh
from grc.modules.connectors.providers.crowdstrike import CrowdStrikeAdapter
from grc.modules.connectors.providers.wazuh import WazuhAdapter
from grc.services import connector_asset

from tests.vendor_mock import VendorMock, basic, bearer

NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    """Capture what reaches the vulnerability register, with the asset each row is linked to."""
    from grc.modules.pentest import service
    got = {"rows": []}
    monkeypatch.setattr(service, "_write_rows",
                        lambda db, tid, aid, rows: got["rows"].extend({**r, "asset_id": aid} for r in rows) or len(rows))
    monkeypatch.setattr(service, "_close_fixed_agent_findings", lambda *a, **k: 0)
    monkeypatch.setattr(connector_asset, "_close_all_from", lambda *a: None)
    monkeypatch.setattr(connector_asset, "_register_state", lambda *a: ({}, set()))
    return got


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(wazuh, "_THROTTLE", _device_reports.Throttle(per_minute=60_000))


def _conn(provider, category):
    return SimpleNamespace(id=7, tenant_id=1, category=category, integration_type=provider, provider_config={},
                           last_sync_at=None)


def _existing(db, **kw):
    a = ITAsset(tenant_id=1, name=kw["host_name"].upper(), asset_type="workstation", **kw)
    db.add(a)
    db.commit()
    return a


# ─── EDR: CrowdStrike ─────────────────────────────────────────────────

CS_HOSTS = [{"device_id": "aid1", "hostname": "ws2", "local_ip": "10.0.0.2", "platform_name": "Windows",
             "os_version": "Windows 11", "last_seen": NOW, "bios_manufacturer": "Dell Inc.", "bios_version": "1.2.3"},
            {"device_id": "aid9", "last_seen": NOW}]           # no name / IP / MAC / serial: nothing to match by
SPOTLIGHT = [
    {"id": "v1", "aid": "aid1", "status": "open", "created_timestamp": NOW,
     "apps": [{"product_name_version": "Chrome 120", "vendor_normalized": "Google"}],
     "cve": {"id": "CVE-2026-1001", "base_score": 9.8, "severity": "CRITICAL", "exprt_rating": "CRITICAL",
             "cisa_info": {"is_cisa_kev": True}},
     "remediation": {"entities": [{"action": "Update Google Chrome"}]}},
    {"id": "v2", "aid": "ghost", "status": "open", "cve": {"id": "CVE-2026-1002", "severity": "HIGH"}}]
DISCOVER = [{"id": "app1", "name": "Google Chrome", "vendor": "Google", "version": "120.0", "host": {"aid": "aid1"},
             "last_used_user_name": "bob"}]


def _cs_mock(monkeypatch):
    auth = bearer("t")
    m = VendorMock("api.crowdstrike.com")
    m.route("POST", "/oauth2/token", form={"client_id": None, "client_secret": None},
            reply=lambda r: (201, {"access_token": "t", "token_type": "bearer", "expires_in": 1799}))
    m.route("GET", "/alerts/queries/alerts/v2", auth=auth, query={"offset", "sort", "filter", "after"},
            required={"limit"}, reply={"meta": {"pagination": {"total": 0}}, "resources": []})
    m.route("GET", "/devices/queries/devices-scroll/v1", auth=auth, query={"limit", "offset", "sort", "filter"},
            reply={"meta": {"pagination": {"offset": "end", "total": 2}}, "resources": ["aid1", "aid9"]})
    m.route("POST", "/devices/entities/devices/v2", auth=auth, json={"ids"},
            reply=lambda r: {"resources": [h for h in CS_HOSTS if h["device_id"] in r.json["ids"]]})
    m.route("GET", "/devices/entities/online-state/v1", auth=auth, required={"ids"},
            reply={"resources": [{"id": "aid1", "state": "offline", "last_seen": NOW}]})
    m.route("GET", "/spotlight/combined/vulnerabilities/v1", auth=auth, required={"filter"},
            query={"facet", "limit", "after"}, reply={"resources": SPOTLIGHT, "meta": {"pagination": {}}})
    m.route("GET", "/discover/combined/applications/v1", auth=auth, required={"filter", "limit"}, query={"after"},
            reply={"resources": DISCOVER, "meta": {"pagination": {}}})
    m.start(monkeypatch)
    return m


def test_edr_reports_land_on_the_existing_asset_and_count_the_rest(monkeypatch, db, register):
    agent_host = _existing(db, host_name="ws2", ip_address="10.0.0.2")
    m = _cs_mock(monkeypatch)
    try:
        res = sync_runner._dispatch_sync(CrowdStrikeAdapter(console_url=None,
                                                            credentials={"client_id": "c", "client_secret": "s"}),
                                         _conn("crowdstrike", "edr"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1                               # matched by host name: no duplicate
    a = db.query(ITAsset).one()
    assert a.id == agent_host.id
    data = a.platform_properties["connector_crowdstrike"]["data"]
    assert (data["online_state"], data["critical_cves"], data["kev_cves"], data["applications"]) == (
        "offline", 1, 1, 1)
    assert a.platform_properties["connector_crowdstrike"]["agent_status"] == "offline"
    assert [s["name"] for s in a.detected_software_json] == ["Google Chrome"]          # Discover -> software
    assert "bob" not in str(a.detected_software_json) and "bob" not in str(a.platform_properties)
    assert a.platform_properties["firmware"]["data"]["bios"] == {"vendor": "Dell Inc.", "version": "1.2.3"}
    [row] = register["rows"]                                            # Spotlight -> the register
    assert (row["cve_id"], row["asset_id"], row["fields"]["source"]) == ("CVE-2026-1001", a.id, "connector:crowdstrike")
    assert res.details["unmatched"] == {"spotlight vulnerabilities": 1, "devices without an identity": 1}
    assert res.details["extra_reads"]["discover applications"] == "1 rows"


def test_edr_report_without_permission_changes_nothing(monkeypatch, db, register):
    _existing(db, host_name="ws2", ip_address="10.0.0.2",
              detected_software_json=[{"name": "Agent-read app", "source": "registry"}])
    m = _cs_mock(monkeypatch)
    m.routes = [r for r in m.routes if not re.search("spotlight|discover", r.pattern.pattern)]  # 404 = no scope
    try:
        res = sync_runner._dispatch_sync(CrowdStrikeAdapter(console_url=None,
                                                            credentials={"client_id": "c", "client_secret": "s"}),
                                         _conn("crowdstrike", "edr"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    a = db.query(ITAsset).one()
    assert [s["name"] for s in a.detected_software_json] == ["Agent-read app"]
    assert register["rows"] == []
    notes = res.details["extra_reads"]
    assert notes["spotlight vulnerabilities"].startswith("not read") and notes["discover applications"].startswith("not read")


# ─── SIEM: Wazuh ──────────────────────────────────────────────────────

AGENTS = [{"id": "000", "name": "wazuh-manager", "status": "active"},
          {"id": "001", "name": "web01", "ip": "10.1.0.5", "status": "active", "lastKeepAlive": NOW,
           "os": {"name": "Ubuntu", "version": "22.04"}}]
INVENTORY = {
    "hardware": [{"agent_id": "001", "board_serial": "BSN1", "cpu": {"name": "Xeon", "cores": 4, "mhz": 2400},
                  "ram": {"total": 8388608, "usage": 40}}],
    "packages": [{"agent_id": "001", "name": "openssl", "version": "3.0.2", "vendor": "Ubuntu", "format": "deb"},
                 {"agent_id": "077", "name": "curl", "version": "8.0"}],      # an agent the list does not hold
    "netiface": [{"agent_id": "001", "name": "eth0", "mac": "00:50:56:00:00:01", "state": "up"}],
    "netaddr": [{"agent_id": "001", "iface": "eth0", "proto": "ipv4", "address": "10.1.0.5"}],
}
VULN_DOCS = [{"_source": {"agent": {"id": "001"}, "package": {"name": "openssl", "version": "3.0.2"},
                          "vulnerability": {"id": "CVE-2026-2001", "severity": "High", "score": {"base": 7.5},
                                            "detected_at": NOW}}},
             {"_source": {"agent": {"id": "077"}, "package": {"name": "curl"},
                          "vulnerability": {"id": "CVE-2026-2002", "severity": "Medium"}}}]


def _wazuh_mock(monkeypatch):
    m = VendorMock("wazuh.example.com", "idx.example.com")
    m.route("POST", "/security/user/authenticate", auth=basic("wazuh-wui", "pw"), reply={"data": {"token": "jw"}})
    m.route("GET", "/agents", auth=bearer("jw"), query={"limit", "offset"},
            reply=lambda r: {"data": {"affected_items": AGENTS if r.query["offset"] == "0" else []}})
    m.route("GET", "/sca/001", auth=bearer("jw"), reply={"data": {"affected_items": [
        {"policy_id": "cis", "name": "CIS Ubuntu", "score": 55, "pass": 10, "fail": 8},
        {"policy_id": "unix", "name": "Unix audit", "score": 90, "pass": 9, "fail": 1}]}})
    for kind, rows in INVENTORY.items():
        m.route("GET", f"/experimental/syscollector/{kind}", auth=bearer("jw"), query={"offset", "limit"},
                reply={"data": {"affected_items": rows, "total_affected_items": len(rows)}})
    m.route("POST", "/wazuh-alerts-\\*/_search", auth=basic("admin", "ipw"), json={"query"},
            reply={"hits": {"hits": []}})
    m.route("POST", "/wazuh-states-vulnerabilities-\\*/_search", auth=basic("admin", "ipw"), query={"scroll"},
            json={"query", "size"}, reply={"_scroll_id": "s1", "_shards": {"total": 1}, "hits": {"hits": VULN_DOCS}})
    m.route("POST", "/_search/scroll", auth=basic("admin", "ipw"), json={"scroll_id"}, reply={"hits": {"hits": []}})
    m.route("DELETE", "/_search/scroll", auth=basic("admin", "ipw"), reply={"succeeded": True})
    m.start(monkeypatch)
    return m


def test_siem_reports_land_on_the_existing_asset_and_count_the_rest(monkeypatch, db, register):
    agent_host = _existing(db, host_name="web01", ip_address="10.1.0.5")
    m = _wazuh_mock(monkeypatch)
    try:
        ad = WazuhAdapter(console_url="https://wazuh.example.com:55000",
                          credentials={"username": "wazuh-wui", "password": "pw", "indexer_password": "ipw"},
                          config={"indexer_url": "https://idx.example.com:9200"})
        res = sync_runner._dispatch_sync(ad, _conn("wazuh", "siem"), db)
    finally:
        m.stop()
    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1
    a = db.query(ITAsset).one()
    assert a.id == agent_host.id
    pp = a.platform_properties
    data = pp["connector_wazuh"]["data"]
    assert (data["sca_policy"], data["sca_policies"], data["packages"], data["open_cves"]) == ("CIS Ubuntu", 2, 1, 1)
    assert [s["name"] for s in a.detected_software_json] == ["openssl"]                # syscollector packages
    assert pp["firmware"]["data"]["motherboard"]["serial"] == "BSN1"                    # the agent's blocks
    assert pp["memory"]["data"]["total_gb"] == 8.0 and pp["network"]["data"][0]["ipv4"] == ["10.1.0.5"]
    [row] = register["rows"]
    assert (row["cve_id"], row["asset_id"], row["fields"]["source"]) == ("CVE-2026-2001", a.id, "connector:wazuh")
    assert res.details["unmatched"] == {"syscollector packages": 1, "vulnerabilities": 1}
    assert res.details["extra_reads"]["syscollector hotfixes"].startswith("not read")   # no route: 404
