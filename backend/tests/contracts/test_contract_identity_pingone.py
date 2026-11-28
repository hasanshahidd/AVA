"""Contract: PingOne Platform audit activities (apidocs.pingidentity.com/pingone/platform/v1/api/#audit-activities).
Token: POST auth.pingone.{tld}/{envId}/as/token, HTTP basic client_id:client_secret, form
grant_type=client_credentials. GET api.pingone.{tld}/v1/environments/{envId}/activities?filter=&limit=
-> _embedded.activities[], next page at _links.next.href."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.pingone import PingOneAdapter
from tests.vendor_mock import VendorMock, basic

ENV, CID, SECRET = "env-1", "cid-1", "ping-SECRET"
API = f"https://api.pingone.eu/v1/environments/{ENV}"
ACTS = [
    {"id": "a1", "recordedAt": "2026-11-27T08:15:00.000Z", "action": {"type": "USER.ACCESS_DENIED"},
     "result": {"status": "FAILED", "description": "Invalid password"},
     "actors": {"user": {"id": "u1", "name": "ana", "type": "USER"}}},
    {"id": "a2", "recordedAt": "2026-11-27T08:20:00.000Z", "action": {"type": "USER.RISK_EVALUATION"},
     "result": {"status": "FAILED", "description": "High risk"},
     "actors": {"user": {"id": "u2", "name": "bob", "type": "USER"}}},
]


@pytest.fixture()
def ping(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("auth.pingone.eu", "api.pingone.eu")

    def token(_r):
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "token_type": "Bearer", "expires_in": 3600}

    def live(r):
        h = r.headers.get("authorization", "")
        return h[7:] in st["issued"] and h[7:] not in st["expired"]

    def acts(r):
        if st["fail"]:
            return 500, {"code": "UNEXPECTED_ERROR"}
        if not r.query.get("filter", "").startswith("recordedat gt "):
            return 400, {"code": "INVALID_FILTER"}
        if r.query.get("cursor") == "c2":
            return {"_embedded": {"activities": ACTS[1:]}, "_links": {"self": {"href": f"{API}/activities"}}}
        return {"_embedded": {"activities": ACTS[:1]},
                "_links": {"next": {"href": f"{API}/activities?cursor=c2&filter={r.query['filter']}"}}}

    m.route("POST", f"/{ENV}/as/token", auth=basic(CID, SECRET), form={"grant_type": "client_credentials"},
            reply=token)
    m.route("GET", f"/v1/environments/{ENV}/activities", auth=live, query={"filter", "limit", "cursor"},
            required={"filter"}, reply=acts)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return PingOneAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                          config={"region": "eu", "environment_id": ENV})


def test_test_connection(ping):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_next_href_and_maps(ping):
    m, _ = ping
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["a1", "a2"]
    assert m.requests_to(f"/v1/environments/{ENV}/activities")[0].query["filter"] == \
        'recordedat gt "2026-11-27T00:00:00Z"'
    a1, a2 = events
    assert (a1.user, a1.severity, a1.rule_name) == ("ana", "low", "USER.ACCESS_DENIED")
    assert (a2.user, a2.severity) == ("bob", "medium")
    assert a1.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    # PingOne activities carry no device, MFA or role flag: never guessed.
    assert (a1.affected_host, a1.mfa, a1.privileged) == (None, None, None)


def test_expired_token_is_refreshed_once(ping):
    m, st = ping
    a = _a()
    a.fetch_events()
    st["expired"].add("tok1")
    assert len(a.fetch_events()) == 2 and st["issued"] == ["tok1", "tok2"]


def test_server_error_is_clean(ping):
    _, st = ping
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"PingOne audit activity read failed \(500\)"):
        _a().fetch_events()
