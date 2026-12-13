"""Contract: Auth0 Management API v2 logs (auth0.com/docs/api/management/v2/logs/get-logs).
Token: POST https://{domain}/oauth/token JSON {grant_type: client_credentials, client_id,
client_secret, audience: https://{domain}/api/v2/}. GET /api/v2/logs?q=date:[iso TO *]&sort=date:1
&per_page(<=100)&page (0-based) returns a JSON array; after a full first page the rest follow by checkpoint
GET /api/v2/logs?from=<log_id>&take(<=100), the events after that log id; an empty page is the end."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.auth0 import Auth0Adapter
from tests.vendor_mock import VendorMock

DOMAIN, CID, SECRET = "https://bank.eu.auth0.com", "cid-1", "auth0-SECRET"
LOGS = [
    {"log_id": "l1", "date": "2026-11-27T08:15:00.000Z", "type": "gd_auth_succeed", "ip": "203.0.113.9",
     "user_id": "auth0|u1", "user_name": "ana@bank.example", "description": "Guardian authentication succeeded",
     "hostname": "bank.eu.auth0.com"},
    {"log_id": "l2", "date": "2026-11-27T08:16:00.000Z", "type": "gd_auth_failed", "ip": "198.51.100.4",
     "user_id": "auth0|u2", "user_name": "bob@bank.example", "description": "Wrong OTP"},
    {"log_id": "l3", "date": "2026-11-27T08:17:00.000Z", "type": "pwd_leak", "ip": "192.0.2.7",
     "user_id": "auth0|u3", "description": "Breached password"},
]


@pytest.fixture()
def auth0(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("bank.eu.auth0.com")

    def token(r):
        b = r.json
        if (b.get("grant_type"), b.get("client_id"), b.get("client_secret")) != ("client_credentials", CID, SECRET):
            return 401, {"error": "access_denied", "error_description": "Unauthorized"}
        if b.get("audience") != f"{DOMAIN}/api/v2/":
            return 403, {"error": "access_denied", "error_description": "Service not enabled within domain"}
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "scope": "read:logs", "expires_in": 86400, "token_type": "Bearer"}

    def live(r):
        h = r.headers.get("authorization", "")
        return h[7:] in st["issued"] and h[7:] not in st["expired"]

    def logs(r):
        if st["fail"]:
            return 500, {"statusCode": 500, "error": "Internal Server Error"}
        if "from" in r.query:  # checkpoint paging: the events after that log id
            ids = [x["log_id"] for x in LOGS]
            if r.query["from"] not in ids or set(r.query) - {"from", "take"}:
                return 400, {"statusCode": 400, "error": "Bad Request", "message": "bad checkpoint query"}
            take, at = int(r.query.get("take", 50)), ids.index(r.query["from"]) + 1
            return LOGS[at:at + take]
        per, page = int(r.query["per_page"]), int(r.query.get("page", 0))
        if per > 100:
            return 400, {"statusCode": 400, "error": "Bad Request", "message": "per_page must be <= 100"}
        return LOGS[page * per:(page + 1) * per]

    m.route("POST", "/oauth/token", json={"grant_type", "client_id", "client_secret", "audience"}, reply=token)
    m.route("GET", "/api/v2/logs", auth=live, query={"q", "sort", "per_page", "page", "include_totals", "fields", "from", "take"},
            reply=logs)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return Auth0Adapter(console_url=DOMAIN, credentials={"client_id": CID, "client_secret": secret})


def test_test_connection(auth0):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_and_maps_mfa(auth0, monkeypatch):
    m, _ = auth0
    monkeypatch.setattr("grc.modules.connectors.providers.auth0._PER_PAGE", 2)  # 2-row pages
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["l1", "l2", "l3"]
    reqs = m.requests_to("/api/v2/logs")
    assert reqs[0].query == {"per_page": "2", "sort": "date:1", "page": "0",
                             "q": "date:[2026-11-27T00:00:00Z TO *]"}
    # a full first page continues by checkpoint from its last log id until an empty page
    assert [r.query for r in reqs[1:]] == [{"from": "l2", "take": "2"}, {"from": "l3", "take": "2"}]
    ok, failed, leak = events
    assert (ok.user, ok.affected_ip, ok.mfa, ok.affected_host) == ("ana@bank.example", "203.0.113.9", True, None)
    assert ok.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (failed.mfa, failed.severity) == (False, "low")
    assert (leak.user, leak.mfa, leak.severity, leak.privileged) == ("auth0|u3", None, "high", None)


def test_expired_token_is_refreshed_once(auth0):
    m, st = auth0
    a = _a()
    a.fetch_events()
    st["expired"].add("tok1")
    assert len(a.fetch_events()) == 3 and st["issued"] == ["tok1", "tok2"]


def test_server_error_is_clean(auth0):
    _, st = auth0
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"Auth0 log read failed \(500\)"):
        _a().fetch_events()
