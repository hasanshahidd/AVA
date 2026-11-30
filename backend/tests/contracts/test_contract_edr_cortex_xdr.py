"""Contract: Cortex XDR public API (docs-cortex.paloaltonetworks.com, Cortex-XDR-REST-API).
Advanced key: headers x-xdr-auth-id, x-xdr-nonce (64 chars), x-xdr-timestamp (ms) and
Authorization = sha256(key + nonce + timestamp). POST /public_api/v1/alerts/get_alerts and
/public_api/v1/endpoints/get_endpoint take {"request_data": {filters, search_from, search_to, sort}},
at most 100 rows per call, reply {"reply": {total_count, result_count, alerts|endpoints}}."""
import hashlib
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.cortex_xdr import CortexXdrAdapter
from tests.vendor_mock import VendorMock

KEY_ID, KEY = "7", "xdr-api-key-secret"
HOST = "api-acme.xdr.us.paloaltonetworks.com"


def _advanced_auth(r):
    h = r.headers
    nonce, ts = h.get("x-xdr-nonce", ""), h.get("x-xdr-timestamp", "")
    want = hashlib.sha256(f"{KEY}{nonce}{ts}".encode()).hexdigest()
    return h.get("x-xdr-auth-id") == KEY_ID and len(nonce) == 64 and ts.isdigit() and h.get("authorization") == want


def _window(rows, key, st):
    def reply(r):
        if st.get("fail"):
            return 500, {"reply": {"err_code": 500, "err_msg": "An error occurred while processing XDR public API"}}
        rd = r.json["request_data"]
        a, b = int(rd.get("search_from", 0)), int(rd.get("search_to", 100))
        if b - a > 100 or b <= a:
            return 400, {"reply": {"err_code": 400, "err_msg": "search_to - search_from must be 1..100"}}
        page = rows[a:b]
        return {"reply": {"total_count": len(rows), "result_count": len(page), key: page}}
    return reply


@pytest.fixture()
def xdr(monkeypatch):
    st = {}
    alerts = [{"alert_id": str(i), "name": "Exploitation of CVE-2023-23397" if i == 0 else f"alert {i}",
               "severity": "high", "host_name": f"mail{i}", "host_ip": ["10.3.0.4"],
               "detection_timestamp": 1763632800000, "description": "Outlook NTLM leak"} for i in range(150)]
    endpoints = [{"endpoint_id": f"ep{i}", "endpoint_name": f"ws{i}", "ip": [f"10.4.{i // 200}.{i % 200}"],
                  "mac_address": ["00:50:56:00:00:01"], "os_type": "AGENT_OS_WINDOWS", "os_version": "10.0.22631",
                  "endpoint_status": ["CONNECTED", "DISCONNECTED", "LOST", "UNINSTALLED"][i % 4],
                  "is_isolated": "AGENT_ISOLATED" if i == 1 else "AGENT_UNISOLATED",
                  "last_seen": 1763632800000} for i in range(120)]
    m = VendorMock(HOST)
    m.route("POST", "/public_api/v1/alerts/get_alerts", auth=_advanced_auth, json={"request_data"},
            reply=_window(alerts, "alerts", st))
    m.route("POST", "/public_api/v1/endpoints/get_endpoint", auth=_advanced_auth, json={"request_data"},
            reply=_window(endpoints, "endpoints", st))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(key=KEY):
    return CortexXdrAdapter(console_url=f"https://{HOST}", credentials={"api_key_id": KEY_ID, "api_key": key},
                            config={"key_type": "advanced"})


def test_test_connection_and_bad_key(xdr):
    res = _adapter().test_connection()
    assert res.success and res.details["total_alerts"] == 150
    bad = _adapter("not-the-key").test_connection()
    assert not bad.success and "401" in bad.message and "not-the-key" not in bad.message


def test_alerts_page_by_search_window(xdr):
    m, _ = xdr
    events = _adapter().fetch_events(since=datetime(2026, 11, 1))
    assert len(events) == 150
    calls = m.requests_to("/public_api/v1/alerts/get_alerts")
    assert [c.json["request_data"]["search_from"] for c in calls] == [0, 100]
    assert calls[0].json["request_data"]["filters"][0] == {"field": "creation_time", "operator": "gte",
                                                           "value": int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp() * 1000)}
    e = events[0]
    assert (e.source_event_id, e.severity, e.affected_host, e.affected_ip, e.cve_ids) == (
        "0", "high", "mail0", "10.3.0.4", ["CVE-2023-23397"])
    assert e.timestamp == datetime.fromtimestamp(1763632800, tz=timezone.utc)


def test_endpoints_inventory_with_isolation(xdr):
    m, _ = xdr
    devices = _adapter().fetch_devices()
    assert len(devices) == 120 and len(m.requests_to("/public_api/v1/endpoints/get_endpoint")) == 2
    d0, d1, d2, d3 = devices[:4]
    assert (d0.device_id, d0.host_name, d0.ip_address, d0.mac_address, d0.agent_status, d0.isolated) == (
        "ep0", "ws0", "10.4.0.0", "00:50:56:00:00:01", "online", False)
    assert (d1.agent_status, d1.isolated) == ("offline", True)
    assert (d2.agent_status, d3.agent_status) == ("stale", "uninstalled")


def test_server_error_is_clean(xdr):
    _, st = xdr
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"get_alerts returned 500"):
        _adapter().fetch_events()
