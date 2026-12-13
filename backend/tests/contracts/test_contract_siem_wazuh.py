"""Contract: Wazuh 4.x. Manager API (documentation.wazuh.com/current/user-manual/api/reference.html):
POST /security/user/authenticate (basic) -> {"data": {"token"}}; GET / with `Authorization: Bearer <jwt>`.
Alerts live in the Wazuh indexer (OpenSearch): POST /wazuh-alerts-*/_search (basic auth) with
query DSL, paged with search_after (from + size may not pass 10,000); hits.hits[]._source carries rule, agent, data.srcip, timestamp."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import wazuh
from grc.modules.connectors.providers.wazuh import WazuhAdapter
from tests.vendor_mock import VendorMock, basic, bearer

MGR_PW, IDX_PW = "mgr-SECRET", "idx-SECRET"
ALERTS = [
    {"id": "1764231300.1", "timestamp": "2026-11-27T08:15:00.000+0000",
     "rule": {"level": 10, "description": "sshd: brute force trying to get access to the system"},
     "agent": {"id": "003", "name": "web01", "ip": "10.0.0.8"},
     "data": {"srcip": "203.0.113.9", "srcuser": "root"}, "full_log": "Failed password for root"},
    {"id": "1764231200.2", "timestamp": "2026-11-27T08:13:20.000+0000",
     "rule": {"level": 13, "description": "CVE-2024-6387 affects openssh"},
     "agent": {"id": "004", "name": "db01", "ip": "10.0.0.9"},
     "data": {"vulnerability": {"cve": "CVE-2024-6387", "severity": "High"}}},
    {"id": "1764231100.3", "timestamp": "2026-11-27T08:11:40.000+0000",
     "rule": {"level": 7, "description": "Integrity checksum changed"}, "agent": {"name": "web01"}},
    {"id": "1764231000.4", "timestamp": "2026-11-27T08:10:00.000+0000",
     "rule": {"level": 3, "description": "noise"}, "agent": {"name": "web01"}},
]


@pytest.fixture()
def wz(monkeypatch):
    monkeypatch.setattr(wazuh, "_PAGE", 2)
    state = {"fail": False}
    mgr, idx = VendorMock(), VendorMock()
    mgr.route("POST", "/security/user/authenticate", auth=basic("wazuh-api", MGR_PW),
              reply={"data": {"token": "jwt-1"}, "error": 0})
    mgr.route("GET", "/", auth=bearer("jwt-1"), reply={"data": {"api_version": "4.9.2", "title": "Wazuh API REST"}})

    def search(r):
        if state["fail"]:
            return 503, {"error": {"type": "cluster_block_exception"}, "status": 503}
        body = r.json
        if body["size"] > 10000 or body["from"] + body["size"] > 10000:
            return 400, {"error": {"type": "illegal_argument_exception"}}
        flt = body["query"]["bool"]["filter"]
        min_level = flt[0]["range"]["rule.level"]["gte"]
        gt = next((f["range"]["timestamp"]["gt"] for f in flt[1:] if "timestamp" in f.get("range", {})), None)
        rows = [a for a in ALERTS if a["rule"]["level"] >= min_level
                and (gt is None or datetime.fromisoformat(a["timestamp"]) > datetime.fromisoformat(gt.replace("Z", "+00:00")))]
        key = lambda a: (a["timestamp"], a["id"])  # noqa: E731 - sort: timestamp desc, id (tie-break)
        rows.sort(key=lambda a: a["timestamp"], reverse=True)
        after = body.get("search_after")
        if after:
            rows = [a for a in rows if key(a) < tuple(after)]
        page = rows[body["from"]:body["from"] + body["size"]]
        return {"hits": {"total": {"value": len(rows)},
                         "hits": [{"_id": f"x{a['id']}", "_source": a, "sort": list(key(a))} for a in page]}}

    idx.route("GET", "/", auth=basic("admin", IDX_PW), reply={"version": {"number": "2.13.0"}})
    idx.route("POST", r"/wazuh-alerts-\*/_search", auth=basic("admin", IDX_PW),
              json={"from", "size", "sort", "query"}, reply=search)
    mgr.start(monkeypatch)
    idx.start(monkeypatch)
    yield mgr, idx, state
    mgr.stop()
    idx.stop()


def _a(mgr, idx, mgr_pw=MGR_PW, idx_pw=IDX_PW):
    return WazuhAdapter(console_url=mgr.base, credentials={"username": "wazuh-api", "password": mgr_pw,
                                                          "indexer_password": idx_pw},
                        config={"indexer_url": idx.base})


def test_test_connection_proves_manager_and_indexer(wz):
    mgr, idx, _ = wz
    res = _a(mgr, idx).test_connection()
    assert res.success and res.server_version == "4.9.2"
    bad = _a(mgr, idx, mgr_pw="nope-SECRET").test_connection()
    assert not bad.success and "401" in bad.message and "SECRET" not in bad.message
    bad_idx = _a(mgr, idx, idx_pw="nope-SECRET").test_connection()
    assert not bad_idx.success and "indexer returned 401" in bad_idx.message


def test_fetch_pages_from_size_and_maps_telemetry(wz):
    mgr, idx, _ = wz
    events = _a(mgr, idx).fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["1764231300.1", "1764231200.2", "1764231100.3"]
    sent = [c.json.get("search_after") for c in idx.requests_to(r"/wazuh-alerts-\*/_search")]
    assert sent == [None, ["2026-11-27T08:13:20.000+0000", "1764231200.2"]]  # second page after the last hit
    brute, cve, fim = events
    assert (brute.severity, brute.affected_host, brute.affected_ip, brute.user) == ("high", "web01", "203.0.113.9", "root")
    assert brute.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (cve.severity, cve.cve_ids, cve.affected_ip) == ("critical", ["CVE-2024-6387"], None)  # agent.ip is not a source
    assert fim.severity == "medium"


def test_indexer_error_is_clean(wz):
    mgr, idx, state = wz
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Wazuh indexer search returned 503"):
        _a(mgr, idx).fetch_events()
    with pytest.raises(RuntimeError, match=r"rejected the credentials \(401\)"):
        _a(mgr, idx, idx_pw="nope-SECRET").fetch_events()
