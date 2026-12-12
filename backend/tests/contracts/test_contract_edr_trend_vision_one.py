"""Contract: Trend Vision One API v3.0 (automation.trendmicro.com/xdr/api-v3). Bearer API key.
GET /v3.0/healthcheck/connectivity; GET /v3.0/workbench/alerts (startDateTime, endDateTime,
dateTimeTarget, orderBy) and GET /v3.0/endpointSecurity/endpoints (top, orderBy, select) page via
an absolute `nextLink` that carries the query (skipToken). GET /v3.0/endpointSecurity/endpoints/{agentGuid}
returns one endpoint's details (interfaces[] with MACs, os{}, description, recommendedActions)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import trend_vision_one
from grc.modules.connectors.providers.trend_vision_one import TrendVisionOneAdapter
from tests.vendor_mock import VendorMock, bearer

HOST, TOKEN = "api.eu.xdr.trendmicro.com", "v1-api-key-1"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _linked(path, rows, first_query, st):
    def reply(r):
        if st.get("fail"):
            return 500, {"error": {"code": "InternalServerError", "message": "Internal error"}}
        if "skipToken" in r.query:
            if set(r.query) != {"skipToken"}:
                return 400, {"error": {"code": "BadRequest", "message": "skipToken carries the query"}}
            start = int(r.query["skipToken"])
        else:
            if not first_query(r.query):
                return 400, {"error": {"code": "BadRequest", "message": "invalid query"}}
            start = 0
        body = {"totalCount": len(rows), "count": len(rows[start:start + 2]), "items": rows[start:start + 2]}
        if start + 2 < len(rows):
            body["nextLink"] = f"https://{HOST}{path}?skipToken={start + 2}"
        return body
    return reply


@pytest.fixture()
def v1(monkeypatch):
    st = {}
    alerts = [{"id": f"WB-{i}", "model": "Possible CVE-2023-4966 exploitation" if i == 0 else "Suspicious PowerShell",
               "severity": "critical" if i == 0 else "medium", "createdDateTime": "2026-11-20T10:00:00Z",
               "description": "Citrix", "impactScope": {"entities": [
                   {"entityType": "account", "entityValue": "bob"},
                   {"entityType": "host", "entityValue": {"name": f"ns0{i}", "ips": ["10.5.0.1"]}}]}}
              for i in range(3)]
    endpoints = [
        {"agentGuid": "g1", "endpointName": "fin-ws-1", "lastUsedIp": "10.6.0.1", "ipAddresses": ["10.6.0.1"],
         "serialNumber": "SN-1", "osName": "Windows", "isolationStatus": "on", "osPlatform": "windows",
         "osArchitecture": "x86_64", "cpuArchitecture": "x86_64", "agentUpdateStatus": "onLatest",
         "securityPolicy": "Bank baseline", "lastLoggedOnUser": "CORP\\bob",
         "eppAgent": {"status": "on", "version": "14.0.1", "policyName": "Server", "componentUpdateStatus": "onLatest",
                      "productNames": ["Standard Endpoint Protection"]},
         "edrSensor": {"connectivity": "connected", "lastConnectedDateTime": NOW, "status": "enabled",
                       "version": "1.2.3", "advancedRiskTelemetryStatus": "enabled"}},
        {"agentGuid": "g2", "endpointName": "fin-ws-2", "ipAddresses": ["10.6.0.2"], "isolationStatus": "off",
         "edrSensor": {"connectivity": "disconnected", "lastConnectedDateTime": "2026-10-01T00:00:00Z"}},
        {"agentGuid": "g3", "endpointName": "fin-ws-3", "isolationStatus": "off",
         "eppAgent": {"status": "on", "lastConnectedDateTime": "2026-01-01T00:00:00Z"}},
    ]
    alert_q = lambda q: {"startDateTime", "endDateTime"} <= set(q) <= {"startDateTime", "endDateTime", "dateTimeTarget", "orderBy"}  # noqa: E731
    ep_q = lambda q: set(q) <= {"top", "orderBy", "select"} and q.get("top", "100") in ("50", "100", "200", "500", "1000")  # noqa: E731
    m = VendorMock(HOST)
    m.route("GET", "/v3.0/healthcheck/connectivity", auth=bearer(TOKEN), reply={"status": "available"})
    m.route("GET", "/v3.0/workbench/alerts", auth=bearer(TOKEN), reply=_linked("/v3.0/workbench/alerts", alerts, alert_q, st))
    m.route("GET", "/v3.0/endpointSecurity/endpoints", auth=bearer(TOKEN),
            reply=_linked("/v3.0/endpointSecurity/endpoints", endpoints, ep_q, st))
    details = {"g1": {"agentGuid": "g1", "description": "Finance desk", "recommendedActions": ["sensorUpdateRequired"],
                      "os": {"name": "Windows", "version": "10.0.19045", "kernelVersion": "10.0"},
                      "interfaces": [{"macAddress": "00:50:56:aa:bb:01", "ipAddresses": ["10.6.0.1"]}],
                      "eppAgent": {"lastScannedDateTime": NOW}}}

    def detail(r):
        if st.get("detail_fail"):
            return 403, {"error": {"code": "AccessDenied", "message": "role lacks Endpoint Inventory view"}}
        return details.get(r.match.group(1)) or {"agentGuid": r.match.group(1)}
    m.route("GET", r"/v3.0/endpointSecurity/endpoints/([^/]+)", auth=bearer(TOKEN), reply=detail)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(token=TOKEN):
    return TrendVisionOneAdapter(console_url=f"https://{HOST}", credentials={"api_token": token})


def test_test_connection_and_bad_key(v1):
    assert _adapter().test_connection().success
    bad = _adapter("stolen?no").test_connection()
    assert not bad.success and "401" in bad.message and "stolen?no" not in bad.message


def test_alerts_follow_next_link(v1):
    m, _ = v1
    events = _adapter().fetch_events(since=datetime(2026, 11, 1))
    assert [e.source_event_id for e in events] == ["WB-0", "WB-1", "WB-2"]
    calls = m.requests_to("/v3.0/workbench/alerts")
    assert calls[0].query["startDateTime"] == "2026-11-01T00:00:00Z" and calls[1].query == {"skipToken": "2"}
    e = events[0]
    assert (e.severity, e.affected_host, e.affected_ip, e.cve_ids) == ("critical", "ns00", "10.5.0.1", ["CVE-2023-4966"])
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)


def test_next_link_to_another_host_is_not_followed(v1):
    m, _ = v1
    m.routes[1].reply = lambda r: {"items": [], "nextLink": "https://evil.example/steal"}
    assert _adapter().fetch_events() == [] and len(m.requests_to("/v3.0/workbench/alerts")) == 1


def test_endpoints_inventory_with_isolation(v1):
    m, _ = v1
    d1, d2, d3 = _adapter().fetch_devices()
    assert len(m.requests_to("/v3.0/endpointSecurity/endpoints")) == 2
    assert len(m.requests_to(r"/v3.0/endpointSecurity/endpoints/[^/]+")) == 3       # one details call each
    assert (d1.device_id, d1.host_name, d1.ip_address, d1.serial_number, d1.agent_status, d1.isolated) == (
        "g1", "fin-ws-1", "10.6.0.1", "SN-1", "online", True)
    assert d1.mac_address == "00:50:56:aa:bb:01"                                   # only the details carry MACs
    # list record + details merged: list fields win, details add, nested agent objects merge one level
    assert d1.raw["eppAgent"]["policyName"] == "Server" and d1.raw["eppAgent"]["lastScannedDateTime"] == NOW
    assert d1.raw["os"]["version"] == "10.0.19045" and d1.raw["recommendedActions"] == ["sensorUpdateRequired"]
    assert d1.raw["edrSensor"]["advancedRiskTelemetryStatus"] == "enabled"
    assert (d2.agent_status, d2.isolated) == ("disconnected", False)
    assert d3.agent_status == "stale"  # no EDR sensor: judged by the agent's last connection


def test_server_error_is_clean(v1):
    _, st = v1
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"workbench alerts returned 500"):
        _adapter().fetch_events()


def test_details_capped_and_stopped_on_error(v1, monkeypatch):
    m, st = v1
    monkeypatch.setattr(trend_vision_one, "_DETAIL_CAP", 1)
    assert len(_adapter().fetch_devices()) == 3
    assert len(m.requests_to(r"/v3.0/endpointSecurity/endpoints/[^/]+")) == 1     # cap
    monkeypatch.setattr(trend_vision_one, "_DETAIL_CAP", 500)
    st["detail_fail"] = True
    devices = _adapter().fetch_devices()
    assert len(devices) == 3 and devices[0].mac_address is None                    # list records still written
    assert len(m.requests_to(r"/v3.0/endpointSecurity/endpoints/[^/]+")) == 2     # stopped after the first 403
