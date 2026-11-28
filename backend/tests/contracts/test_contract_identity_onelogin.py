"""Contract: OneLogin Events API v1 (developers.onelogin.com/api-docs/1/events/get-events).
Token: POST https://{subdomain}.onelogin.com/auth/oauth2/v2/token, HTTP basic client_id:client_secret,
JSON {"grant_type": "client_credentials"}. GET /api/1/events?since=&limit=(<=50) returns
{"status": {...}, "pagination": {"after_cursor": ...}, "data": [...]}; next page via `after_cursor`."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.onelogin import OneLoginAdapter
from tests.vendor_mock import VendorMock, basic

SUB, CID, SECRET = "bank", "cid-1", "ol-SECRET"
_OK = {"error": False, "code": 200, "type": "success", "message": "Success"}
EVENTS = [
    {"id": 9001, "created_at": "2026-11-27T08:15:00.000Z", "event_type_id": 5, "user_id": 11, "user_name": "Ana Ng",
     "ipaddr": "203.0.113.9", "risk_score": 80, "risk_reasons": "Unusual location", "notes": None},
    {"id": 9002, "created_at": "2026-11-27T08:16:00.000Z", "event_type_id": 6, "user_id": 12, "user_name": "Bob Li",
     "ipaddr": "198.51.100.4", "risk_score": 0, "error_description": "Incorrect password"},
]


@pytest.fixture()
def ol(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock(f"{SUB}.onelogin.com")

    def token(_r):
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "created_at": "2026-11-27T08:00:00Z", "expires_in": 36000,
                "refresh_token": "r", "token_type": "bearer", "account_id": 1}

    def live(r):
        h = r.headers.get("authorization", "")
        return h[7:] in st["issued"] and h[7:] not in st["expired"]

    def events(r):
        if st["fail"]:
            return 500, {"status": {"error": True, "code": 500, "type": "Internal Server Error"}}
        if int(r.query.get("limit", 50)) > 50:
            return 400, {"status": {"error": True, "code": 400, "type": "bad request", "message": "limit"}}
        if r.query.get("after_cursor") == "C2":
            return {"status": _OK, "pagination": {"before_cursor": "C1", "after_cursor": None}, "data": EVENTS[1:]}
        return {"status": _OK, "pagination": {"before_cursor": None, "after_cursor": "C2",
                                              "next_link": f"https://{SUB}.onelogin.com/api/1/events?after_cursor=C2"},
                "data": EVENTS[:1]}

    m.route("POST", "/auth/oauth2/v2/token", auth=basic(CID, SECRET), json={"grant_type"}, reply=token)
    m.route("GET", "/api/1/events", auth=live,
            query={"since", "until", "limit", "after_cursor", "before_cursor", "event_type_id", "user_id",
                   "client_id", "directory_id", "id", "resolution", "sort"}, reply=events)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return OneLoginAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                           config={"subdomain": SUB})


def test_test_connection(ol):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_after_cursor_and_maps(ol):
    m, _ = ol
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["9001", "9002"]
    reqs = m.requests_to("/api/1/events")
    assert reqs[0].query == {"since": "2026-11-27T00:00:00Z", "limit": "50"}
    assert reqs[1].query["after_cursor"] == "C2"
    risky, failed = events
    assert (risky.user, risky.affected_ip, risky.severity, risky.rule_name) == (
        "Ana Ng", "203.0.113.9", "high", "onelogin_event_5")
    assert risky.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (failed.severity, failed.message) == ("low", "Bob Li — Incorrect password")
    # The v1 event record has no device, MFA-outcome or admin flag: never guessed.
    assert (risky.affected_host, risky.mfa, risky.privileged) == (None, None, None)


def test_expired_token_is_refreshed_once(ol):
    m, st = ol
    a = _a()
    a.fetch_events()
    st["expired"].add("tok1")
    assert len(a.fetch_events()) == 2 and st["issued"] == ["tok1", "tok2"]


def test_server_error_is_clean(ol):
    _, st = ol
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"OneLogin event read failed \(500\)"):
        _a().fetch_events()
