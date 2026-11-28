"""OneLogin identity connector, offline: registry entry, test_connection ok / rejected,
one documented-shape fetch, auth failure as a clean error, subdomain validation."""
from datetime import datetime, timedelta

import pytest

from grc.modules.connectors.base import SiemAdapter
from grc.modules.connectors.providers.onelogin import OneLoginAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret

ROUTES = [
    ("POST", "bank.onelogin.com/auth/oauth2/v2/token", FakeResp(200, {"access_token": "tok", "expires_in": 36000})),
    ("GET", "bank.onelogin.com/api/1/events", FakeResp(200, {
        "status": {"error": False, "code": 200}, "pagination": {"after_cursor": None},
        "data": [{"id": 1, "created_at": "2026-11-27T08:15:00Z", "event_type_id": 6, "user_name": "Ana",
                  "ipaddr": "203.0.113.9", "risk_score": 45, "error_description": "Incorrect password"}]})),
]


def _a(sub="bank"):
    return OneLoginAdapter(console_url=None, credentials={"client_id": "cid", "client_secret": SECRET},
                           config={"subdomain": sub})


def test_registered_non_beta():
    meta = PROVIDER_REGISTRY["onelogin"]
    assert meta.category == "identity" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, SiemAdapter)
    assert {f.key: f.is_credential for f in meta.fields} == {"subdomain": False, "client_id": True,
                                                             "client_secret": True}


def test_connection_ok_and_rejected(monkeypatch):
    http = FakeHTTP(ROUTES).install(monkeypatch)
    assert _a().test_connection().success
    assert http.calls[0][2]["auth"] == ("cid", SECRET) and http.calls[0][2]["json"] == {"grant_type": "client_credentials"}
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _a().test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)


def test_fetch_maps_event(monkeypatch):
    http = FakeHTTP(ROUTES).install(monkeypatch)
    [e] = _a().fetch_events(since=datetime.utcnow() - timedelta(days=1))
    assert (e.source_event_id, e.severity, e.user, e.affected_ip) == ("1", "medium", "Ana", "203.0.113.9")
    assert e.timestamp.tzinfo is not None and e.cve_ids == []
    assert http.calls[-1][2]["headers"]["Authorization"] == "Bearer tok"


def test_auth_failure_is_clean_error(monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    with pytest.raises(RuntimeError, match="401") as exc:
        _a().fetch_events()
    assert_no_secret(exc.value)
    result = _a().run_sync()
    assert not result.success and result.errors
    assert_no_secret(result.errors)


@pytest.mark.parametrize("sub", ["", "evil.example.com/x", "a b", "bank.onelogin.com"])
def test_rejects_bad_subdomain(sub):
    res = _a(sub).test_connection()
    assert not res.success and "subdomain" in res.message
