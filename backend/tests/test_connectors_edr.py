"""Endpoint / EDR connectors: test_connection success/failure, one documented-shape
fetch per vendor mapped onto SecurityEvent, clean auth failures, and the sync
dispatcher handing EDR the same since-cursor as SIEM. No network."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.carbon_black import CarbonBlackAdapter
from grc.modules.connectors.providers.cortex_xdr import CortexXdrAdapter
from grc.modules.connectors.providers.crowdstrike import CrowdStrikeAdapter
from grc.modules.connectors.providers.cybereason import CybereasonAdapter
from grc.modules.connectors.providers.sophos_central import SophosCentralAdapter
from grc.modules.connectors.providers.trend_vision_one import TrendVisionOneAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.fake_http import FakeHTTP

SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture()
def http(monkeypatch):
    return FakeHTTP(monkeypatch)


# ─── CrowdStrike (migrated to Alerts API v2) ────────────────────────

def test_crowdstrike_uses_alerts_v2(http):
    http.route("post", "/oauth2/token", 201, {"access_token": "t", "expires_in": 1799})
    http.route("get", "/alerts/queries/alerts/v2", 200, {"resources": ["cid:1"]})
    http.route("post", "/alerts/entities/alerts/v2", 200, {"resources": [{
        "composite_id": "cid:1", "severity": 90, "severity_name": "Critical",
        "display_name": "Exploit of CVE-2021-34527", "description": "PrintNightmare spooler RCE",
        "created_timestamp": "2026-11-20T10:00:00Z",
        "device": {"hostname": "dc01", "local_ip": "10.0.0.2"}}]})
    a = CrowdStrikeAdapter(console_url=None, credentials={"client_id": "i", "client_secret": "s"})
    assert a.test_connection().success
    [e] = a.fetch_events(since=SINCE)
    assert (e.source_event_id, e.severity, e.affected_host, e.cve_ids) == ("cid:1", "critical", "dc01", ["CVE-2021-34527"])
    assert http.sent("get", "/alerts/queries")[1]["params"]["filter"] == "created_timestamp:>'2026-11-01T00:00:00Z'"
    assert http.sent("post", "/alerts/entities")[0]["json"] == {"composite_ids": ["cid:1"]}


def test_crowdstrike_bad_secret(http):
    http.route("post", "/oauth2/token", 401, {"errors": [{"message": "access denied"}]})
    assert not CrowdStrikeAdapter(console_url=None, credentials={"client_id": "i", "client_secret": "x"}).test_connection().success


# ─── Sophos Central ─────────────────────────────────────────────────

def _sophos():
    return SophosCentralAdapter(console_url=None, credentials={"client_id": "i", "client_secret": "s"})


def _sophos_auth(http, id_type="tenant"):
    http.route("post", "id.sophos.com/api/v2/oauth2/token", 200, {"access_token": "t", "expires_in": 3600})
    http.route("get", "/whoami/v1", 200, {"id": "ten-1", "idType": id_type,
                                         "apiHosts": {"dataRegion": "https://api-eu02.central.sophos.com"}})


def test_sophos_connect_and_fetch(http):
    _sophos_auth(http)
    http.pages("get", "api-eu02.central.sophos.com/siem/v1/alerts",
               {"has_more": True, "next_cursor": "c2", "items": [{
                   "id": "al-1", "severity": "high", "type": "Event::Endpoint::Threat::Detected",
                   "threat": "Troj/Exploit-CVE-2017-11882", "location": "fin-pc-07",
                   "created_at": "2026-11-26T09:00:00.000Z", "description": "Malware detected",
                   "data": {"source_info": {"ip": "10.2.0.7"}}}]},
               {"has_more": False, "items": [{"id": "al-2", "severity": "low", "location": "x"}]})
    a = _sophos()
    assert a.test_connection().success
    events = a.fetch_events(since=SINCE)
    assert [e.source_event_id for e in events] == ["al-1", "al-2"]
    e = events[0]
    assert (e.severity, e.affected_host, e.affected_ip, e.cve_ids) == ("high", "fin-pc-07", "10.2.0.7", ["CVE-2017-11882"])
    calls = http.sent("get", "/siem/v1/alerts")
    assert calls[0]["headers"]["X-Tenant-ID"] == "ten-1"
    assert calls[1]["params"] == {"limit": 1000, "cursor": "c2"}
    # SIEM API serves only 24h: an older cursor is clamped.
    assert calls[0]["params"]["from_date"] > SINCE.timestamp()


def test_sophos_partner_credential_rejected(http):
    _sophos_auth(http, id_type="partner")
    res = _sophos().test_connection()
    assert not res.success and "tenant level" in res.message


def test_sophos_bad_secret(http):
    http.route("post", "id.sophos.com", 400, {"error": "invalid_client"})
    assert not _sophos().test_connection().success


# ─── Palo Alto Cortex XDR ───────────────────────────────────────────

def _xdr(key_type="advanced"):
    return CortexXdrAdapter(console_url="https://api-acme.xdr.us.paloaltonetworks.com",
                            credentials={"api_key_id": "7", "api_key": "secret"},
                            config={"key_type": key_type})


def test_cortex_connect_and_fetch(http):
    http.pages("post", "/public_api/v1/alerts/get_alerts",
               {"reply": {"total_count": 1, "alerts": []}},
               {"reply": {"total_count": 1, "result_count": 1, "alerts": [{
                   "alert_id": "55", "name": "Exploitation of CVE-2023-23397", "severity": "high",
                   "host_name": "mail01", "host_ip": ["10.3.0.4"], "creation_time": 1763632800000,
                   "description": "Outlook NTLM leak"}]}})
    a = _xdr()
    assert a.test_connection().success
    [e] = a.fetch_events(since=SINCE)
    assert (e.source_event_id, e.severity, e.affected_host, e.affected_ip, e.cve_ids) == (
        "55", "high", "mail01", "10.3.0.4", ["CVE-2023-23397"])
    sent = http.sent("post", "get_alerts")
    hdr = sent[1]["headers"]
    assert hdr["x-xdr-auth-id"] == "7" and len(hdr["x-xdr-nonce"]) == 64 and hdr["Authorization"] != "secret"
    assert sent[1]["json"]["request_data"]["filters"][0]["value"] == int(SINCE.timestamp() * 1000)


def test_cortex_standard_key_and_auth_failure(http):
    http.route("post", "get_alerts", 401, {"reply": {"err_msg": "unauthorized"}})
    res = _xdr("standard").test_connection()
    assert not res.success and "rejected" in res.message
    assert http.calls[0][2]["headers"]["Authorization"] == "secret"


# ─── Carbon Black Cloud ─────────────────────────────────────────────

def _cb():
    return CarbonBlackAdapter(console_url="https://defense.conferdeploy.net",
                              credentials={"api_id": "ID", "api_secret": "SEC"}, config={"org_key": "ORG1"})


def test_carbon_black_connect_and_fetch(http):
    http.pages("post", "/api/alerts/v7/orgs/ORG1/alerts/_search",
               {"num_found": 1, "results": []},
               {"num_found": 1, "results": [{
                   "id": "cb-1", "severity": 8, "reason": "Exploit of CVE-2022-30190 (Follina) via msdt.exe",
                   "type": "CB_ANALYTICS", "device_name": "hr-lt-3", "device_internal_ip": "10.4.0.3",
                   "backend_timestamp": "2026-11-20T10:00:00.000Z"}]})
    a = _cb()
    assert a.test_connection().success
    [e] = a.fetch_events(since=SINCE)
    assert (e.severity, e.affected_host, e.affected_ip, e.cve_ids) == ("high", "hr-lt-3", "10.4.0.3", ["CVE-2022-30190"])
    sent = http.sent("post", "_search")[1]
    assert sent["headers"]["X-Auth-Token"] == "SEC/ID"
    assert sent["json"]["time_range"]["start"] == "2026-11-01T00:00:00Z"


def test_carbon_black_auth_failure(http):
    http.route("post", "_search", 401, None, text="")
    with pytest.raises(RuntimeError, match="rejected"):
        _cb().fetch_events()


# ─── Trend Micro Vision One ─────────────────────────────────────────

def _v1():
    return TrendVisionOneAdapter(console_url="https://api.eu.xdr.trendmicro.com", credentials={"api_token": "tok"})


def test_vision_one_connect_and_fetch(http):
    http.route("get", "/v3.0/healthcheck/connectivity", 200, {"status": "available"})
    http.pages("get", "/v3.0/workbench/alerts",
               {"items": [{"id": "WB-1", "model": "Possible CVE-2023-4966 exploitation", "severity": "critical",
                           "createdDateTime": "2026-11-20T10:00:00Z", "description": "Citrix",
                           "impactScope": {"entities": [
                               {"entityType": "account", "entityValue": "bob"},
                               {"entityType": "host", "entityValue": {"name": "ns01", "ips": ["10.5.0.1"]}}]}}],
                "nextLink": "https://api.eu.xdr.trendmicro.com/v3.0/workbench/alerts?skipToken=2"},
               {"items": [{"id": "WB-2", "model": "Suspicious PowerShell", "severity": "medium"}]})
    a = _v1()
    assert a.test_connection().success
    events = a.fetch_events(since=SINCE)
    assert [e.source_event_id for e in events] == ["WB-1", "WB-2"]
    assert (events[0].affected_host, events[0].affected_ip, events[0].cve_ids) == ("ns01", "10.5.0.1", ["CVE-2023-4966"])
    assert http.sent("get", "/workbench/alerts")[1]["params"] is None  # nextLink carries the query


def test_vision_one_auth_failure(http):
    http.route("get", "/healthcheck/connectivity", 401, {"error": {"code": "InvalidCredentials"}})
    assert not _v1().test_connection().success


# ─── Cybereason ─────────────────────────────────────────────────────

def _cr():
    return CybereasonAdapter(console_url="https://acme.cybereason.net", credentials={"username": "api", "password": "p"})


def test_cybereason_connect_and_fetch(http):
    http.route("post", "/login.html", 200, None, text="<html>ok</html>")
    http.route("post", "/rest/detection/inbox", 200, {"malops": [
        {"guid": "11.2", "displayName": "powershell.exe", "severity": "High", "lastUpdateTime": 2,
         "creationTime": 1763632800000, "detectionTypes": ["Fileless malware"],
         "machines": [{"displayName": "trader-ws-1", "guid": "m1"}]},
        {"guid": "11.3", "displayName": "CVE-2017-0144 EternalBlue", "lastUpdateTime": 1, "machines": []}]})
    a = _cr()
    assert a.test_connection().success
    events = a.fetch_events(since=SINCE)
    assert [e.source_event_id for e in events] == ["11.2", "11.3"]
    assert (events[0].severity, events[0].affected_host) == ("high", "trader-ws-1")
    assert events[1].severity == "high" and events[1].cve_ids == ["CVE-2017-0144"]
    assert http.sent("post", "/login.html")[0]["data"] == {"username": "api", "password": "p"}


def test_cybereason_bad_login_returns_login_page(http):
    http.route("post", "/login.html", 200, None, text="<html>login</html>")
    http.route("post", "/rest/detection/inbox", 200, None, text="<html>login</html>")
    res = _cr().test_connection()
    assert not res.success and "login failed" in res.message


# ─── Catalogue + dispatcher ─────────────────────────────────────────

def test_edr_catalogue_has_eight_non_beta():
    edr = [m for m in PROVIDER_REGISTRY.values() if m.category == "edr" and not m.internal]
    assert len(edr) >= 8 and not [m.provider for m in edr if m.beta]


def test_dispatch_gives_edr_the_since_cursor():
    seen = {}
    adapter = SimpleNamespace(run_sync=lambda **kw: seen.update(kw) or "ok")
    conn = SimpleNamespace(category="edr", last_sync_at=SINCE)
    assert sync_runner._dispatch_sync(adapter, conn, db=None) == "ok"
    assert seen == {"since": SINCE}
