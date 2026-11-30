"""Contract: Trend Vision One API v3.0 (automation.trendmicro.com/xdr/api-v3). Bearer API key.
GET /v3.0/healthcheck/connectivity; GET /v3.0/workbench/alerts (startDateTime, endDateTime,
dateTimeTarget, orderBy) and GET /v3.0/endpointSecurity/endpoints (top, orderBy, select) page via
an absolute `nextLink` that carries the query (skipToken)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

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
         "serialNumber": "SN-1", "osName": "Windows", "isolationStatus": "on",
         "edrSensor": {"connectivity": "connected", "lastConnectedDateTime": NOW}},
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
    assert (d1.device_id, d1.host_name, d1.ip_address, d1.serial_number, d1.agent_status, d1.isolated) == (
        "g1", "fin-ws-1", "10.6.0.1", "SN-1", "online", True)
    assert (d2.agent_status, d2.isolated) == ("disconnected", False)
    assert d3.agent_status == "stale"  # no EDR sensor: judged by the agent's last connection


def test_server_error_is_clean(v1):
    _, st = v1
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"workbench alerts returned 500"):
        _adapter().fetch_events()
