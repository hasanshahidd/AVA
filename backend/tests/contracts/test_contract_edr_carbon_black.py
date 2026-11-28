"""Contract: Carbon Black Cloud Platform APIs (developer.carbonblack.com). `X-Auth-Token: <secret>/<id>`.
Alerts v7: POST /api/alerts/v7/orgs/{org}/alerts/_search {time_range, criteria, rows<=10000, start (1-based), sort}
-> {results, num_found}. Devices v6: POST /appservices/v6/orgs/{org}/devices/_search {rows, start (0-based)}
-> {results, num_found}; devices carry status, last_contact_time and quarantined."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.carbon_black import CarbonBlackAdapter
from tests.vendor_mock import VendorMock, header

HOST, ORG, API_ID, SECRET = "defense.conferdeploy.net", "ORG1", "APIID", "cb-secret-1"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest.fixture()
def cb(monkeypatch):
    st = {"fail": False}
    alerts = [{"id": f"cb-{i}", "severity": 8 if i == 0 else 2, "type": "CB_ANALYTICS",
               "reason": "Exploit of CVE-2022-30190 (Follina) via msdt.exe" if i == 0 else "Suspicious",
               "device_name": f"hr-lt-{i}", "device_internal_ip": "10.4.0.3",
               "backend_timestamp": "2026-11-20T10:00:00.000Z"} for i in range(700)]
    devices = [{"id": 1000 + i, "name": f"dev{i}", "last_internal_ip_address": f"10.5.{i // 250}.{i % 250}",
                "mac_address": "005056aabbcc", "os": "WINDOWS", "os_version": "Windows 11 x64",
                "status": "DEREGISTERED" if i == 2 else "REGISTERED", "quarantined": i == 1,
                "last_contact_time": "2026-01-01T00:00:00.000Z" if i == 3 else NOW} for i in range(1200)]
    auth = header("X-Auth-Token", f"{SECRET}/{API_ID}")

    def alerts_search(r):
        if st["fail"]:
            return 500, {"error_code": "INTERNAL_SERVER_ERROR", "message": "Internal error"}
        b = r.json
        if int(b.get("start", 1)) < 1 or int(b["rows"]) > 10000:  # v7 rows are 1-based
            return 400, {"error_code": "INVALID_ARGUMENT", "message": "rows/start"}
        crit = b.get("criteria") or {}
        if set(crit) - {"workflow_status", "type", "minimum_severity", "device_id"}:
            return 400, {"error_code": "INVALID_ARGUMENT", "message": "unknown criteria"}
        s = int(b.get("start", 1)) - 1
        return {"results": alerts[s:s + int(b["rows"])], "num_found": len(alerts)}

    def devices_search(r):
        b = r.json
        if int(b.get("rows", 20)) > 10000 or int(b.get("start", 0)) < 0:
            return 400, {"error_code": "INVALID_ARGUMENT"}
        s = int(b.get("start", 0))
        return {"results": devices[s:s + int(b.get("rows", 20))], "num_found": len(devices)}

    m = VendorMock(HOST)
    m.route("POST", f"/api/alerts/v7/orgs/{ORG}/alerts/_search", auth=auth, json={"rows"}, reply=alerts_search)
    m.route("POST", f"/appservices/v6/orgs/{ORG}/devices/_search", auth=auth, json={"rows", "start"},
            reply=devices_search)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(secret=SECRET):
    return CarbonBlackAdapter(console_url=f"https://{HOST}", credentials={"api_id": API_ID, "api_secret": secret},
                              config={"org_key": ORG})


def test_test_connection_and_bad_key(cb):
    res = _adapter().test_connection()
    assert res.success and res.details["num_found"] == 700
    bad = _adapter("bad-cb-key").test_connection()
    assert not bad.success and "401" in bad.message and "bad-cb-key" not in bad.message


def test_alerts_page_by_rows_and_start(cb):
    m, _ = cb
    events = _adapter().fetch_events(since=datetime(2026, 11, 1), limit=700)
    assert len(events) == 700
    calls = m.requests_to(f"/api/alerts/v7/orgs/{ORG}/alerts/_search")
    assert [c.json["start"] for c in calls] == [1, 501]
    assert calls[0].json["time_range"]["start"] == "2026-11-01T00:00:00Z"
    e = events[0]
    assert (e.source_event_id, e.severity, e.affected_host, e.affected_ip, e.cve_ids) == (
        "cb-0", "high", "hr-lt-0", "10.4.0.3", ["CVE-2022-30190"])
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)


def test_devices_inventory_with_quarantine(cb):
    m, _ = cb
    devices = _adapter().fetch_devices()
    assert len(devices) == 1200
    assert [c.json["start"] for c in m.requests_to(f"/appservices/v6/orgs/{ORG}/devices/_search")] == [0, 1000]
    d0, d1, d2, d3 = devices[:4]
    assert (d0.device_id, d0.host_name, d0.ip_address, d0.mac_address, d0.os_name, d0.agent_status, d0.isolated) == (
        "1000", "dev0", "10.5.0.0", "005056aabbcc", "Windows 11 x64", "online", False)
    assert d1.isolated is True and d2.agent_status == "uninstalled" and d3.agent_status == "stale"


def test_server_error_is_clean(cb):
    _, st = cb
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"alerts search returned 500"):
        _adapter().fetch_events()
