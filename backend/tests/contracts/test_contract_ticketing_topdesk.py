"""Contract: TOPdesk REST API (developers.topdesk.com, Incident API under /tas/api).
Basic operator login + application password; POST /tas/api/incidents (briefDescription <= 80 chars, a caller:
callerLookup {email} or caller {dynamicName}) -> 201 incident {id, number, ...}; PUT /tas/api/incidents/id/{id}
partial update (completed / closed / action); GET /tas/api/incidents?query=<FIQL>&pageStart=&pageSize=
-> 200 last page, 206 Partial Content when more follow, 204 when nothing matches."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import re
import uuid

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.topdesk import TopdeskAdapter
from tests.vendor_mock import VendorMock, basic

USER, APP_PW = "caiva.operator", "td-app-pw-1"
SERVER_PAGE = 40  # TOPdesk may return fewer than pageSize; 206 says more follow


@pytest.fixture()
def td(monkeypatch):
    incs = {}
    auth = basic(USER, APP_PW)
    m = VendorMock()

    def create(r):
        b = r.json
        if not b.get("briefDescription") or len(b["briefDescription"]) > 80:
            return 400, [{"message": "briefDescription is mandatory and at most 80 characters"}]
        if not (b.get("callerLookup", {}).get("email") or b.get("caller", {}).get("dynamicName")):
            return 400, [{"message": "A caller is mandatory"}]
        iid = str(uuid.uuid4())
        incs[iid] = {"id": iid, "number": f"I 2611 {len(incs) + 1:03d}", "processingStatus": {"name": "Logged"},
                     "completed": False, "closed": False, "onHold": False,
                     "modificationDate": "2026-11-28T10:00:00.000+0000", **b}
        return 201, incs[iid]

    def put(r):
        inc = incs.get(r.match.group(1))
        if not inc:
            return 404, [{"message": "Incident not found"}]
        if r.json.get("closed") and not (r.json.get("completed") or inc["completed"]):
            return 400, [{"message": "An incident must be completed before it is closed"}]
        inc.update(r.json)
        if r.json.get("closed"):
            inc.update(closedDate="2026-11-29T09:30:00.000+0000", processingStatus={"name": "Closed"})
        return inc

    def search(r):
        m_ = re.fullmatch(r"id=in=\(([^)]*)\)", r.query.get("query", ""))
        if not m_:
            return 400, [{"message": "Invalid FIQL query"}]
        hits = [incs[i] for i in m_.group(1).split(",") if i in incs]
        start, size = int(r.query.get("pageStart", 0)), min(int(r.query.get("pageSize", 10)), SERVER_PAGE)
        page = hits[start:start + size]
        if not page:
            return 204, None
        return (206 if start + size < len(hits) else 200), page

    m.route("GET", "/tas/api/incidents", auth=auth, query={"query", "pageStart", "pageSize", "fields"},
            reply=lambda r: search(r) if "query" in r.query else (206, [{"id": "x"}]))
    m.route("POST", "/tas/api/incidents", auth=auth, json={"briefDescription"}, reply=create)
    m.route("PUT", r"/tas/api/incidents/id/([0-9a-f-]{36})", auth=auth, json=set(), reply=put)
    m.start(monkeypatch)
    yield m, incs
    m.stop()


def _a(base, pw=APP_PW, **cfg):
    return TopdeskAdapter(console_url=base, credentials={"username": USER, "app_password": pw},
                          config={"operator_group_id": "f0e1d2c3-0000-4000-8000-000000000001", **cfg})


def test_test_connection_ok_and_bad_password(td):
    m, _ = td
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "bad-app-pw").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-app-pw" not in bad.message


def test_push_paged_status_sync_and_close(td):
    m, incs = td
    a = _a(m.base, caller_email="secops@bank.example", category="Security")
    long = "CVE-2026-6387 regreSSHion remote code execution on the payments gateway web01.prod.bank.example"
    iid = a.create_ticket(TicketRequest(kind="vulnerability", summary=long, description="Patch OpenSSH",
                                        severity="critical", external_id="11", extra_fields={"cve_id": "CVE-2026-6387"}))
    inc = incs[iid]
    assert len(inc["briefDescription"]) == 80 and inc["callerLookup"] == {"email": "secops@bank.example"}
    assert inc["request"].startswith("Severity: critical") and "CVE-2026-6387" in inc["request"]
    assert inc["operatorGroup"]["id"].startswith("f0e1") and inc["category"] == {"name": "Security"}
    ids = [iid] + [_a(m.base).create_ticket(TicketRequest(kind="vulnerability", summary=f"s{i}", description="d",
                                                          severity="low", external_id=str(i))) for i in range(129)]
    assert incs[ids[1]]["caller"] == {"dynamicName": "CAIVA"}
    st = a.fetch_statuses(ids + [str(uuid.uuid4())])  # an unknown id just doesn't match
    assert len(st) == 130 and {s.normalised_status for s in st} == {"new"}
    assert len(m.requests_to("/tas/api/incidents", "GET")) == 4  # batch of 100 = 3 pages (206, 206, 200) + 1
    assert a.close_ticket(iid, "patched to 9.8p1")
    assert incs[iid]["action"] == "patched to 9.8p1" and incs[iid]["actionInvisibleForCaller"] is True
    s = a.fetch_statuses([iid])[0]
    assert s.normalised_status == "closed" and s.status == "Closed" and s.resolved_at.day == 29
    assert s.extra["number"] == "I 2611 001"


def test_no_match_and_server_error_are_clean(td):
    m, _ = td
    assert _a(m.base).fetch_statuses([str(uuid.uuid4())]) == []  # 204 No Content
    m.route("PUT", r"/tas/api/incidents/id/(.+)", reply=(500, [{"message": "internal"}]))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"update_ticket failed \(500\)"):
        _a(m.base).close_ticket(str(uuid.uuid4()), "x")
