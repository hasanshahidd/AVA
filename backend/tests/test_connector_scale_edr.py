"""EDR / SIEM per-device reads at bank scale: one sync reads a bounded share of the per-agent calls, says so on the
sync history ("read N of M this sync; the rest follow next sync"), and the next sync continues from the cursor.
An agent not read this sync keeps what its asset holds. Raw report pages are converted as they arrive."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-scale-edr")

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import _device_reports as rep
from grc.modules.connectors.providers import crowdstrike, wazuh
from grc.modules.connectors.providers.sentinelone import SentinelOneAdapter
from grc.modules.connectors.providers.trend_vision_one import TrendVisionOneAdapter
from grc.modules.connectors.providers.wazuh import WazuhAdapter
from grc.services import connector_asset

from tests.vendor_mock import VendorMock, basic, bearer, header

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


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(wazuh, "_THROTTLE", rep.Throttle(per_minute=60_000))
    from grc.modules.pentest import service
    monkeypatch.setattr(service, "_write_rows", lambda db, tid, aid, rows: len(rows))
    monkeypatch.setattr(service, "_close_fixed_agent_findings", lambda *a, **k: 0)
    monkeypatch.setattr(connector_asset, "_close_all_from", lambda *a: None)
    monkeypatch.setattr(connector_asset, "_register_state", lambda *a: ({}, set()))


@pytest.fixture()
def one_per_sync(monkeypatch):
    """The per-item budget spent after one item (instead of ITEM_SECONDS)."""
    real = rep.rotation
    monkeypatch.setattr(rep, "rotation", lambda *a, **k: real(*a, **{**k, "max_items": 1}))


# ─── Wazuh: SCA per agent ───────────────────────────────────────────────────

AGENTS = [{"id": "000", "name": "wazuh-manager", "status": "active"},
          {"id": "001", "name": "web01", "ip": "10.1.0.5", "status": "active", "lastKeepAlive": NOW},
          {"id": "002", "name": "web02", "ip": "10.1.0.6", "status": "active", "lastKeepAlive": NOW}]


def _wazuh_mock(monkeypatch, scores):
    m = VendorMock("wazuh.example.com", "idx.example.com")
    m.route("POST", "/security/user/authenticate", auth=basic("wazuh-wui", "pw"), reply={"data": {"token": "jw"}})
    m.route("GET", "/agents", auth=bearer("jw"), query={"limit", "offset"},
            reply=lambda r: {"data": {"affected_items": AGENTS if r.query["offset"] == "0" else []}})
    m.route("GET", r"/sca/(\d+)", auth=bearer("jw"), reply=lambda r: {"data": {"affected_items": [
        {"policy_id": "cis", "name": "CIS Ubuntu", "score": scores[r.match.group(1)], "pass": 1, "fail": 1}]}})
    m.route("GET", r"/experimental/syscollector/\w+", auth=bearer("jw"), query={"offset", "limit"},
            reply={"data": {"affected_items": [], "total_affected_items": 0}})
    m.route("POST", "/wazuh-alerts-\\*/_search", auth=basic("admin", "ipw"), json={"query"},
            reply={"hits": {"hits": []}})
    m.route("POST", "/wazuh-states-vulnerabilities-\\*/_search", auth=basic("admin", "ipw"), query={"scroll"},
            json={"query", "size"}, reply={"_scroll_id": "s1", "_shards": {"total": 1}, "hits": {"hits": []}})
    m.route("DELETE", "/_search/scroll", auth=basic("admin", "ipw"), reply={"succeeded": True})
    m.start(monkeypatch)
    return m


def _wazuh_sync(monkeypatch, db, scores, cursors):
    m = _wazuh_mock(monkeypatch, scores)
    try:
        ad = WazuhAdapter(console_url="https://wazuh.example.com:55000",
                          credentials={"username": "wazuh-wui", "password": "pw", "indexer_password": "ipw"},
                          config={"indexer_url": "https://idx.example.com:9200"})
        ad.cursors = cursors
        conn = SimpleNamespace(id=7, tenant_id=1, category="siem", integration_type="wazuh", provider_config={},
                               last_sync_at=None)
        res = sync_runner._dispatch_sync(ad, conn, db)
    finally:
        m.stop()
    assert res.success, res.errors
    return res, ad, {a.host_name: a.platform_properties["connector_wazuh"]["data"] for a in db.query(ITAsset)}


def test_wazuh_sca_reads_a_share_per_sync_and_unread_agents_keep_their_score(monkeypatch, db):
    _, _, data = _wazuh_sync(monkeypatch, db, {"001": 55, "002": 80}, {})           # everything fits: one sync
    assert (data["web01"]["sca_score"], data["web02"]["sca_score"]) == (55, 80)

    real = rep.rotation
    monkeypatch.setattr(rep, "rotation", lambda *a, **k: real(*a, **{**k, "max_items": 1}))
    res, ad, data = _wazuh_sync(monkeypatch, db, {"001": 40, "002": 30}, {})
    assert res.details["extra_reads"]["sca per agent"] == "read 1 of 2 this sync; the rest follow next sync"
    assert ad.cursors["sca per agent"] == "001"
    assert data["web01"]["sca_score"] == 40
    assert data["web02"]["sca_score"] == 80 and data["web02"]["agent_status"] == "active"   # kept, not wiped

    res, ad, data = _wazuh_sync(monkeypatch, db, {"001": 40, "002": 30}, dict(ad.cursors))  # continues at 002
    assert data["web02"]["sca_score"] == 30
    assert ad.cursors["sca per agent"] == "002"


def test_wazuh_pre_48_cves_per_agent_unread_agents_are_not_read_as_clean(monkeypatch, one_per_sync):
    ad = WazuhAdapter(console_url="https://w", credentials={"password": "pw"})
    ad.read_notes = {}
    monkeypatch.setattr(ad, "_scroll", lambda index: (_ for _ in ()).throw(LookupError(index)))
    monkeypatch.setattr(ad, "_pages", lambda path, limit: [{"cve": "CVE-2026-1", "name": "x"}])
    rows = ad._vulnerabilities(["001", "002"])
    assert {r["agent_id"] for r in rows} == {"001"} and ad._vuln_read == {"001"}
    assert ad.read_notes["vulnerabilities per agent"].startswith("read 1 of 2")


def test_wazuh_syscollector_per_agent_fallback_rotates(monkeypatch, one_per_sync):
    ad = WazuhAdapter(console_url="https://w", credentials={"password": "pw"})
    ad.read_notes, inv = {}, {}
    monkeypatch.setattr(ad, "_pages", lambda path, limit: [{"name": path}])
    read = ad._inventory_per_agent(["packages", "ports"], ["002", "001"], inv)
    assert read == {"001"} and set(inv["packages"]) == {"001"} and set(inv["ports"]) == {"001"}
    assert ad.read_notes["syscollector per agent"].startswith("read 1 of 2")
    assert ad.cursors == {"syscollector per agent": "001"}


# ─── SentinelOne: per-agent applications when the fleet export is gone ──────

def test_sentinelone_per_agent_applications_rotate(monkeypatch, one_per_sync):
    auth = header("Authorization", "ApiToken t")
    m = VendorMock("s1.example.com")
    m.route("GET", "/web/api/v2.1/agents", auth=auth, query={"limit", "cursor"},
            reply={"data": [{"id": "a1", "computerName": "pc1"}, {"id": "a2", "computerName": "pc2"}],
                   "pagination": {}})
    m.route("GET", "/web/api/v2.1/installed-applications", auth=auth, reply=(410, {"errors": ["gone"]}))
    m.route("GET", "/web/api/v2.1/agents/applications", auth=auth, required={"ids"},
            reply=lambda r: {"data": [{"name": f"app-{r.query['ids']}", "version": "1"}]})
    m.start(monkeypatch)
    try:
        ad = SentinelOneAdapter(console_url="https://s1.example.com", credentials={"api_token": "t"})
        devs = {d.device_id: d for d in ad.fetch_devices()}
        assert [p["name"] for p in devs["a1"].software] == ["app-a1"] and not devs["a1"].partial
        assert devs["a2"].software is None and devs["a2"].partial          # its turn is the next sync
        assert ad.read_notes["installed applications per agent"].startswith("read 1 of 2")
        ad2 = SentinelOneAdapter(console_url="https://s1.example.com", credentials={"api_token": "t"})
        ad2.cursors = dict(ad.cursors)
        devs = {d.device_id: d for d in ad2.fetch_devices()}
        assert [p["name"] for p in devs["a2"].software] == ["app-a2"] and devs["a1"].software is None
    finally:
        m.stop()


# ─── Trend Vision One: endpoint details ─────────────────────────────────────

class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def test_trend_endpoint_details_rotate_and_unread_endpoints_are_partial(monkeypatch, one_per_sync):
    from grc.modules.connectors.providers import trend_vision_one
    ad = TrendVisionOneAdapter(console_url="https://api.xdr.trendmicro.com", credentials={"api_token": "t"})
    monkeypatch.setattr(trend_vision_one.requests, "get", lambda url, **k: _Resp(200, {"description": url[-2:]}))
    rows = [{"agentGuid": "g2", "endpointName": "b"}, {"agentGuid": "g1", "endpointName": "a"}]
    out = ad._with_details(rows)
    assert ad._details_read == {"g1"} and out[1]["description"] == "g1" and "description" not in out[0]
    assert ad.read_notes["endpoint details"].startswith("read 1 of 2")


def test_trend_local_apps_rotate_and_devices_keep_their_other_programs(one_per_sync):
    from grc.modules.connectors.base import EndpointDevice
    apps = [{"id": "p1", "name": "7-Zip"}, {"id": "p2", "name": "PuTTY"}]

    def items(url, params, limit, action):
        if url.endswith("/attackSurfaceLocalApps"):
            return apps
        if "/attackSurfaceLocalApps/" in url:
            return [{"name": "ws1", "installedFilePath": url.split("/")[-2]}]
        raise RuntimeError("Trend Vision One returned 403")    # no CREM licence for the other reports
    scopes = []
    cursors: dict = {}
    for _ in range(2):
        ad = TrendVisionOneAdapter(console_url="https://api.xdr.trendmicro.com", credentials={"api_token": "t"})
        ad.cursors, ad._items = cursors, items
        rep.start(ad)
        d = EndpointDevice(device_id="g1", host_name="ws1", raw={})
        ad._crem([d])
        assert d.partial and ad.read_notes["local applications per app"].startswith("read 1 of 2")
        assert "applications" not in d.raw.get("crem", {})      # a count over part of the apps: the earlier stays
        scopes.append((d.software_scope, [p["name"] for p in d.software]))
    assert scopes == [({"7-Zip"}, ["7-Zip"]), ({"PuTTY"}, ["PuTTY"])]


# ─── CrowdStrike: Spotlight / Discover pages converted as they arrive ──────

def test_crowdstrike_rows_are_converted_per_page():
    raw = {"id": "v1", "aid": "aid1", "status": "open", "created_timestamp": NOW, "description": "x" * 5000,
           "apps": [{"product_name_version": "Chrome 120", "vendor_normalized": "Google"}],
           "cve": {"id": "CVE-2026-1001", "base_score": 9.8, "severity": "CRITICAL", "exprt_rating": "CRITICAL",
                   "cisa_info": {"is_cisa_kev": True}, "references": ["r"] * 100}}
    row = crowdstrike._spotlight_row(raw)
    assert "description" not in row and row["aid"] == "aid1"
    app = crowdstrike._discover_row({"name": "Chrome", "host": {"aid": "aid1", "hostname": "x"}, "last_used_user_name": "bob"})
    assert app["host"] == {"aid": "aid1"} and "last_used_user_name" not in app
    d = SimpleNamespace(raw={}, agent_status=None, host_reads=None)
    crowdstrike._attach(d, None, [row], [app], True)
    assert d.vulnerabilities == [crowdstrike._spotlight_cve(raw)]                  # the register row is unchanged
    assert (d.raw["spotlight"]["kev_cves"], d.raw["spotlight"]["exprt_critical"]) == (1, 1)
    assert d.software[0]["name"] == "Chrome"
