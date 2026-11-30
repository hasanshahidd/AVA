"""Contract: Microsoft Defender for Endpoint API (learn.microsoft.com/defender-endpoint/api/exposed-apis-list).
Token: POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token (client_credentials,
scope=https://api.securitycenter.microsoft.com/.default). GET /api/alerts, /api/machines and
/api/machineactions take OData $top/$filter/$orderby; more rows come via @odata.nextLink."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.defender import DefenderAdapter
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET = "ten-1", "app-1", "mde-secret-1"
API = "https://api.securitycenter.microsoft.com"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
ODATA = {"$top", "$filter", "$orderby", "$skip", "$skiptoken"}


def _odata(rows, path):
    def reply(r):
        if "$top" in r.query and int(r.query["$top"]) > 10000:
            return 400, {"error": {"code": "InvalidRequestBody", "message": "$top max 10000"}}
        skip = int(r.query.get("$skiptoken") or 0)
        page, nxt = rows(r)[skip:skip + 2], skip + 2
        body = {"@odata.context": f"{API}/api/$metadata", "value": page}
        if nxt < len(rows(r)):
            body["@odata.nextLink"] = f"{API}{path}?$skiptoken={nxt}"
        return body
    return reply


@pytest.fixture()
def mde(monkeypatch):
    st = {"n": 0, "valid": set(), "fail": False}
    alerts = [{"id": f"da{i}", "title": "Suspicious PowerShell", "severity": "High", "computerDnsName": f"ws{i}",
               "alertCreationTime": "2026-11-20T10:00:00Z", "description": "d",
               "entities": [{"entityType": "Ip", "ipAddress": "10.9.0.1"}]} for i in range(3)]
    machines = [
        {"id": "m1", "computerDnsName": "ws1.bank.local", "lastIpAddress": "10.0.0.1", "osPlatform": "Windows11",
         "healthStatus": "Active", "lastSeen": NOW,
         "ipAddresses": [{"ipAddress": "10.0.0.1", "macAddress": "00155D010203", "type": "Ethernet"}]},
        {"id": "m2", "computerDnsName": "ws2.bank.local", "lastIpAddress": "10.0.0.2", "healthStatus": "Inactive",
         "lastSeen": "2026-09-01T00:00:00Z", "ipAddresses": []},
        {"id": "m3", "computerDnsName": "ws3.bank.local", "healthStatus": "ImpairedCommunication", "ipAddresses": []},
    ]
    actions = {"Isolate": [{"machineId": "m1", "type": "Isolate", "status": "Succeeded",
                            "lastUpdateDateTimeUtc": "2026-11-20T10:00:00Z"},
                           {"machineId": "m2", "type": "Isolate", "status": "Succeeded",
                            "lastUpdateDateTimeUtc": "2026-11-01T10:00:00Z"}],
               "Unisolate": [{"machineId": "m2", "type": "Unisolate", "status": "Succeeded",
                              "lastUpdateDateTimeUtc": "2026-11-02T10:00:00Z"}]}

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, SECRET):
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."}
        st["n"] += 1
        st["valid"] = {f"tok{st['n']}"}
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": f"tok{st['n']}"}

    def auth(r):
        return r.headers.get("authorization", "").removeprefix("Bearer ") in st["valid"]

    def actions_rows(r):
        f = r.query.get("$filter") or ""
        kind = "Unisolate" if "'Unisolate'" in f else "Isolate"
        assert "status eq 'Succeeded'" in f
        return actions[kind]

    def alerts_reply(r):
        if st["fail"]:
            return 503, {"error": {"code": "ServiceUnavailable"}}
        return _odata(lambda _r: alerts, "/api/alerts")(r)

    m = VendorMock("login.microsoftonline.com", "api.securitycenter.microsoft.com")
    m.route("POST", f"/{TENANT}/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "client_id": None, "client_secret": None,
                  "scope": "https://api.securitycenter.microsoft.com/.default"}, reply=token)
    m.route("GET", "/api/alerts", auth=auth, query=ODATA, reply=alerts_reply)
    m.route("GET", "/api/machines", auth=auth, query=ODATA, reply=_odata(lambda _r: machines, "/api/machines"))
    m.route("GET", "/api/machineactions", auth=auth, query=ODATA, required={"$filter"},
            reply=_odata(actions_rows, "/api/machineactions"))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(secret=SECRET):
    return DefenderAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                           config={"tenant_id": TENANT})


def test_test_connection_and_bad_secret(mde):
    assert _adapter().test_connection().success
    bad = _adapter("bad-secret-9").test_connection()
    assert not bad.success and "401" in bad.message and "bad-secret-9" not in bad.message


def test_alerts_follow_next_link_and_reauth(mde):
    m, st = mde
    a = _adapter()
    events = a.fetch_events(since=datetime(2026, 11, 1))
    assert [e.source_event_id for e in events] == ["da0", "da1", "da2"]
    calls = m.requests_to("/api/alerts")
    assert len(calls) == 2 and calls[0].query["$filter"] == "alertCreationTime gt 2026-11-01T00:00:00Z"
    assert calls[1].query == {"$skiptoken": "2"}  # the nextLink carries the query
    e = events[0]
    assert (e.severity, e.affected_host, e.affected_ip) == ("high", "ws0", "10.9.0.1")
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    st["valid"] = set()  # token expired: one 401, then a fresh client-credentials token
    assert len(a.fetch_events()) == 3 and st["n"] == 2


def test_machines_health_and_isolation(mde):
    m, _ = mde
    d1, d2, d3 = _adapter().fetch_devices()
    assert len(m.requests_to("/api/machines")) == 2
    assert (d1.host_name, d1.ip_address, d1.mac_address, d1.os_name, d1.agent_status, d1.isolated) == (
        "ws1.bank.local", "10.0.0.1", "00155D010203", "Windows11", "online", True)
    assert (d2.agent_status, d2.isolated) == ("inactive", False)  # isolated, then released
    assert (d3.agent_status, d3.isolated) == ("unhealthy", False)


def test_server_error_is_clean(mde):
    _, st = mde
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"alerts query failed \(503\)"):
        _adapter().fetch_events()
