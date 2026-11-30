"""SIEM connectors: test_connection success/failure, one documented-shape fetch per
vendor mapped onto SecurityEvent, and clean auth-failure errors. No network —
`requests` is replaced by tests/fake_http.FakeHTTP."""
from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.datadog_siem import DatadogSiemAdapter
from grc.modules.connectors.providers.elastic_security import ElasticSecurityAdapter
from grc.modules.connectors.providers.graylog import GraylogAdapter
from grc.modules.connectors.providers.qradar import QRadarAdapter
from grc.modules.connectors.providers.rapid7_insightidr import InsightIdrAdapter
from grc.modules.connectors.providers.sentinel import SentinelAdapter
from grc.modules.connectors.providers.sumo_logic import SumoLogicAdapter
from grc.modules.connectors.providers.wazuh import WazuhAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.fake_http import FakeHTTP

SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture()
def http(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    return FakeHTTP(monkeypatch)


# ─── Microsoft Sentinel ─────────────────────────────────────────────

def _sentinel():
    return SentinelAdapter(console_url=None, credentials={"client_id": "c", "client_secret": "s"},
                           config={"tenant_id": "t", "subscription_id": "sub", "resource_group": "rg",
                                   "workspace_name": "ws"})


def test_sentinel_connect_and_fetch(http):
    http.route("post", "login.microsoftonline.com/t/", 200, {"access_token": "tok", "expires_in": 3600})
    http.pages("get", "/Microsoft.SecurityInsights/incidents",
               {"value": []},
               {"value": [{"name": "inc-1", "properties": {
                   "title": "Exploit of CVE-2024-3400 on fw01", "severity": "High",
                   "createdTimeUtc": "2026-11-20T10:00:00Z", "description": "PAN-OS RCE",
                   "status": "New"}}],
                "nextLink": "https://management.azure.com/x/Microsoft.SecurityInsights/incidents?page=2"},
               {"value": [{"name": "inc-2", "properties": {"title": "Brute force", "severity": "Low",
                                                           "createdTimeUtc": "2026-11-21T10:00:00Z"}}]})
    a = _sentinel()
    assert a.test_connection().success
    events = a.fetch_events(since=SINCE)
    assert [e.source_event_id for e in events] == ["inc-1", "inc-2"]
    assert events[0].severity == "high" and events[0].cve_ids == ["CVE-2024-3400"]
    sent = http.sent("get", "/incidents")[1]["params"]
    assert "lastModifiedTimeUtc gt 2026-11-01T00:00:00Z" in sent["$filter"]
    assert http.calls[1][2]["headers"]["Authorization"] == "Bearer tok"


def test_sentinel_missing_role_and_bad_secret(http):
    http.route("post", "login.microsoftonline.com", 200, {"access_token": "tok"})
    http.route("get", "/incidents", 403, {"error": "AuthorizationFailed"})
    res = _sentinel().test_connection()
    assert not res.success and "Sentinel Reader" in res.message


def test_sentinel_token_rejected(http):
    http.route("post", "login.microsoftonline.com", 401, {"error": "invalid_client"})
    res = _sentinel().test_connection()
    assert not res.success and "rejected the credentials" in res.message


# ─── Elastic Security ───────────────────────────────────────────────

def _elastic():
    return ElasticSecurityAdapter(console_url="https://kb:5601", credentials={"api_key": "abc=="},
                                  config={"space_id": "soc"})


def test_elastic_connect_and_fetch(http):
    http.route("get", "/api/status", 200, {"version": {"number": "8.15.0"}})
    http.route("post", "/s/soc/api/detection_engine/signals/search", 200, {"hits": {"hits": [
        {"_id": "a1", "_source": {"@timestamp": "2026-11-20T10:00:00Z",
                                  "kibana.alert.rule.name": "Log4Shell exploitation",
                                  "kibana.alert.severity": "critical",
                                  "kibana.alert.reason": "jndi lookup from 10.0.0.9",
                                  "vulnerability": {"id": "CVE-2021-44228"},
                                  "host": {"name": "app01", "ip": ["10.0.0.5"]},
                                  "source": {"ip": "203.0.113.50"}}}]}})
    a = _elastic()
    res = a.test_connection()
    assert res.success and res.server_version == "8.15.0"
    [e] = a.fetch_events(since=SINCE)
    assert (e.source_event_id, e.severity, e.affected_host, e.affected_ip) == ("a1", "critical", "app01", "203.0.113.50")
    assert e.cve_ids == ["CVE-2021-44228"] and e.rule_name == "Log4Shell exploitation"
    body = http.sent("post", "signals/search")[0]["json"]
    assert {"term": {"kibana.alert.workflow_status": "open"}} in body["query"]["bool"]["filter"]
    assert http.sent("post", "signals/search")[0]["headers"]["Authorization"] == "ApiKey abc=="


def test_elastic_auth_failure(http):
    http.route("get", "/api/status", 401, {"error": "Unauthorized"})
    http.route("post", "signals/search", 401, {"error": "Unauthorized"})
    assert not _elastic().test_connection().success
    with pytest.raises(RuntimeError, match="rejected the credentials"):
        _elastic().fetch_events()


# ─── Rapid7 InsightIDR ──────────────────────────────────────────────

def _idr():
    return InsightIdrAdapter(console_url=None, credentials={"api_key": "k"}, config={"region": "eu"})


def test_insightidr_connect_and_fetch(http):
    http.route("get", "https://eu.api.insight.rapid7.com/validate", 200, {"message": "Authorized"})
    http.pages("get", "/idr/v2/investigations",
               {"data": [{"rrn": "rrn:inv:1", "title": "CVE-2023-4966 Citrix Bleed session hijack",
                          "priority": "CRITICAL", "created_time": "2026-11-20T10:00:00.000Z",
                          "source": "ALERT"}], "metadata": {"index": 0, "total_pages": 2}},
               {"data": [{"rrn": "rrn:inv:2", "title": "Lateral movement", "priority": "MEDIUM",
                          "created_time": "2026-11-21T10:00:00.000Z"}], "metadata": {"index": 1, "total_pages": 2}})
    a = _idr()
    assert a.test_connection().success
    events = a.fetch_events(since=SINCE)
    assert [e.severity for e in events] == ["critical", "medium"]
    assert events[0].cve_ids == ["CVE-2023-4966"]
    assert http.sent("get", "/investigations")[0]["headers"]["X-Api-Key"] == "k"


def test_insightidr_auth_failure(http):
    http.route("get", "/validate", 401, {"message": "Unauthorized"})
    http.route("get", "/investigations", 401, {"message": "Unauthorized"})
    assert not _idr().test_connection().success
    with pytest.raises(RuntimeError, match="rejected"):
        _idr().fetch_events()


# ─── Sumo Logic ─────────────────────────────────────────────────────

def _sumo():
    return SumoLogicAdapter(console_url="https://api.us2.sumologic.com",
                            credentials={"access_id": "id", "access_key": "key"})


def test_sumo_search_job_flow(http):
    http.route("post", "/api/v1/search/jobs", 202, {"id": "J1"})
    http.route("get", "/search/jobs/J1/messages", 200, {"messages": [{"map": {
        "_messageid": "m1", "_messagetime": "1763632800000", "name": "Exploit attempt CVE-2024-1709",
        "severity": "8", "entity": "srv-ad01", "src_ip": "203.0.113.7", "_raw": "{...}"}}]})
    http.pages("get", "/search/jobs/J1", {"state": "GATHERING RESULTS"}, {"state": "DONE GATHERING RESULTS"})
    http.route("delete", "/search/jobs/J1", 200, {})
    [e] = _sumo().fetch_events(since=SINCE)
    assert (e.severity, e.affected_host, e.affected_ip, e.cve_ids) == ("high", "srv-ad01", "203.0.113.7", ["CVE-2024-1709"])
    assert http.sent("post", "/search/jobs")[0]["json"]["query"] == "_index=sec_signal"
    assert http.sent("delete", "/search/jobs/J1")  # job is always freed


def test_sumo_connect_and_auth_failure(http):
    http.route("post", "/api/v1/search/jobs", 202, {"id": "J2"})
    http.route("get", "/search/jobs/J2/messages", 200, {"messages": []})
    http.route("get", "/search/jobs/J2", 200, {"state": "DONE GATHERING RESULTS"})
    http.route("delete", "/search/jobs/J2", 200, {})
    assert _sumo().test_connection().success
    http.routes.clear()
    http.route("post", "/api/v1/search/jobs", 401, {"message": "Credential could not be verified"})
    res = _sumo().test_connection()
    assert not res.success and "rejected" in res.message


# ─── Graylog ────────────────────────────────────────────────────────

def _graylog():
    return GraylogAdapter(console_url="https://gl:9000", credentials={"api_token": "tok"})


def test_graylog_connect_and_fetch(http):
    http.route("get", "/api/system", 200, {"version": "6.1.2"})
    http.route("post", "/api/events/search", 200, {
        "events": [{"event": {"id": "01J", "event_definition_id": "d1", "priority": 3,
                              "message": "Possible exploit of CVE-2022-26134", "timestamp": "2026-11-20T10:00:00.000Z",
                              "source": "conf01", "fields": {"src_ip": "198.51.100.4"}}}],
        "context": {"event_definitions": {"d1": {"title": "Confluence OGNL injection"}}}})
    a = _graylog()
    assert a.test_connection().server_version == "6.1.2"
    [e] = a.fetch_events(since=SINCE)
    assert (e.rule_name, e.severity, e.affected_host, e.affected_ip) == (
        "Confluence OGNL injection", "high", "conf01", "198.51.100.4")
    assert e.cve_ids == ["CVE-2022-26134"]
    assert http.sent("post", "/api/events/search")[0]["auth"] == ("tok", "token")


def test_graylog_auth_failure(http):
    http.route("get", "/api/system", 401, None, text="Unauthorized")
    assert not _graylog().test_connection().success


# ─── Datadog Cloud SIEM ─────────────────────────────────────────────

def _dd(**cfg):
    return DatadogSiemAdapter(console_url=None, credentials={"api_key": "ak", "application_key": "apk"},
                              config={"site": "datadoghq.eu", **cfg})


def test_datadog_connect_and_fetch(http):
    http.pages("post", "https://api.datadoghq.eu/api/v2/security_monitoring/signals/search",
               {"data": [], "meta": {"page": {}}},
               {"data": [{"id": "AAA1", "type": "signal", "attributes": {
                   "timestamp": "2026-11-20T10:00:00.000Z", "message": "Exploit of CVE-2024-3400",
                   "tags": ["source:cloudtrail", "host:fw01"],
                   "custom": {"status": "critical", "title": "PAN-OS exploitation",
                              "network": {"client": {"ip": "198.51.100.9"}}, "usr": {"name": "svc-vpn"}}}}],
                "meta": {"page": {"after": "c2"}}},
               {"data": [], "meta": {"page": {}}})
    a = _dd(query="status:critical")
    assert a.test_connection().success
    [e] = a.fetch_events(since=SINCE)
    assert (e.source_event_id, e.severity, e.rule_name, e.affected_host, e.affected_ip, e.user) == (
        "AAA1", "critical", "PAN-OS exploitation", "fw01", "198.51.100.9", "svc-vpn")
    assert e.cve_ids == ["CVE-2024-3400"] and e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    sent = http.sent("post", "signals/search")
    assert sent[1]["headers"]["DD-API-KEY"] == "ak" and sent[1]["json"]["filter"]["query"] == "status:critical"
    assert sent[1]["json"]["filter"]["from"] == "2026-11-01T00:00:00Z" and sent[2]["json"]["page"]["cursor"] == "c2"


def test_datadog_auth_failure_and_bad_site(http):
    http.route("post", "signals/search", 403, {"errors": ["Forbidden"]})
    res = _dd().test_connection()
    assert not res.success and "rejected the credentials" in res.message and "apk" not in res.message
    with pytest.raises(RuntimeError, match="Unknown Datadog site"):
        _dd(site="evil.example.com").fetch_events()


# ─── Fixed existing adapters (QRadar, Wazuh) ────────────────────────

def test_qradar_range_is_a_header_and_cves_harvested(http):
    http.route("get", "/api/siem/offenses", 206, [
        {"id": 7, "severity": 9, "last_updated_time": 1763632800000,
         "description": "Exploit CVE-2023-34362 MOVEit", "offense_source": "10.1.1.4", "offense_type": 1}])
    [e] = QRadarAdapter(console_url="https://q", credentials={"sec_token": "t"}).fetch_events(limit=50, since=SINCE)
    sent = http.sent("get", "/api/siem/offenses")[0]
    assert sent["headers"]["Range"] == "items=0-49" and "Range" not in sent["params"]
    assert e.severity == "critical" and e.cve_ids == ["CVE-2023-34362"]


def test_wazuh_pulls_alerts_from_indexer(http):
    http.route("post", "/security/user/authenticate", 200, {"data": {"token": "jwt"}})
    http.route("get", "https://mgr:55000/", 200, {"data": {"api_version": "4.9.0"}})
    http.route("get", "https://idx:9200/", 200, {"version": {"number": "2.13"}})
    http.route("post", "https://idx:9200/wazuh-alerts-*/_search", 200, {"hits": {"hits": [
        {"_id": "x", "_source": {"id": "1700.1", "timestamp": "2026-11-20T10:00:00.000+0000",
                                 "rule": {"level": 13, "description": "CVE-2024-6387 affects openssh"},
                                 "agent": {"name": "web01", "ip": "10.0.0.8"},
                                 "data": {"vulnerability": {"cve": "CVE-2024-6387"}}}}]}})
    a = WazuhAdapter(console_url="https://mgr:55000",
                     credentials={"password": "p", "indexer_password": "ip"},
                     config={"indexer_url": "https://idx:9200"})
    assert a.test_connection().success
    [e] = a.fetch_events(since=SINCE)
    assert (e.severity, e.affected_host, e.cve_ids) == ("critical", "web01", ["CVE-2024-6387"])
    assert http.sent("post", "_search")[0]["auth"] == ("admin", "ip")


def test_wazuh_without_indexer_fails_cleanly():
    a = WazuhAdapter(console_url="https://mgr:55000", credentials={"password": "p"})
    with pytest.raises(RuntimeError, match="indexer"):
        a.fetch_events()


# ─── Catalogue + signal path ────────────────────────────────────────

def test_siem_catalogue_has_nine_non_beta():
    siem = [m for m in PROVIDER_REGISTRY.values() if m.category == "siem" and not m.internal]
    assert len(siem) >= 9
    assert not [m.provider for m in siem if m.beta or not m.docs_url or m.docs_url.count("<")]


def test_run_sync_feeds_event_details(http):
    """The base-class run_sync is the shared exploitation-signal output."""
    http.route("get", "/api/system", 200, {"version": "6"})
    http.route("post", "/api/events/search", 200, {"events": [{"event": {
        "id": "e1", "priority": 4, "message": "CVE-2021-44228", "source": "h1",
        "timestamp": "2026-11-27T08:15:00.000Z"}}]})
    res = _graylog().run_sync(since=SINCE)
    assert res.success and res.items_pulled == 1
    assert res.details["events"][0] == {"id": "e1", "severity": "critical", "cves": ["CVE-2021-44228"],
                                        "host": "h1", "ip": None, "rule": "CVE-2021-44228",
                                        "timestamp": "2026-11-27T08:15:00+00:00",  # the event's time, not the sync's
                                        "user": None, "mfa": None, "privileged": None}
