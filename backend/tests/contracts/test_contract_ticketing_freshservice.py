"""Contract: Freshservice API v2 (api.freshservice.com/v2). Basic `<api key>:X`;
POST /api/v2/tickets (email|requester_id, subject, description, status, priority required) -> 201 {"ticket"};
PUT /api/v2/tickets/{id}; POST /api/v2/tickets/{id}/notes {"body"}; GET /api/v2/tickets/{id}?include=stats
(404 once deleted); GET /api/v2/tickets?per_page=&page=."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.freshservice import FreshserviceAdapter
from tests.vendor_mock import VendorMock, basic

KEY = "fs-key-1"


@pytest.fixture()
def fs(monkeypatch):
    tickets, notes = {}, []
    auth = basic(KEY, "X")
    m = VendorMock()

    def create(r):
        t = r.json
        if not ({"subject", "description", "status", "priority"} <= set(t) and (t.get("email") or t.get("requester_id"))):
            return 400, {"description": "Validation failed", "errors": [{"field": "email", "code": "missing_field"}]}
        tid = 300 + len(tickets)
        tickets[tid] = {"id": tid, "updated_at": "2026-11-28T10:00:00Z", "stats": {"resolved_at": None}, **t}
        return 201, {"ticket": tickets[tid]}

    def put(r):
        t = tickets.get(int(r.match.group(1)))
        if not t:
            return 404, {"code": "access_denied"}
        t.update(r.json)
        if r.json.get("status") == 4:
            t["stats"]["resolved_at"] = "2026-11-29T08:00:00Z"
        return {"ticket": t}

    def get_one(r):
        t = tickets.get(int(r.match.group(1)))
        return {"ticket": t} if t else (404, {"code": "access_denied", "message": "not found"})

    def note(r):
        notes.append(r.json)
        return 201, {"conversation": {"id": len(notes), **r.json}}

    m.route("GET", "/api/v2/tickets", auth=auth, query={"per_page", "page"}, reply={"tickets": []})
    m.route("POST", "/api/v2/tickets", auth=auth, json={"subject"}, reply=create)
    m.route("PUT", r"/api/v2/tickets/(\d+)", auth=auth, json=set(), reply=put)
    m.route("POST", r"/api/v2/tickets/(\d+)/notes", auth=auth, json={"body"}, reply=note)
    m.route("GET", r"/api/v2/tickets/(\d+)", auth=auth, query={"include"}, reply=get_one)
    m.start(monkeypatch)
    yield m, tickets, notes
    m.stop()


def _a(base, key=KEY):
    return FreshserviceAdapter(console_url=base, credentials={"api_key": key},
                               config={"requester_email": "secops@bank.example", "group_id": "17"})


def test_test_connection_ok_and_bad_key(fs):
    m = fs[0]
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "bad-key").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-key" not in bad.message


def test_push_status_sync_and_close(fs):
    m, tickets, notes = fs
    a = _a(m.base)
    tid = a.create_ticket(TicketRequest(kind="vulnerability", summary="CVE-2026-4 on web01", description="a & b",
                                        severity="critical", external_id="4"))
    t = tickets[int(tid)]
    assert t["priority"] == 4 and t["group_id"] == 17 and "a &amp; b" in t["description"]
    assert [s.normalised_status for s in a.fetch_statuses([tid, "999"])] == ["new"]  # deleted one skipped
    assert a.close_ticket(tid, "patched")
    assert notes == [{"body": "patched", "private": False}]
    s = a.fetch_statuses([tid])[0]
    assert s.normalised_status == "resolved" and s.status == "Resolved" and s.resolved_at.day == 29


def test_server_error_is_clean(fs):
    m = fs[0]
    m.route("GET", r"/api/v2/tickets/(\d+)", reply=(500, {"message": "internal"}))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"fetch_status failed \(500\)"):
        _a(m.base).fetch_statuses(["300"])
