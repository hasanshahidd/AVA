"""Contract: Sumo Logic Search Job API (help.sumologic.com/docs/api/search-job/).
HTTP basic accessId:accessKey; POST /api/v1/search/jobs {query, from, to, timeZone} -> 202 {"id"};
GET /api/v1/search/jobs/{id} -> {"state", "messageCount"} (poll until DONE GATHERING RESULTS);
GET /api/v1/search/jobs/{id}/messages?offset=&limit= -> {"messages": [{"map": {...}}]};
DELETE /api/v1/search/jobs/{id}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import sumo_logic
from grc.modules.connectors.providers.sumo_logic import SumoLogicAdapter
from tests.vendor_mock import VendorMock, basic

AID, AKEY = "suABCDEF", "sumo-SECRET-key"
MSGS = [
    {"_messageid": "m1", "_messagetime": "1795767300000", "name": "Exploit attempt CVE-2024-1709",
     "severity": "8", "entity": "srv-ad01", "src_ip": "203.0.113.7", "user": "svc-sc", "_raw": "{...}"},
    {"_messageid": "m2", "_messagetime": "1795767000000", "name": "Impossible travel", "severity": "high",
     "entity": "ana@bank.example", "dest_ip": "10.0.0.4"},
    {"_messageid": "m3", "_messagetime": "1795766000000", "name": "First seen process", "severity": "2"},
]


@pytest.fixture()
def sumo(monkeypatch):
    monkeypatch.setattr(sumo_logic, "_PAGE", 2)
    monkeypatch.setattr(sumo_logic.time, "sleep", lambda *_: None)
    state = {"jobs": {}, "fail": False}
    m = VendorMock("api.us2.sumologic.com")
    auth = basic(AID, AKEY)

    def create(r):
        jid = f"J{len(state['jobs']) + 1}"
        state["jobs"][jid] = {"polls": 0, "query": r.json["query"]}
        return 202, {"id": jid, "link": {"rel": "self", "href": f"https://api.us2.sumologic.com/api/v1/search/jobs/{jid}"}}

    def job(r):
        j = state["jobs"].get(r.match.group(1))
        if j is None:
            return 404, {"status": 404, "code": "searchjob.jobid.invalid"}
        j["polls"] += 1
        if j["polls"] == 1:
            return {"state": "GATHERING RESULTS", "messageCount": 1, "recordCount": 0}
        return {"state": "DONE GATHERING RESULTS", "messageCount": len(MSGS), "recordCount": 0}

    def messages(r):
        if state["fail"]:
            return 500, {"status": 500, "code": "internal.error"}
        if r.match.group(1) not in state["jobs"]:
            return 404, {"status": 404, "code": "searchjob.jobid.invalid"}
        off, lim = int(r.query["offset"]), int(r.query["limit"])
        if lim > 10000:
            return 400, {"status": 400, "code": "searchjob.limit.too.large"}
        return {"fields": [{"name": "_messageid", "fieldType": "long"}],
                "messages": [{"map": x} for x in MSGS[off:off + lim]]}

    def delete(r):
        return (200, {"id": r.match.group(1)}) if state["jobs"].pop(r.match.group(1), None) else (404, {})

    m.route("POST", "/api/v1/search/jobs", auth=auth, json={"query", "from", "to", "timeZone"}, reply=create)
    m.route("GET", r"/api/v1/search/jobs/([^/]+)/messages", auth=auth, required={"offset", "limit"}, reply=messages)
    m.route("GET", r"/api/v1/search/jobs/([^/]+)", auth=auth, reply=job)
    m.route("DELETE", r"/api/v1/search/jobs/([^/]+)", auth=auth, reply=delete)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(key=AKEY):
    return SumoLogicAdapter(console_url="https://api.us2.sumologic.com",
                            credentials={"access_id": AID, "access_key": key})


def test_test_connection_runs_a_job(sumo):
    m, state = sumo
    assert _a().test_connection().success and state["jobs"] == {}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_polls_pages_messages_and_maps(sumo):
    m, state = sumo
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [c.query["offset"] for c in m.requests_to(r"/api/v1/search/jobs/[^/]+/messages")] == ["0", "2"]
    create = m.requests_to("/api/v1/search/jobs", "POST")[0].json
    assert create["query"] == "_index=sec_signal" and create["from"] == "2026-11-27T00:00:00Z"
    assert state["jobs"] == {}  # freed
    exploit, travel, proc = events
    assert (exploit.source_event_id, exploit.severity, exploit.cve_ids, exploit.affected_host,
            exploit.affected_ip, exploit.user) == ("m1", "high", ["CVE-2024-1709"], "srv-ad01", "203.0.113.7", "svc-sc")
    assert exploit.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)  # _messagetime
    assert (travel.severity, travel.affected_ip) == ("high", None)  # dest_ip is not a source
    assert proc.severity == "low"


def test_server_error_is_clean_and_job_freed(sumo):
    m, state = sumo
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Sumo Logic search messages returned 500"):
        _a().fetch_events()
    assert state["jobs"] == {}
