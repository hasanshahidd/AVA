"""Contract: Sophos Central APIs (developer.sophos.com). Token: POST id.sophos.com/api/v2/oauth2/token
(form grant_type=client_credentials, client_id, client_secret, scope=token); GET
api.central.sophos.com/whoami/v1 -> tenant id + apiHosts.dataRegion; every data call carries
X-Tenant-ID. SIEM alerts: GET {region}/siem/v1/alerts (limit<=1000, from_date | cursor; has_more +
next_cursor). Endpoints: GET {region}/endpoint/v1/endpoints (pageSize<=500, view, pageFromKey; pages.nextKey)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.sophos_central import SophosCentralAdapter
from tests.vendor_mock import VendorMock

CID, SECRET, TENANT = "sophos-cid", "sophos-secret-1", "ten-42"
REGION = "https://api-eu02.central.sophos.com"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest.fixture()
def sophos(monkeypatch):
    st = {"n": 0, "valid": set(), "fail": False}
    alerts = [{"id": f"al-{i}", "severity": "high", "type": "Event::Endpoint::Threat::Detected",
               "threat": "Troj/Exploit-CVE-2017-11882" if i == 0 else "Mal/Generic-S", "location": f"pc-{i}",
               "created_at": "2026-11-26T09:00:00.000Z", "description": "Malware detected",
               "data": {"source_info": {"ip": f"10.2.0.{i}"}}} for i in range(3)]
    endpoints = [
        {"id": "e1", "hostname": "fin-pc-07", "ipv4Addresses": ["10.2.0.7"], "macAddresses": ["00:50:56:aa:bb:01"],
         "os": {"name": "Windows 11 Enterprise"}, "online": True, "health": {"overall": "good"},
         "lastSeenAt": NOW, "isolation": {"status": "isolated", "adminIsolated": True}},
        {"id": "e2", "hostname": "fin-pc-08", "online": False, "health": {"overall": "good"},
         "lastSeenAt": "2026-06-01T00:00:00.000Z", "isolation": {"status": "notIsolated"}},
        {"id": "e3", "hostname": "fin-pc-09", "online": True, "health": {"overall": "bad"},
         "lastSeenAt": NOW, "isolation": {"status": "notIsolated"}},
    ]

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, SECRET):
            return 400, {"errorCode": "oauth.invalid_client_secret", "message": "Invalid client secret"}
        st["n"] += 1
        st["valid"] = {f"tok{st['n']}"}
        return {"access_token": f"tok{st['n']}", "token_type": "bearer", "expires_in": 3600}

    def auth(r):
        return r.headers.get("authorization", "").removeprefix("Bearer ") in st["valid"]

    def tenant_auth(r):
        return auth(r) and r.headers.get("x-tenant-id") == TENANT

    def siem(r):
        if st["fail"]:
            return 500, {"error": "InternalServerError"}
        if int(r.query.get("limit") or 100) > 1000 or ("cursor" in r.query) == ("from_date" in r.query):
            return 400, {"error": "BadRequest", "message": "exactly one of cursor / from_date"}
        start = int(r.query["cursor"]) if "cursor" in r.query else 0
        page = alerts[start:start + 2]
        more = start + 2 < len(alerts)
        return {"items": page, "has_more": more, "next_cursor": str(start + 2) if more else None}

    def eps(r):
        if int(r.query.get("pageSize") or 50) > 500:
            return 400, {"error": "BadRequest"}
        start = int(r.query.get("pageFromKey") or 0)
        page = endpoints[start:start + 2]
        pages = {"fromKey": str(start), "size": len(page), "maxSize": 500}
        if start + 2 < len(endpoints):
            pages["nextKey"] = str(start + 2)
        return {"items": page, "pages": pages}

    m = VendorMock("id.sophos.com", "api.central.sophos.com", "api-eu02.central.sophos.com")
    m.route("POST", "/api/v2/oauth2/token", form={"grant_type": "client_credentials", "client_id": None,
                                                  "client_secret": None, "scope": "token"}, reply=token)
    m.route("GET", "/whoami/v1", auth=auth, reply={"id": TENANT, "idType": "tenant",
                                                   "apiHosts": {"global": "https://api.central.sophos.com",
                                                                "dataRegion": REGION}})
    m.route("GET", "/siem/v1/alerts", auth=tenant_auth, query={"limit", "from_date", "cursor", "exclude_types"},
            reply=siem)
    m.route("GET", "/endpoint/v1/endpoints", auth=tenant_auth, query={"pageSize", "view", "pageFromKey", "pageTotal"},
            reply=eps)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(secret=SECRET):
    return SophosCentralAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret})


def test_test_connection_and_bad_secret(sophos):
    res = _adapter().test_connection()
    assert res.success and res.details["data_region"] == REGION
    bad = _adapter("wrong-1").test_connection()
    assert not bad.success and "400" in bad.message and "wrong-1" not in bad.message


def test_alerts_follow_cursor_and_reauth(sophos):
    m, st = sophos
    a = _adapter()
    events = a.fetch_events(since=datetime(2026, 11, 1))
    assert [e.source_event_id for e in events] == ["al-0", "al-1", "al-2"]
    calls = m.requests_to("/siem/v1/alerts")
    assert len(calls) == 2 and calls[1].query == {"limit": "1000", "cursor": "2"}
    e = events[0]
    assert (e.severity, e.affected_host, e.affected_ip, e.cve_ids) == ("high", "pc-0", "10.2.0.0", ["CVE-2017-11882"])
    assert e.timestamp == datetime(2026, 11, 26, 9, tzinfo=timezone.utc)
    st["valid"] = set()
    assert len(a.fetch_events()) == 3 and st["n"] == 2


def test_endpoints_inventory_with_isolation(sophos):
    m, _ = sophos
    d1, d2, d3 = _adapter().fetch_devices()
    assert len(m.requests_to("/endpoint/v1/endpoints")) == 2
    assert m.requests_to("/endpoint/v1/endpoints")[1].query["pageFromKey"] == "2"
    assert (d1.host_name, d1.ip_address, d1.mac_address, d1.os_name, d1.agent_status, d1.isolated) == (
        "fin-pc-07", "10.2.0.7", "00:50:56:aa:bb:01", "Windows 11 Enterprise", "online", True)
    assert (d2.agent_status, d2.isolated) == ("stale", False)
    assert d3.agent_status == "unhealthy"


def test_server_error_is_clean(sophos):
    _, st = sophos
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"alerts returned 500"):
        _adapter().fetch_events()
