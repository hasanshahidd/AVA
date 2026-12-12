"""Contract: Cybereason REST API (api-doc.cybereason.com). Session auth: POST /login.html (form username,
password) sets JSESSIONID; without a valid session the server answers with the login page (HTML 200).
MalOps: POST /rest/detection/inbox {startTime, endTime} (ms) -> {"malops": [...]} (no paging).
Sensors: POST /rest/sensors/query {limit, offset, filters, sortingFieldName, sortDirection}
-> {"sensors": [...], "totalResults": n, "hasMoreResults": bool}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.cybereason import CybereasonAdapter
from tests.vendor_mock import VendorMock

HOST, USER, PWD = "acme.cybereason.net", "api-user", "cr-pass-1"
LOGIN_PAGE = b"<html><body>Cybereason login</body></html>"


@pytest.fixture()
def cr(monkeypatch):
    st = {"logins": 0, "fail": False}
    malops = [{"guid": "11.2", "displayName": "powershell.exe", "severity": "High", "lastUpdateTime": 2,
               "creationTime": 1763632800000, "detectionTypes": ["Fileless malware"],
               "machines": [{"displayName": "trader-ws-1", "guid": "m1"}]},
              {"guid": "11.3", "displayName": "CVE-2017-0144 EternalBlue", "lastUpdateTime": 1, "machines": []}]
    sensors = [{"sensorId": f"s{i}", "pylumId": f"p{i}", "machineName": f"m{i:04d}", "fqdn": f"m{i:04d}.bank.local",
                "internalIpAddress": f"10.7.{i // 250}.{i % 250}", "externalIpAddress": "203.0.113.5",
                "osVersionType": "Windows_10", "status": ["Online", "Offline", "Stale", "Archived"][i % 4],
                "isolated": i == 1, "lastPylumUpdateTimestampMs": 1763632800000, "outdated": i == 2,
                "fwStatus": "DISABLED", "antiMalwareStatus": "AM_ENABLED", "compliance": False,
                "serviceStatus": "Up"} for i in range(1300)]

    def session_ok(r):
        return "JSESSIONID=sess-ok" in r.headers.get("cookie", "")

    def login(r):
        if (r.form.get("username"), r.form.get("password")) != (USER, PWD):
            return 200, LOGIN_PAGE
        st["logins"] += 1
        return 200, b"<html>ok</html>", {"Set-Cookie": "JSESSIONID=sess-ok; Path=/; HttpOnly"}

    def inbox(r):
        if not session_ok(r):
            return 200, LOGIN_PAGE
        if st["fail"]:
            return 500, {"status": "FAILURE", "message": "internal"}
        if not isinstance(r.json.get("startTime"), int) or r.json["endTime"] <= r.json["startTime"]:
            return 400, {"status": "FAILURE"}
        return {"malops": malops}

    def query(r):
        if not session_ok(r):
            return 200, LOGIN_PAGE
        b = r.json
        if int(b["limit"]) > 1000 or not {"offset", "filters"} <= set(b):
            return 400, {"status": "FAILURE", "message": "limit max 1000"}
        o, n = int(b["offset"]), int(b["limit"])
        return {"sensors": sensors[o:o + n], "totalResults": len(sensors), "hasMoreResults": o + n < len(sensors)}

    m = VendorMock(HOST)
    m.route("POST", "/login.html", form={"username": None, "password": None}, reply=login)
    m.route("POST", "/rest/detection/inbox", json={"startTime", "endTime"}, reply=inbox)
    m.route("POST", "/rest/sensors/query", json={"limit"}, reply=query)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(pwd=PWD):
    return CybereasonAdapter(console_url=f"https://{HOST}", credentials={"username": USER, "password": pwd})


def test_test_connection_and_bad_password(cr):
    assert _adapter().test_connection().success
    bad = _adapter("guess-pass").test_connection()
    assert not bad.success and "login failed" in bad.message and "guess-pass" not in bad.message


def test_malops_mapped(cr):
    m, _ = cr
    events = _adapter().fetch_events(since=datetime(2026, 11, 1))
    assert [e.source_event_id for e in events] == ["11.2", "11.3"]
    body = m.requests_to("/rest/detection/inbox")[0].json
    assert body["startTime"] == int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp() * 1000)
    e = events[0]
    assert (e.severity, e.affected_host, e.timestamp) == ("high", "trader-ws-1", datetime.fromtimestamp(1763632800, tz=timezone.utc))
    assert events[1].cve_ids == ["CVE-2017-0144"]


def test_sensors_paginate_on_one_session(cr):
    m, st = cr
    a = _adapter()
    a.fetch_events()
    devices = a.fetch_devices()
    assert len(devices) == 1300 and st["logins"] == 1  # events + devices share the login
    assert [c.json["offset"] for c in m.requests_to("/rest/sensors/query")] == [0, 1000]
    d0, d1, d2, d3 = devices[:4]
    assert (d0.device_id, d0.host_name, d0.ip_address, d0.os_name, d0.agent_status, d0.isolated) == (
        "s0", "m0000", "10.7.0.0", "Windows_10", "online", False)
    assert (d1.agent_status, d1.isolated) == ("offline", True)
    assert (d2.agent_status, d3.agent_status) == ("stale", "inactive")
    assert d0.last_seen == datetime(2025, 11, 20, 10, tzinfo=timezone.utc)   # lastPylumUpdateTimestampMs
    assert d2.raw["outdated"] is True and d0.raw["fwStatus"] == "DISABLED"   # the whole sensor record is kept


def test_server_error_is_clean(cr):
    _, st = cr
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"MalOp inbox returned 500"):
        _adapter().fetch_events()
