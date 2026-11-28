"""Contract: Datadog Security Monitoring signals
(docs.datadoghq.com/api/latest/security-monitoring/#get-a-list-of-security-signals).
`DD-API-KEY` + `DD-APPLICATION-KEY` headers (a bad key answers 403); POST https://api.{site}/api/v2/
security_monitoring/signals/search {filter: {from, to, query}, page: {limit<=1000, cursor}, sort}
-> {"data": [{"id", "type": "signal", "attributes": {timestamp, message, tags, custom}}], "meta": {"page": {"after"}}}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import datadog_siem
from grc.modules.connectors.providers.datadog_siem import DatadogSiemAdapter
from tests.vendor_mock import VendorMock

API_KEY, APP_KEY = "dd-api-SECRET", "dd-app-SECRET"
SIGNALS = [
    {"id": "AAAAA1", "type": "signal", "attributes": {
        "timestamp": "2026-11-27T08:15:00.000Z", "message": "Exploitation of CVE-2024-3400 detected",
        "tags": ["source:paloalto", "host:fw01", "security:attack"],
        "custom": {"status": "critical", "title": "PAN-OS GlobalProtect exploitation",
                   "network": {"client": {"ip": "203.0.113.9"}}, "usr": {"name": "svc-vpn"},
                   "workflow": {"rule": {"id": "r1", "name": "PAN-OS RCE"}, "triage": {"state": "open"}}}}},
    {"id": "AAAAA2", "type": "signal", "attributes": {
        "timestamp": "2026-11-27T08:10:00.000Z", "message": "Brute force attack grouped by user",
        "tags": ["source:okta", "status:high"],
        "custom": {"workflow": {"rule": {"id": "r2", "name": "Brute force attack"}}}}},
    {"id": "AAAAA3", "type": "signal", "attributes": {
        "timestamp": "2026-11-27T08:05:00.000Z", "message": "Unusual API call", "tags": [],
        "custom": {"status": "low", "host": "k8s-node-3"}}},
]


@pytest.fixture()
def dd(monkeypatch):
    monkeypatch.setattr(datadog_siem, "_PAGE", 2)
    state = {"fail": False}
    m = VendorMock("api.datadoghq.eu")
    auth = lambda r: r.headers.get("dd-api-key") == API_KEY and r.headers.get("dd-application-key") == APP_KEY  # noqa: E731

    def search(r):
        page, flt = r.json["page"], r.json["filter"]
        if page.get("limit", 10) > 1000 or not {"from", "to"} <= set(flt) or r.json["sort"] not in ("timestamp", "-timestamp"):
            return 400, {"errors": ["Bad Request"]}
        if state["fail"]:
            return 500, {"errors": ["Internal Server Error"]}
        start = int(page.get("cursor") or 0)
        rows = SIGNALS[start:start + page["limit"]]
        after = str(start + len(rows)) if start + len(rows) < len(SIGNALS) else None
        meta = {"page": {"after": after}} if after else {"page": {}}
        return {"data": rows, "meta": meta, **({"links": {"next": "https://api.datadoghq.eu/..."}} if after else {})}

    m.route("POST", "/api/v2/security_monitoring/signals/search",
            auth=lambda r: True, json={"filter", "page", "sort"},
            reply=lambda r: search(r) if auth(r) else (403, {"errors": ["Forbidden"]}))
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(app_key=APP_KEY, **cfg):
    return DatadogSiemAdapter(console_url=None, credentials={"api_key": API_KEY, "application_key": app_key},
                              config={"site": "datadoghq.eu", **cfg})


def test_test_connection(dd):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (403)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_cursor_and_maps_telemetry(dd):
    m, _ = dd
    events = _a(query="status:(high OR critical)").fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    calls = m.requests_to("/api/v2/security_monitoring/signals/search")
    assert [c.json["page"].get("cursor") for c in calls] == [None, "2"]
    assert calls[0].json["filter"]["from"] == "2026-11-27T00:00:00Z"
    assert calls[0].json["filter"]["query"] == "status:(high OR critical)" and calls[0].json["sort"] == "-timestamp"
    pan, brute, api = events
    assert (pan.source_event_id, pan.severity, pan.rule_name, pan.cve_ids) == (
        "AAAAA1", "critical", "PAN-OS GlobalProtect exploitation", ["CVE-2024-3400"])
    assert (pan.affected_host, pan.affected_ip, pan.user) == ("fw01", "203.0.113.9", "svc-vpn")
    assert pan.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (brute.severity, brute.rule_name, brute.affected_ip) == ("high", "Brute force attack", None)
    assert (api.severity, api.affected_host) == ("low", "k8s-node-3")


def test_server_error_is_clean(dd):
    _, state = dd
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Datadog signals search returned 500"):
        _a().fetch_events()
    assert not _a().run_sync().success
