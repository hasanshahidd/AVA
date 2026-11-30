"""Contract: ManageEngine ServiceDesk Plus REST API v3 (on-prem). Header `authtoken: <technician key>`,
Accept application/vnd.manageengine.sdp.v3+json; every call carries `input_data` (JSON) as a form field
(POST/PUT) or query parameter (GET); bodies carry `response_status`; bad key -> 401 + status failed."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.base import TicketRequest
from grc.modules.connectors.providers.manageengine_sdp import ManageEngineSdpAdapter
from tests.vendor_mock import VendorMock, header

KEY = "SDP-TECH-KEY-1"
OK = {"status_code": 2000, "status": "success"}
FAILED = {"response_status": {"status_code": 4000, "status": "failed"}}


@pytest.fixture()
def sdp(monkeypatch):
    reqs = {}
    m = VendorMock()

    def auth(r):
        return header("authtoken", KEY)(r) and "sdp.v3+json" in r.headers.get("accept", "")

    def create(r):
        body = json.loads(r.form["input_data"])["request"]
        if not body.get("subject"):
            return 400, {"response_status": {"status_code": 4000, "status": "failed",
                                             "messages": [{"field": "subject", "status_code": 4012}]}}
        rid = str(70000 + len(reqs))
        reqs[rid] = {"id": rid, "status": {"name": "Open"},
                     "last_updated_time": {"value": "1764324000000", "display_value": "Nov 28, 2025"}, **body}
        return 201, {"request": reqs[rid], "response_status": OK}

    def update(r):
        rid = r.match.group(1)
        if rid not in reqs:
            return 404, FAILED
        reqs[rid].update(json.loads(r.form["input_data"])["request"])
        if reqs[rid]["status"]["name"] == "Resolved":
            reqs[rid]["resolved_time"] = {"value": "1764406800000"}
        return {"request": reqs[rid], "response_status": OK}

    def one(r):
        rid = r.match.group(1)
        return {"request": reqs[rid], "response_status": OK} if rid in reqs else (404, FAILED)

    m.route("GET", "/api/v3/requests", auth=auth, required={"input_data"},
            reply={"requests": [], "list_info": {"row_count": 1}, "response_status": [OK]})
    m.route("POST", "/api/v3/requests", auth=auth, form={"input_data": None}, reply=create)
    m.route("PUT", r"/api/v3/requests/(\d+)", auth=auth, form={"input_data": None}, reply=update)
    m.route("GET", r"/api/v3/requests/(\d+)", auth=auth, query=set(), reply=one)
    m.start(monkeypatch)
    yield m, reqs
    m.stop()


def _a(base, key=KEY):
    return ManageEngineSdpAdapter(console_url=base, credentials={"api_key": key},
                                  config={"requester_email": "secops@bank.example", "group": "Security"})


def test_test_connection_ok_and_bad_key(sdp):
    m = sdp[0]
    assert _a(m.base).test_connection().success
    bad = _a(m.base, "WRONG-KEY").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "WRONG-KEY" not in bad.message


def test_push_status_sync_and_close(sdp):
    m, reqs = sdp
    a = _a(m.base)
    rid = a.create_ticket(TicketRequest(kind="vulnerability", summary="CVE-2026-5 on hr01", description="Patch",
                                        severity="medium", external_id="5"))
    r = reqs[rid]
    assert r["priority"] == {"name": "Medium"} and r["group"] == {"name": "Security"}
    assert r["requester"] == {"email_id": "secops@bank.example"}
    assert [s.normalised_status for s in a.fetch_statuses([rid, "99999"])] == ["new"]
    assert a.close_ticket(rid, "patched")
    s = a.fetch_statuses([rid])[0]
    assert s.normalised_status == "resolved" and s.resolution_note == "patched" and s.resolved_at.year == 2025


def test_failed_response_status_is_clean(sdp):
    m = sdp[0]
    with pytest.raises(RuntimeError, match=r"create_ticket failed \(400\)"):
        _a(m.base).create_ticket(TicketRequest(kind="vulnerability", summary="", description="d",
                                               severity="low", external_id="1"))
