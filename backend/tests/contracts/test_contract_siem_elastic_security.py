"""Contract: Kibana Detection Engine (elastic.co/guide/en/security/current/signals-api-overview.html).
`Authorization: ApiKey <encoded>` + `kbn-xsrf` header; GET /api/status; POST /s/{space}/api/detection_engine/
signals/search with a query-DSL body (query, size, sort, aggs, _source, track_total_hits, runtime_mappings;
anything else is a 400). The body has no from/search_after, so pages walk back on @timestamp."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import elastic_security
from grc.modules.connectors.providers.elastic_security import ElasticSecurityAdapter
from tests.vendor_mock import VendorMock, header

KEY = "ZWxhc3RpYy1TRUNSRVQ="
ALLOWED = {"query", "size", "sort", "aggs", "_source", "track_total_hits", "runtime_mappings", "fields"}
ALERTS = [  # newest first
    {"_id": "a3", "_source": {"@timestamp": "2026-11-27T08:15:00.000Z", "kibana.alert.workflow_status": "open",
                              "kibana.alert.rule.name": "Log4Shell exploitation", "kibana.alert.severity": "critical",
                              "kibana.alert.reason": "jndi lookup", "vulnerability": {"id": "CVE-2021-44228"},
                              "host": {"name": "app01", "ip": ["10.0.0.5"]}, "source": {"ip": "203.0.113.9"},
                              "user": {"name": "tomcat"}}},
    {"_id": "a2", "_source": {"@timestamp": "2026-11-27T08:10:00.000Z", "kibana.alert.workflow_status": "open",
                              "kibana": {"alert": {"rule": {"name": "Malware prevented"}, "severity": "high"}},
                              "host": {"hostname": "lt-042"}}},
    {"_id": "a1", "_source": {"@timestamp": "2026-11-27T08:05:00.000Z", "kibana.alert.workflow_status": "open",
                              "kibana.alert.rule.name": "Port scan", "kibana.alert.severity": "low"}},
    {"_id": "a0", "_source": {"@timestamp": "2026-11-27T08:00:00.000Z", "kibana.alert.workflow_status": "closed",
                              "kibana.alert.rule.name": "Closed one", "kibana.alert.severity": "low"}},
]


def _ts(v):
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


@pytest.fixture()
def es(monkeypatch):
    monkeypatch.setattr(elastic_security, "_PAGE", 2)
    state = {"fail": False}
    m = VendorMock()
    auth = header("Authorization", f"ApiKey {KEY}")

    def search(r):
        if r.headers.get("kbn-xsrf") is None:
            return 400, {"statusCode": 400, "message": "Request must contain a kbn-xsrf header."}
        if set(r.json) - ALLOWED:
            return 400, {"statusCode": 400, "message": f"invalid keys {sorted(set(r.json) - ALLOWED)}"}
        if state["fail"]:
            return 500, {"statusCode": 500, "message": "An internal server error occurred."}
        rows = ALERTS
        for f in r.json["query"]["bool"]["filter"]:
            if "term" in f:
                rows = [a for a in rows if a["_source"]["kibana.alert.workflow_status"] == f["term"]["kibana.alert.workflow_status"]]
            rng = f.get("range", {}).get("@timestamp", {})
            if "gt" in rng:
                rows = [a for a in rows if _ts(a["_source"]["@timestamp"]) > _ts(rng["gt"])]
            if "lte" in rng:
                rows = [a for a in rows if _ts(a["_source"]["@timestamp"]) <= _ts(rng["lte"])]
        return {"hits": {"total": {"value": len(rows)}, "hits": rows[:r.json["size"]]}}

    m.route("GET", "/api/status", auth=auth, reply={"version": {"number": "8.15.0"}, "status": {"overall": {"level": "available"}}})
    m.route("POST", "/s/soc/api/detection_engine/signals/search", auth=auth, json={"query", "size"}, reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(base, key=KEY):
    return ElasticSecurityAdapter(console_url=base, credentials={"api_key": key}, config={"space_id": "soc"})


def test_test_connection(es):
    m, _ = es
    res = _a(m.base).test_connection()
    assert res.success and res.server_version == "8.15.0"
    bad = _a(m.base, "d3Jvbmc-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_walks_back_in_time_and_maps_telemetry(es):
    m, _ = es
    events = _a(m.base).fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["a3", "a2", "a1"]  # closed alert filtered, no duplicates
    assert len(m.requests_to("/s/soc/api/detection_engine/signals/search")) == 3
    log4j, malware, scan = events
    assert (log4j.severity, log4j.cve_ids, log4j.affected_host, log4j.affected_ip, log4j.user) == (
        "critical", ["CVE-2021-44228"], "app01", "203.0.113.9", "tomcat")
    assert log4j.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (malware.rule_name, malware.severity, malware.affected_host, malware.affected_ip) == (
        "Malware prevented", "high", "lt-042", None)  # host.ip is never reported as the source
    assert scan.severity == "low"


def test_server_error_is_clean(es):
    m, state = es
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Elastic detection alerts search returned 500"):
        _a(m.base).fetch_events()
