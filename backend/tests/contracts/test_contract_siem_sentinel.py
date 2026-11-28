"""Contract: Microsoft Sentinel (learn.microsoft.com/en-us/rest/api/securityinsights/incidents).
Token: POST https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token (form client_credentials,
scope https://management.azure.com/.default). GET .../Microsoft.SecurityInsights/incidents?api-version=
&$filter=&$orderby=&$top= -> {"value": [...], "nextLink"}; POST .../incidents/{id}/entities?api-version=
-> {"entities": [{"kind": "Ip"|"Host"|"Account", "properties": {...}}]}. ARM answers 401 for an expired token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.sentinel import SentinelAdapter
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET = "t-1111", "c-2222", "client-SECRET-value"
API = "2024-03-01"
INC_PATH = ("/subscriptions/sub1/resourceGroups/rg1/providers/Microsoft.OperationalInsights/workspaces/ws1"
            "/providers/Microsoft.SecurityInsights/incidents")
INCIDENTS = [
    {"id": f"{INC_PATH}/inc-1", "name": "inc-1", "properties": {
        "title": "Exploitation of CVE-2024-3400 on fw01", "severity": "High", "status": "New",
        "description": "PAN-OS GlobalProtect command injection", "incidentNumber": 41,
        "firstActivityTimeUtc": "2026-11-27T08:15:00Z", "createdTimeUtc": "2026-11-27T08:20:00Z",
        "lastModifiedTimeUtc": "2026-11-27T08:30:00Z"}},
    {"id": f"{INC_PATH}/inc-2", "name": "inc-2", "properties": {
        "title": "Password spray", "severity": "Medium", "status": "Active",
        "createdTimeUtc": "2026-11-27T07:00:00Z", "lastModifiedTimeUtc": "2026-11-27T08:00:00Z"}},
    {"id": f"{INC_PATH}/inc-3", "name": "inc-3", "properties": {
        "title": "Rare process", "severity": "Low", "status": "New",
        "createdTimeUtc": "2026-11-27T06:00:00Z", "lastModifiedTimeUtc": "2026-11-27T07:30:00Z"}},
]
ENTITIES = {
    "inc-1": [{"kind": "Ip", "properties": {"address": "203.0.113.9"}},
              {"kind": "Host", "properties": {"hostName": "fw01", "dnsDomain": "bank.local"}},
              {"kind": "Account", "properties": {"accountName": "svc-vpn", "upnSuffix": "bank.example"}}],
    "inc-2": [{"kind": "Account", "properties": {"accountName": "ana"}}],
}


@pytest.fixture()
def sen(monkeypatch):
    state = {"issued": 0, "valid": None, "fail": False, "expire_after_page1": False, "next_host": "management.azure.com"}
    m = VendorMock("login.microsoftonline.com", "management.azure.com")

    def token(r):
        if r.form["client_id"] != CID or r.form["client_secret"] != SECRET:
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret"}
        state["issued"] += 1
        state["valid"] = f"tok-{state['issued']}"
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": state["valid"]}

    arm_auth = lambda r: r.headers.get("authorization") == f"Bearer {state['valid']}"  # noqa: E731

    def incidents(r):
        if r.query["api-version"] != API:
            return 400, {"error": {"code": "InvalidApiVersionParameter"}}
        if state["fail"]:
            return 500, {"error": {"code": "InternalServerError"}}
        if "$skipToken" not in r.query:
            if not r.query.get("$filter", "properties/status ne 'Closed'").startswith("properties/status ne 'Closed'"):
                return 400, {"error": {"code": "BadRequest"}}
            if state["expire_after_page1"]:
                state["valid"] = "expired"  # the next call carries a dead token -> 401 -> re-auth
            nxt = f"https://{state['next_host']}{INC_PATH}?api-version={API}&$skipToken=p2"
            return {"value": INCIDENTS[:2], "nextLink": nxt}
        return {"value": INCIDENTS[2:]}

    def entities(r):
        return {"entities": ENTITIES.get(r.match.group(1), []), "metaData": []}

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token", reply=token,
            form={"grant_type": "client_credentials", "client_id": None, "client_secret": None,
                  "scope": "https://management.azure.com/.default"})
    m.route("GET", INC_PATH, auth=arm_auth, required={"api-version"},
            query={"$filter", "$orderby", "$top", "$skipToken"}, reply=incidents)
    m.route("POST", INC_PATH + r"/([^/]+)/entities", auth=arm_auth, required={"api-version"}, reply=entities)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(secret=SECRET):
    return SentinelAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                           config={"tenant_id": TENANT, "subscription_id": "sub1", "resource_group": "rg1",
                                   "workspace_name": "ws1"})


def test_test_connection(sen):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_nextlink_reauths_and_maps_entities(sen):
    m, state = sen
    state["expire_after_page1"] = True
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["inc-1", "inc-2", "inc-3"]
    assert state["issued"] == 2  # one re-auth after the token died mid-run
    assert "lastModifiedTimeUtc gt 2026-11-27T00:00:00Z" in m.requests_to(INC_PATH)[0].query["$filter"]
    exploit, spray, rare = events
    assert (exploit.severity, exploit.cve_ids, exploit.affected_ip, exploit.affected_host, exploit.user) == (
        "high", ["CVE-2024-3400"], "203.0.113.9", "fw01", "svc-vpn@bank.example")
    assert exploit.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)  # firstActivityTimeUtc
    assert (spray.user, spray.affected_ip, spray.timestamp.hour) == ("ana", None, 7)
    assert (rare.severity, rare.affected_host) == ("low", None)


def test_foreign_nextlink_is_refused(sen):
    m, state = sen
    state["next_host"] = "evil.example.com"
    with pytest.raises(RuntimeError, match="outside management.azure.com"):
        _a().fetch_events()
    assert all(c.host in ("login.microsoftonline.com", "management.azure.com") for c in m.calls)


def test_server_error_is_clean(sen):
    _, state = sen
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Microsoft Sentinel incidents returned 500"):
        _a().fetch_events()
