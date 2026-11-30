"""Contract: Halo ITSM API (halo.haloservicedesk.com/apidoc). OAuth2 client credentials at
{auth}/token (form: grant_type, client_id, client_secret, scope=all) -> bearer token; POST /api/Tickets
and POST /api/Actions take a JSON ARRAY of objects; GET /api/Tickets/{id}; GET /api/Tickets?count=."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.halo_itsm import HaloAdapter
from tests.vendor_mock import VendorMock, no_auth

CID, CSECRET = "caiva-app", "halo-secret-1"


@pytest.fixture()
def halo(monkeypatch):
    st = {"tokens": set(), "issued": 0, "tickets": {}, "actions": []}
    m = VendorMock()

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, CSECRET):
            return 401, {"error": "invalid_client"}
        st["issued"] += 1
        tok = f"tok-{st['issued']}"
        st["tokens"].add(tok)
        return {"access_token": tok, "token_type": "Bearer", "expires_in": 3600}

    authed = lambda r: r.headers.get("authorization", "")[7:] in st["tokens"]  # noqa: E731

    def upsert(r):
        if not isinstance(r.json, list) or not r.json:
            return 400, {"error": "expected an array"}
        obj = r.json[0]
        if obj.get("id"):
            t = st["tickets"].get(obj["id"])
            if not t:
                return 404, {"error": "not found"}
            t.update(obj)
            return t
        if not obj.get("summary"):
            return 400, {"error": "summary required"}
        tid = 500 + len(st["tickets"])
        st["tickets"][tid] = {"id": tid, "status_id": 1, "status_name": "New",
                              "lastactiondate": "2026-11-28T10:00:00Z", **obj}
        return 201, st["tickets"][tid]

    def get_one(r):
        t = st["tickets"].get(int(r.match.group(1)))
        return t if t else (404, {"error": "not found"})

    def action(r):
        if not isinstance(r.json, list) or not r.json[0].get("ticket_id"):
            return 400, {"error": "ticket_id required"}
        st["actions"].append(r.json[0])
        return 201, {"id": len(st["actions"]), **r.json[0]}

    m.route("POST", "/auth/token", auth=no_auth, form={"grant_type": "client_credentials", "client_id": None,
                                                       "client_secret": None, "scope": "all"}, reply=token)
    m.route("GET", "/api/Tickets", auth=authed, query={"count", "page_size", "page_no", "pageinate"},
            reply=lambda r: {"record_count": len(st["tickets"]), "tickets": list(st["tickets"].values())[:1]})
    m.route("POST", "/api/Tickets", auth=authed, reply=upsert)
    m.route("GET", r"/api/Tickets/(\d+)", auth=authed, reply=get_one)
    m.route("POST", "/api/Actions", auth=authed, reply=action)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(base, secret=CSECRET):
    return HaloAdapter(console_url=base, credentials={"client_id": CID, "client_secret": secret}, config={})


def test_test_connection_ok_and_bad_secret(halo):
    m, _ = halo
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "nope-secret").test_connection()
    assert not bad.success and "token request failed (401)" in bad.message and "nope-secret" not in bad.message


def test_push_sync_close_and_reauth_on_expired_token(halo):
    m, st = halo
    a = _a(m.base)
    tid = a.create_ticket(TicketRequest(kind="vulnerability", summary="CVE-2026-2 on db01", description="Patch",
                                        severity="high", external_id="7"))
    assert st["tickets"][int(tid)]["priority_id"] == 2 and st["tickets"][int(tid)]["details"] == "Patch"
    st["tokens"].clear()  # Halo revoked / expired the token -> one re-auth, then success
    s = a.fetch_statuses([tid, "999"])  # 999 deleted -> skipped
    assert [x.normalised_status for x in s] == ["new"] and st["issued"] == 2
    assert a.close_ticket(tid, "patched in change CHG-1")
    t = st["tickets"][int(tid)]
    assert t["status_id"] == 9 and t["details"] == "Patch"  # body kept, note added as an action
    assert st["actions"] == [{"ticket_id": int(tid), "note": "patched in change CHG-1"}]
    assert a.fetch_statuses([tid])[0].normalised_status == "closed"


def test_server_error_is_clean(halo):
    m, _ = halo
    m.route("GET", r"/api/Tickets/(\d+)", reply=(500, {"error": "db down"}))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"fetch_statuses failed \(500\)"):
        _a(m.base).fetch_statuses(["501"])
