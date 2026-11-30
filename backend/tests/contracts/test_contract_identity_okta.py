"""Contract: Okta System Log API (developer.okta.com/docs/reference/api/system-log/).
`Authorization: SSWS <token>`; GET /api/v1/logs?since=&limit= returns a JSON array of LogEvents,
paged by `Link: <...>; rel="next"` (polling mode: a next link is always sent, an empty page ends)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.okta import OktaAdapter
from tests.vendor_mock import VendorMock, header

ORG, TOKEN = "https://bank.okta.com", "okta-SECRET-token"
EVENTS = [
    {"uuid": "e1", "published": "2026-11-27T08:15:00.000Z", "eventType": "user.authentication.auth_via_mfa",
     "severity": "INFO", "displayMessage": "Authentication of user via MFA",
     "actor": {"id": "00u1", "type": "User", "alternateId": "ana@bank.example", "displayName": "Ana"},
     "client": {"ipAddress": "203.0.113.9", "device": "Computer"},
     "device": {"id": "guo1", "name": "LT-ANA-042", "os_platform": "WINDOWS"},
     "outcome": {"result": "SUCCESS"}},
    {"uuid": "e2", "published": "2026-11-27T08:16:00.000Z", "eventType": "user.session.access_admin_app",
     "severity": "INFO", "displayMessage": "User accessing Okta admin app",
     "actor": {"id": "00u2", "type": "User", "alternateId": "root@bank.example"},
     "client": {"ipAddress": "198.51.100.4"}, "outcome": {"result": "SUCCESS"}},
    {"uuid": "e3", "published": "2026-11-27T08:17:00.000Z", "eventType": "user.session.start",
     "severity": "WARN", "displayMessage": "User login to Okta",
     "actor": {"id": "00u3", "type": "User", "alternateId": "bob@bank.example"},
     "client": {"ipAddress": "192.0.2.7"}, "outcome": {"result": "FAILURE", "reason": "INVALID_CREDENTIALS"}},
]


@pytest.fixture()
def okta(monkeypatch):
    state = {"fail": False}
    m = VendorMock("bank.okta.com")

    def logs(r):
        if state["fail"]:
            return 500, {"errorCode": "E0000009", "errorSummary": "Internal Server Error"}
        after = r.query.get("after")
        page, cursor = {None: (EVENTS[:2], "c1"), "c1": (EVENTS[2:], "c2"), "c2": ([], "c3")}[after]
        nxt = f'<{ORG}/api/v1/logs?after={cursor}&limit={r.query["limit"]}>; rel="next"'
        return 200, page, {"Link": nxt}

    m.route("GET", "/api/v1/logs", auth=header("Authorization", f"SSWS {TOKEN}"),
            query={"limit", "since", "after"}, required={"limit"}, reply=logs)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(token=TOKEN):
    return OktaAdapter(console_url=ORG, credentials={"api_token": token})


def test_test_connection(okta):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_link_header_and_maps_telemetry(okta):
    m, _ = okta
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["e1", "e2", "e3"]
    assert len(m.requests_to("/api/v1/logs")) == 3  # page 1, page 2, empty polling page
    assert m.calls[0].query["since"] == "2026-11-27T00:00:00.000Z"
    mfa, admin, fail = events
    assert (mfa.affected_host, mfa.affected_ip, mfa.user, mfa.mfa, mfa.privileged) == (
        "LT-ANA-042", "203.0.113.9", "ana@bank.example", True, None)
    assert mfa.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (admin.user, admin.privileged, admin.mfa) == ("root@bank.example", True, None)
    assert (fail.severity, fail.affected_host, fail.mfa, fail.rule_name) == (
        "medium", None, None, "user.session.start")


def test_server_error_is_clean(okta):
    _, state = okta
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Okta System Log read failed \(500\)"):
        _a().fetch_events()
    assert not _a().run_sync().success
