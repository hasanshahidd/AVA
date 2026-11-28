"""Contract: Microsoft Graph sign-in logs (learn.microsoft.com/en-us/graph/api/signin-list).
Token: POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token (form, client_credentials,
scope https://graph.microsoft.com/.default). GET /v1.0/auditLogs/signIns?$top&$filter&$orderby,
paged by `@odata.nextLink` ($skiptoken). Graph answers 401 for an expired token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.entra import EntraAdapter
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET = "t-1111", "cid-2222", "entra-SECRET"
GRAPH = "https://graph.microsoft.com/v1.0"
SIGNINS = [
    {"id": "s1", "createdDateTime": "2026-11-27T08:15:00Z", "userPrincipalName": "ana@bank.example",
     "appDisplayName": "Office 365", "ipAddress": "203.0.113.9", "riskLevelDuringSignIn": "high",
     "authenticationRequirement": "multiFactorAuthentication", "status": {"errorCode": 0},
     "deviceDetail": {"deviceId": "d1", "displayName": "LT-ANA-042", "operatingSystem": "Windows10"}},
    {"id": "s2", "createdDateTime": "2026-11-27T08:20:00Z", "userPrincipalName": "bob@bank.example",
     "appDisplayName": "Azure Portal", "ipAddress": "198.51.100.4", "riskLevelDuringSignIn": "none",
     "authenticationRequirement": "singleFactorAuthentication",
     "status": {"errorCode": 50126, "failureReason": "Invalid username or password"},
     "deviceDetail": {"deviceId": "", "displayName": "", "operatingSystem": "Linux"}},
]


@pytest.fixture()
def graph(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")

    def token(r):
        if r.form.get("client_id") != CID or r.form.get("client_secret") != SECRET:
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."}
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": st["issued"][-1]}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def signins(r):
        if st["fail"]:
            return 503, {"error": {"code": "ServiceUnavailable"}}
        if r.query.get("$skiptoken") == "p2":
            return {"value": SIGNINS[1:]}
        return {"value": SIGNINS[:1], "@odata.nextLink": f"{GRAPH}/auditLogs/signIns?$skiptoken=p2"}

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default"},
            reply=token)
    m.route("GET", "/v1.0/auditLogs/signIns", auth=live,
            query={"$top", "$filter", "$orderby", "$skiptoken"}, reply=signins)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return EntraAdapter(console_url=None, credentials={"tenant_id": TENANT, "client_id": CID,
                                                       "client_secret": secret})


def test_test_connection(graph):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_next_link_and_maps_telemetry(graph):
    m, _ = graph
    events = _a().fetch_events(since=datetime(2026, 11, 27))  # naive UTC, like last_sync_at
    assert [e.source_event_id for e in events] == ["s1", "s2"]
    assert m.requests_to("/v1.0/auditLogs/signIns")[0].query["$filter"] == "createdDateTime ge 2026-11-27T00:00:00Z"
    ok, bad = events
    assert (ok.affected_host, ok.affected_ip, ok.user, ok.mfa, ok.privileged, ok.severity) == (
        "LT-ANA-042", "203.0.113.9", "ana@bank.example", True, None, "high")
    assert ok.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (bad.affected_host, bad.mfa, bad.severity) == (None, False, "info")


def test_expired_token_is_refreshed_once(graph):
    m, st = graph
    a = _a()
    a.fetch_events()
    st["expired"].add("tok1")
    assert len(a.fetch_events()) == 2
    assert len(m.requests_to(f"/{TENANT}/oauth2/v2.0/token")) == 2 and st["issued"] == ["tok1", "tok2"]


def test_server_error_is_clean(graph):
    _, st = graph
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"sign-in log read failed \(503\)"):
        _a().fetch_events()
