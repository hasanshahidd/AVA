"""Contract: Zendesk Support API v2 (developer.zendesk.com/api-reference/ticketing/tickets/tickets/).
Basic auth `{email}/token:{token}`; POST /api/v2/tickets.json {"ticket": {...}};
PUT /api/v2/tickets/{id}.json; GET /api/v2/tickets/show_many.json?ids=1,2 (max 100 ids)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.zendesk import ZendeskAdapter
from tests.vendor_mock import VendorMock, basic

EMAIL, TOKEN = "agent@bank.example", "zd-token-1"


@pytest.fixture()
def zd(monkeypatch):
    tickets = {}
    auth = basic(f"{EMAIL}/token", TOKEN)
    m = VendorMock()

    def create(r):
        t = r.json["ticket"]
        if not t.get("subject") or "body" not in (t.get("comment") or {}):
            return 422, {"error": "RecordInvalid"}
        tid = 1000 + len(tickets)
        tickets[tid] = {"id": tid, "status": "new", "updated_at": "2026-11-28T10:00:00Z", **t}
        return 201, {"ticket": tickets[tid]}

    def update(r):
        tid = int(r.match.group(1))
        if tid not in tickets:
            return 404, {"error": "RecordNotFound"}
        tickets[tid].update({k: v for k, v in r.json["ticket"].items() if k != "comment"})
        return 200, {"ticket": tickets[tid]}

    def show_many(r):
        ids = [int(i) for i in r.query["ids"].split(",")]
        if len(ids) > 100:
            return 400, {"error": "too many ids"}
        return {"tickets": [tickets[i] for i in ids if i in tickets]}

    m.route("GET", "/api/v2/users/me.json", auth=auth, reply={"user": {"id": 7, "email": EMAIL, "role": "agent"}})
    m.route("POST", "/api/v2/tickets.json", auth=auth, json={"ticket"}, reply=create)
    m.route("PUT", r"/api/v2/tickets/(\d+)\.json", auth=auth, json={"ticket"}, reply=update)
    m.route("GET", "/api/v2/tickets/show_many.json", auth=auth, required={"ids"}, reply=show_many)
    m.start(monkeypatch)
    yield m, tickets
    m.stop()


def _adapter(base, token=TOKEN):
    return ZendeskAdapter(console_url=base, credentials={"email": EMAIL, "api_token": token}, config={})


def test_test_connection_calls_users_me(zd):
    m, _ = zd
    assert _adapter(m.base).test_connection().success
    bad = _adapter(m.base, token="wrong").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "wrong" not in bad.message


def test_push_status_sync_and_close(zd):
    m, tickets = zd
    a = _adapter(m.base)
    tid = a.create_ticket(TicketRequest(kind="vulnerability", summary="CVE-2026-1 on web01",
                                        description="Patch it", severity="critical", external_id="42"))
    assert tickets[int(tid)]["priority"] == "urgent"
    ids = [tid] + [a.create_ticket(TicketRequest(kind="vulnerability", summary=f"s{i}", description="d",
                                                 severity="low", external_id=str(i))) for i in range(120)]
    statuses = a.fetch_statuses(ids)
    assert len(statuses) == 121 and len(m.requests_to("/api/v2/tickets/show_many.json")) == 2  # 100-id batches
    assert a.close_ticket(tid, "fixed")
    assert next(s for s in a.fetch_statuses([tid])).normalised_status == "resolved"


def test_server_error_is_clean(zd):
    m, _ = zd
    with pytest.raises(RuntimeError, match=r"update_ticket failed \(404\)"):
        _adapter(m.base).update_ticket("9999", {"status": "open"})
