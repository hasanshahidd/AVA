"""Contract: Keycloak Admin REST API realm events (keycloak.org/docs-api/latest/rest-api/#_realms_admin).
Token: POST {base}/realms/{realm}/protocol/openid-connect/token (form client_credentials). GET
{base}/admin/realms/{realm}/events?dateFrom=YYYY-MM-DD&first=&max= returns a JSON array, newest first;
a page shorter than `max` is the last. Access tokens live 5 minutes (401 after)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import keycloak
from grc.modules.connectors.providers.keycloak import KeycloakAdapter
from tests.vendor_mock import VendorMock

REALM, CID, SECRET = "bank", "caiva", "kc-SECRET"
T0 = int(datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc).timestamp() * 1000)
EVENTS = [
    {"id": "k1", "time": T0, "type": "LOGIN", "realmId": "bank", "clientId": "account-console",
     "userId": "u1", "ipAddress": "203.0.113.9", "details": {"username": "ana", "auth_method": "openid-connect"}},
    {"id": "k2", "time": T0 - 60_000, "type": "LOGIN_ERROR", "realmId": "bank", "clientId": "account-console",
     "userId": "u2", "ipAddress": "198.51.100.4", "error": "user_temporarily_disabled",
     "details": {"username": "bob"}},
    {"id": "k3", "time": T0 - 120_000, "type": "LOGIN_ERROR", "realmId": "bank", "clientId": "account-console",
     "ipAddress": "192.0.2.7", "error": "invalid_user_credentials", "details": {"username": "carl"}},
]


@pytest.fixture()
def kc(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock()
    monkeypatch.setattr(keycloak, "_PAGE", 2)  # two-event pages so first/max paging is exercised

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, SECRET):
            return 401, {"error": "unauthorized_client", "error_description": "Invalid client or Invalid client credentials"}
        st["issued"].append(f"eyJ.tok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "expires_in": 300, "token_type": "Bearer"}

    def live(r):
        h = r.headers.get("authorization", "")
        return h[7:] in st["issued"] and h[7:] not in st["expired"]

    def events(r):
        if st["fail"]:
            return 500, {"error": "unknown_error"}
        first, mx = int(r.query.get("first", 0)), int(r.query.get("max", 100))
        return EVENTS[first:first + mx]

    m.route("POST", f"/realms/{REALM}/protocol/openid-connect/token", form={"grant_type": "client_credentials"},
            reply=token)
    m.route("GET", f"/admin/realms/{REALM}/events", auth=live,
            query={"client", "dateFrom", "dateTo", "first", "ipAddress", "max", "type", "user"}, reply=events)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, secret=SECRET):
    return KeycloakAdapter(console_url=base, credentials={"client_id": CID, "client_secret": secret},
                           config={"realm": REALM})


def test_test_connection(kc):
    m, _ = kc
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_first_max_and_maps(kc):
    m, _ = kc
    events = _a(m.base).fetch_events(since=datetime(2026, 11, 27))  # naive, like last_sync_at
    assert [e.source_event_id for e in events] == ["k1", "k2", "k3"]
    reqs = m.requests_to(f"/admin/realms/{REALM}/events")
    assert [(r.query["first"], r.query["max"]) for r in reqs] == [("0", "2"), ("2", "2")]
    assert reqs[0].query["dateFrom"] == "2026-11-27"
    ok, locked, failed = events
    assert (ok.user, ok.affected_ip, ok.severity) == ("ana", "203.0.113.9", "info")
    assert ok.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (locked.user, locked.severity, failed.severity) == ("bob", "medium", "low")
    # Keycloak events carry no device, MFA or role flag: never guessed.
    assert (ok.affected_host, ok.mfa, ok.privileged) == (None, None, None)


def test_expired_token_is_refreshed_once(kc):
    m, st = kc
    a = _a(m.base)
    a.fetch_events()
    st["expired"].add("eyJ.tok1")
    assert len(a.fetch_events()) == 3 and st["issued"] == ["eyJ.tok1", "eyJ.tok2"]


def test_server_error_is_clean(kc):
    m, st = kc
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"Keycloak event read failed \(500\)"):
        _a(m.base).fetch_events()
