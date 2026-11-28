"""Contract: SentinelOne Management API v2.1 (<tenant>.sentinelone.net/api-doc).
`Authorization: ApiToken <token>`; GET /web/api/v2.1/system/status; GET /web/api/v2.1/threats and
/web/api/v2.1/agents: limit<=1000, cursor paging via pagination.nextCursor (null on the last page)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.sentinelone import SentinelOneAdapter
from tests.vendor_mock import VendorMock, header

TOKEN = "s1-api-token-1"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _paged(rows):
    def reply(r):
        lim = int(r.query.get("limit") or 10)
        if lim > 1000:
            return 400, {"errors": [{"code": 4000010, "title": "Validation Error", "detail": "limit"}]}
        start = int(r.query["cursor"].removeprefix("c")) if r.query.get("cursor") else 0
        page, nxt = rows[start:start + 2], start + 2  # the console serves 2 rows a page in this mock
        return {"data": page, "pagination": {"totalItems": len(rows),
                                             "nextCursor": f"c{nxt}" if nxt < len(rows) else None}}
    return reply


@pytest.fixture()
def s1(monkeypatch):
    threats = [{"id": f"t{i}", "agentRealtimeInfo": {"agentComputerName": f"pc{i}", "agentIp": "10.0.0.9"},
                "threatInfo": {"threatName": "Mimikatz", "confidenceLevel": "malicious", "analystVerdict": "undefined",
                               "createdAt": "2026-11-20T10:00:00.000000Z"}} for i in range(3)]
    agents = [
        {"id": "a1", "computerName": "pc1", "lastIpToMgmt": "10.0.0.11", "serialNumber": "SN1", "osName": "Windows 11",
         "isActive": True, "networkStatus": "connected", "lastActiveDate": NOW,
         "networkInterfaces": [{"inet": ["10.0.0.11"], "physical": "aa:bb:cc:00:00:01"}]},
        {"id": "a2", "computerName": "pc2", "isActive": False, "networkStatus": "disconnected",
         "lastActiveDate": "2026-10-01T00:00:00.000000Z", "networkInterfaces": []},
        {"id": "a3", "computerName": "pc3", "isActive": False, "isUninstalled": True, "networkStatus": "connected"},
    ]
    st = {"fail": False}
    auth = header("Authorization", f"ApiToken {TOKEN}")
    m = VendorMock("acme.sentinelone.net")
    m.route("GET", "/web/api/v2.1/system/status", auth=auth, reply={"data": {"health": "ok"}})
    m.route("GET", "/web/api/v2.1/threats", auth=auth,
            query={"limit", "cursor", "sortBy", "sortOrder", "createdAt__gte"},
            reply=lambda r: (500, {"errors": [{"title": "Server Error"}]}) if st["fail"] else _paged(threats)(r))
    m.route("GET", "/web/api/v2.1/agents", auth=auth, query={"limit", "cursor"}, reply=_paged(agents))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(token=TOKEN):
    return SentinelOneAdapter(console_url="https://acme.sentinelone.net", credentials={"api_token": token})


def test_test_connection_and_bad_token(s1):
    assert _adapter().test_connection().success
    bad = _adapter("nope-token").test_connection()
    assert not bad.success and "401" in bad.message and "nope-token" not in bad.message


def test_threats_follow_next_cursor(s1):
    m, _ = s1
    events = _adapter().fetch_events(since=datetime(2026, 11, 1))
    assert [e.source_event_id for e in events] == ["t0", "t1", "t2"]
    calls = m.requests_to("/web/api/v2.1/threats")
    assert len(calls) == 2 and calls[1].query["cursor"] == "c2"
    assert calls[0].query["createdAt__gte"] == "2026-11-01T00:00:00.000000Z"
    e = events[0]
    assert (e.severity, e.rule_name, e.affected_host, e.affected_ip) == ("high", "Mimikatz", "pc0", "10.0.0.9")
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)


def test_agents_inventory_with_quarantine(s1):
    m, _ = s1
    d1, d2, d3 = _adapter().fetch_devices()
    assert len(m.requests_to("/web/api/v2.1/agents")) == 2
    assert (d1.host_name, d1.ip_address, d1.mac_address, d1.serial_number, d1.agent_status, d1.isolated) == (
        "pc1", "10.0.0.11", "aa:bb:cc:00:00:01", "SN1", "online", False)
    assert (d2.agent_status, d2.isolated) == ("offline", True)
    assert d3.agent_status == "uninstalled"


def test_server_error_is_clean(s1):
    _, st = s1
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"threats query failed \(500\)"):
        _adapter().fetch_events()
