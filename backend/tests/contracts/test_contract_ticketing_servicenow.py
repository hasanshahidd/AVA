"""Contract: ServiceNow Table API (developer.servicenow.com, REST Table API).
Basic auth; POST /api/now/table/{table} -> 201 {"result": {...}}; PATCH /api/now/table/{table}/{sys_id}
(by sys_id only, a record number is a 404); GET /api/now/table/{table}?sysparm_query=numberIN...;
unknown sysparm_* parameters are refused here as a strict server would."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import re
import uuid

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.servicenow import ServiceNowAdapter
from tests.vendor_mock import VendorMock, basic

USER, PASSWORD = "svc_caiva", "sn-pass-1"
_PARAMS = {"sysparm_query", "sysparm_fields", "sysparm_limit", "sysparm_offset"}


@pytest.fixture()
def sn(monkeypatch):
    rows = {}
    auth = basic(USER, PASSWORD)
    m = VendorMock()

    def create(r):
        if not r.json.get("short_description"):
            return 400, {"error": {"message": "short_description required"}}
        sys_id = uuid.uuid4().hex
        rows[sys_id] = {"sys_id": sys_id, "number": f"INC{10000 + len(rows):07d}", "state": "1",
                        "sys_updated_on": "2026-11-28 10:00:00", **r.json}
        return 201, {"result": rows[sys_id]}

    def patch(r):
        sys_id = r.match.group(1)
        if sys_id not in rows:
            return 404, {"error": {"message": "No Record found"}}
        rows[sys_id].update(r.json)
        return {"result": rows[sys_id]}

    def query(r):
        q = r.query.get("sysparm_query", "")
        if q.startswith("numberIN"):
            wanted = set(q[len("numberIN"):].split(","))
            hits = [x for x in rows.values() if x["number"] in wanted]
        elif m_ := re.fullmatch(r"number=(\S+)", q):
            hits = [x for x in rows.values() if x["number"] == m_.group(1)]
        else:
            hits = list(rows.values())
        return {"result": hits[: int(r.query.get("sysparm_limit", "10000"))]}

    m.route("GET", "/api/now/table/sys_user", auth=auth, query=_PARAMS, reply={"result": [{"sys_id": "u1"}]})
    m.route("POST", "/api/now/table/incident", auth=auth, json={"short_description"}, reply=create)
    m.route("PATCH", r"/api/now/table/incident/([0-9a-f]{32})", auth=auth, json=set(), reply=patch)
    m.route("PATCH", r"/api/now/table/incident/(.+)", auth=auth, reply=(404, {"error": {"message": "No Record found"}}))
    m.route("GET", "/api/now/table/incident", auth=auth, query=_PARAMS, reply=query)
    m.start(monkeypatch)
    yield m, rows
    m.stop()


def _a(base, password=PASSWORD):
    return ServiceNowAdapter(console_url=base, credentials={"username": USER, "password": password}, config={})


def test_test_connection_ok_and_bad_credentials(sn):
    m, _ = sn
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "wrong-pass").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "wrong-pass" not in bad.message


def test_push_status_sync_in_batches_and_close_by_number(sn):
    m, rows = sn
    a = _a(m.base)
    req = TicketRequest(kind="vulnerability", summary="CVE-2026-1 on web01", description="Patch",
                        severity="critical", external_id="42")
    number = a.create_ticket(req)
    assert number.startswith("INC") and next(iter(rows.values()))["priority"] == "1"
    numbers = [number] + [a.create_ticket(TicketRequest(kind="vulnerability", summary=f"s{i}", description="d",
                                                        severity="low", external_id=str(i))) for i in range(149)]
    st = a.fetch_statuses(numbers)
    assert len(st) == 150 and {s.normalised_status for s in st} == {"new"}
    assert len(m.requests_to("/api/now/table/incident", "GET")) == 2  # 100-number batches
    assert a.close_ticket(number, "patched")  # number -> sys_id lookup, then PATCH by sys_id
    rec = next(r for r in rows.values() if r["number"] == number)
    assert rec["state"] == "6" and rec["close_notes"] == "patched"
    s = a.fetch_statuses([number])[0]
    assert s.normalised_status == "resolved" and s.resolution_note == "patched"


def test_server_error_is_clean(sn):
    m, _ = sn
    m.route("GET", "/api/now/table/incident", reply=(500, {"error": {"message": "boom"}}))
    m.routes.insert(0, m.routes.pop())
    with pytest.raises(RuntimeError, match=r"fetch_statuses failed \(500\)"):
        _a(m.base).fetch_statuses(["INC0010000"])
