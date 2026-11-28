"""Contract: Splunk REST API (docs.splunk.com/Documentation/Splunk/latest/RESTREF/RESTsearch).
`Authorization: Bearer <token>` (or basic); GET /services/server/info?output_mode=json;
POST /services/search/jobs (form: search, exec_mode=blocking, earliest_time, latest_time, output_mode)
-> {"sid"}; GET /services/search/jobs/{sid}/results?output_mode=json&offset=&count= -> {"results": [...]};
DELETE /services/search/jobs/{sid}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import splunk
from grc.modules.connectors.providers.splunk import SplunkAdapter
from tests.vendor_mock import VendorMock, basic, bearer

TOKEN = "splunk-SECRET-token"
ROWS = [
    {"_time": "2026-11-27T08:15:00.000+00:00", "event_id": "N1", "rule_name": "Exploit of CVE-2024-3400 on fw01",
     "severity": "critical", "dest": "fw01", "src": "203.0.113.9", "user": "svc-vpn", "_raw": "pan-os rce"},
    {"_time": "2026-11-27T08:10:00.000+00:00", "_cd": "12:345", "search_name": "Brute force", "urgency": "high",
     "host": "web01", "src_ip": ["198.51.100.4", "198.51.100.5"]},
    {"_time": "2026-11-27T08:05:00.000+00:00", "_cd": "12:346", "source": "notable", "severity": "low"},
]


@pytest.fixture()
def spl(monkeypatch):
    monkeypatch.setattr(splunk, "_PAGE", 2)
    state = {"jobs": {}, "fail": False}
    auth = lambda r: bearer(TOKEN)(r) or basic("admin", "pw-SECRET")(r)  # noqa: E731
    m = VendorMock()

    def create(r):
        if not r.form["search"].startswith(("search ", "|")):
            return 400, {"messages": [{"type": "FATAL", "text": "Unknown search command"}]}
        sid = f"1700.{len(state['jobs']) + 1}"
        state["jobs"][sid] = r.form
        return 201, {"sid": sid}

    def results(r):
        if state["fail"]:
            return 500, {"messages": [{"type": "ERROR", "text": "search process died"}]}
        if r.match.group(1) not in state["jobs"]:
            return 404, {"messages": [{"type": "ERROR", "text": "Unknown sid."}]}
        off, cnt = int(r.query["offset"]), int(r.query["count"])
        return {"init_offset": off, "results": ROWS[off:off + cnt]}

    def delete(r):
        return (200, {}) if state["jobs"].pop(r.match.group(1), None) is not None else (404, {})

    m.route("GET", "/services/server/info", auth=auth, required={"output_mode"},
            reply={"entry": [{"content": {"version": "9.2.1", "build": "78803f08aabb"}}]})
    m.route("POST", "/services/search/jobs", auth=auth, reply=create,
            form={"search": None, "exec_mode": "blocking", "output_mode": "json", "earliest_time": None,
                  "latest_time": "now"})
    m.route("GET", r"/services/search/jobs/([^/]+)/results", auth=auth,
            required={"output_mode", "offset", "count"}, reply=results)
    m.route("DELETE", r"/services/search/jobs/([^/]+)", auth=auth, reply=delete)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(base, **creds):
    return SplunkAdapter(console_url=base, credentials=creds or {"api_token": TOKEN})


def test_test_connection_token_basic_and_bad(spl):
    m, _ = spl
    res = _a(m.base).test_connection()
    assert res.success and res.server_version == "9.2.1"
    assert _a(m.base, username="admin", password="pw-SECRET").test_connection().success
    bad = _a(m.base, api_token="wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_pages_results_and_maps_telemetry(spl):
    m, state = spl
    since = datetime(2026, 11, 27, tzinfo=timezone.utc)
    events = _a(m.base).fetch_events(since=since)
    assert [e.source_event_id for e in events] == ["N1", "12:345", "12:346"]
    assert len(m.requests_to(r"/services/search/jobs/[^/]+/results")) == 2  # offset 0, then offset 2
    job = m.requests_to("/services/search/jobs", "POST")[0].form
    assert job["earliest_time"] == str(int(since.timestamp())) and job["search"].endswith("| head 500")
    assert job["search"].startswith("search `notable`")
    assert state["jobs"] == {}  # the job is freed
    n1, bf, low = events
    assert (n1.severity, n1.cve_ids, n1.affected_host, n1.affected_ip, n1.user) == (
        "critical", ["CVE-2024-3400"], "fw01", "203.0.113.9", "svc-vpn")
    assert n1.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)  # the event's own _time
    assert (bf.severity, bf.rule_name, bf.affected_host, bf.affected_ip) == ("high", "Brute force", "web01", "198.51.100.4")
    assert (low.severity, low.affected_ip) == ("low", None)


def test_custom_spl_gets_a_search_command(spl):
    m, _ = spl
    SplunkAdapter(console_url=m.base, credentials={"api_token": TOKEN},
                  config={"spl_query": 'index=fw "CVE-*"'}).fetch_events(limit=10)
    assert m.requests_to("/services/search/jobs", "POST")[0].form["search"] == 'search index=fw "CVE-*" | head 10'


def test_server_error_is_clean_and_job_still_freed(spl):
    m, state = spl
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Splunk search results returned 500"):
        _a(m.base).fetch_events()
    assert state["jobs"] == {}
    assert not _a(m.base).run_sync().success
