"""Contract: Bitdefender GravityZone public API (JSON-RPC 2.0). Basic auth = base64("<api key>:");
POST {access}/api/v1.0/jsonrpc/companies getCompanyDetails; /api/v1.2/jsonrpc/incidents getIncidentsList
{filters{startDate,endDate}, page, perPage<=1000} -> {total, page, perPage, pagesCount, items};
/api/v1.1/jsonrpc/network getNetworkInventoryItems {parentId, filters, page, perPage<=100};
/api/v1.0/jsonrpc/network getManagedEndpointDetails {endpointId, options{includeScanLogs}} -> {state 1|2|3,
lastSeen, isIsolated, agent, malwareStatus, policy, modules, riskScore, lastSuccessfulScan (with includeScanLogs)}.
JSON-RPC errors are HTTP 200 with an `error` member."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.bitdefender_gravityzone import GravityZoneAdapter
from tests.vendor_mock import VendorMock, basic

HOST, KEY = "cloud.gravityzone.bitdefender.com", "gz-api-key-1"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _rpc(handlers, st):
    def reply(r):
        b = r.json
        if b.get("jsonrpc") != "2.0" or "id" not in b:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        h = handlers.get(b["method"])
        if h is None:
            return {"jsonrpc": "2.0", "id": b["id"], "error": {"code": -32601, "message": "Method not found"}}
        if st.get("fail") == b["method"]:
            return {"jsonrpc": "2.0", "id": b["id"], "error": {"code": -32000, "message": "Server error",
                                                               "data": {"details": "internal"}}}
        try:
            return {"jsonrpc": "2.0", "id": b["id"], "result": h(b.get("params") or {})}
        except (KeyError, ValueError) as exc:
            return {"jsonrpc": "2.0", "id": b["id"], "error": {"code": -32602, "message": f"Invalid params {exc}"}}
    return reply


def _page(rows, p, cap):
    per = int(p["perPage"])
    if per > cap:
        raise ValueError("perPage")
    page = int(p["page"])
    count = -(-len(rows) // per)
    return {"total": len(rows), "page": page, "perPage": per, "pagesCount": count,
            "items": rows[(page - 1) * per: page * per]}


@pytest.fixture()
def gz(monkeypatch):
    st = {}
    incidents = [{"incidentId": f"inc{i}", "incidentNumber": 470 + i, "status": "open", "mainAction": "blocked",
                  "created": "2026-11-20T12:00:00+02:00", "severityScore": 85 if i == 0 else 20,
                  "incidentType": "incident", "attackTypes": ["Malware"],
                  "details": {"detectionName": "Exploit.CVE-2017-11882.Gen" if i == 0 else "Cloud Virus",
                              "computerId": f"ep{i}", "computerName": f"host{i}", "computerIp": "10.8.0.1"}}
                 for i in range(150)]
    items = [{"id": f"ep{i}", "name": f"host{i}", "companyId": "co1",
              "details": {"fqdn": f"host{i}.bank.local", "ip": f"10.8.0.{i}", "macs": ["005056b1ef97"],
                          "operatingSystemVersion": "Windows 10 Pro", "isManaged": True}} for i in range(120)]
    details = {f"ep{i}": {"id": f"ep{i}", "name": f"host{i}", "state": [1, 2, 3][i % 3], "lastSeen": NOW,
                          "ip": f"10.8.0.{i}", "publicIp": "", "macs": ["005056b1ef97"], "isIsolated": i == 1,
                          "machineType": 1, "operatingSystem": "Windows 10 Pro", "firstSeen": "2026-01-01T00:00:00",
                          "agent": {"engineVersion": "7.9", "productVersion": "7.9.1", "signatureOutdated": False,
                                    "productOutdated": i == 2, "licensed": 1, "lastUpdate": NOW},
                          "group": {"id": "g1", "name": "Servers"},
                          "malwareStatus": {"detection": i == 0, "infected": i == 0},
                          "policy": {"id": "p1", "name": "Bank baseline", "applied": True},
                          "modules": {"antimalware": True, "firewall": False, "edrSensor": True},
                          "riskScore": {"value": "81%", "impact": "High", "misconfigurations": "40%",
                                        "appVulnerabilities": "30%", "humanRisks": "11%"},
                          "lastSuccessfulScan": {"name": "Quick Scan", "date": NOW}}
               for i in range(120)}
    handlers = {
        "getCompanyDetails": lambda p: {"id": "co1", "name": "Acme Bank", "type": 1},
        "getIncidentsList": lambda p: (p["filters"]["startDate"], p["filters"]["endDate"]) and _page(incidents, p, 1000),
        "getNetworkInventoryItems": lambda p: p["parentId"] == "co1" and _page(items, p, 100),
        "getManagedEndpointDetails": lambda p: {k: v for k, v in details[p["endpointId"]].items()
                                                if k != "lastSuccessfulScan" or (p.get("options") or {}).get("includeScanLogs")},
    }
    auth = basic(KEY, "")
    m = VendorMock(HOST)
    for path in ("/api/v1.0/jsonrpc/companies", "/api/v1.2/jsonrpc/incidents", "/api/v1.1/jsonrpc/network",
                 "/api/v1.0/jsonrpc/network"):
        m.route("POST", path, auth=auth, json={"jsonrpc", "method", "params", "id"}, reply=_rpc(handlers, st))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(key=KEY, url=f"https://{HOST}/api"):
    return GravityZoneAdapter(console_url=url, credentials={"api_key": key})


def test_test_connection_and_bad_key(gz):
    res = _adapter().test_connection()
    assert res.success and res.details["company"] == "Acme Bank"
    bad = _adapter("wrong-gz-key").test_connection()
    assert not bad.success and "401" in bad.message and "wrong-gz-key" not in bad.message


def test_incidents_page_through_pages_count(gz):
    m, _ = gz
    events = _adapter(url=None).fetch_events(since=datetime(2026, 11, 1), limit=150)
    calls = m.requests_to("/api/v1.2/jsonrpc/incidents")
    assert len(events) == 150 and [c.json["params"]["page"] for c in calls] == [1, 2]
    assert calls[0].json["params"]["filters"]["startDate"] == "2026-11-01T00:00:00+0000"
    e = events[0]
    assert (e.source_event_id, e.severity, e.rule_name, e.affected_host, e.affected_ip, e.cve_ids) == (
        "inc0", "critical", "Exploit.CVE-2017-11882.Gen", "host0", "10.8.0.1", ["CVE-2017-11882"])
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)


def test_inventory_pages_plus_details_state(gz):
    m, _ = gz
    devices = _adapter().fetch_devices()
    assert len(devices) == 120
    inv = [c for c in m.requests_to("/api/v1.1/jsonrpc/network") if c.json["method"] == "getNetworkInventoryItems"]
    assert [c.json["params"]["page"] for c in inv] == [1, 2]
    d0, d1, d2 = devices[:3]
    assert (d0.device_id, d0.host_name, d0.ip_address, d0.mac_address, d0.os_name, d0.agent_status, d0.isolated) == (
        "ep0", "host0", "10.8.0.0", "005056b1ef97", "Windows 10 Pro", "online", False)
    assert (d1.agent_status, d2.agent_status, d1.isolated) == ("offline", "inactive", True)
    assert d0.last_seen is not None
    det = [c for c in m.requests_to("/api/v1.0/jsonrpc/network") if c.json["method"] == "getManagedEndpointDetails"]
    assert det[0].json["params"] == {"endpointId": "ep0", "options": {"includeScanLogs": True}}
    # the whole record (inventory item + details) is the device's raw: risk, modules, scan log all kept
    assert d0.raw["details"]["fqdn"] == "host0.bank.local" and d0.raw["riskScore"]["impact"] == "High"
    assert d0.raw["lastSuccessfulScan"]["name"] == "Quick Scan" and d0.raw["modules"]["edrSensor"] is True


def test_jsonrpc_error_is_clean(gz):
    _, st = gz
    st["fail"] = "getIncidentsList"
    with pytest.raises(RuntimeError, match=r"getIncidentsList error -32000: Server error"):
        _adapter().fetch_events()
