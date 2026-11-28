"""Contract: IBM QRadar REST API (ibm.com/docs/en/qsip/7.5?topic=overview-rest-api).
`SEC: <token>` + `Version` headers; GET /api/system/about; GET /api/siem/offenses?filter=&sort=
paged with the `Range: items=a-b` request header, answered with `Content-Range: items a-b/total`.
offense_source is typed by offense_type (0 Source IP, 3 Username, 7 Hostname)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import qradar
from grc.modules.connectors.providers.qradar import QRadarAdapter
from tests.vendor_mock import VendorMock

TOKEN = "qradar-SECRET-sec"
OFFENSES = [
    {"id": 101, "description": "Exploit of CVE-2023-34362 MOVEit\n", "severity": 9, "offense_type": 0,
     "offense_source": "203.0.113.9", "start_time": 1795767300000, "last_updated_time": 1795768000000,
     "status": "OPEN", "categories": ["Exploit"]},
    {"id": 102, "description": "Excessive firewall denies", "severity": 5, "offense_type": 7,
     "offense_source": "web01.bank.local", "start_time": 1795767000000, "last_updated_time": 1795767900000},
    {"id": 103, "description": "Multiple login failures for the same user", "severity": 7, "offense_type": 3,
     "offense_source": "ana", "start_time": 1795766000000, "last_updated_time": 1795767800000},
]


@pytest.fixture()
def qr(monkeypatch):
    monkeypatch.setattr(qradar, "_PAGE", 2)
    state = {"fail": False}
    m = VendorMock()
    auth = lambda r: r.headers.get("sec") == TOKEN and r.headers.get("version") == "16.0"  # noqa: E731

    def offenses(r):
        if state["fail"]:
            return 500, {"http_response": {"code": 500, "message": "Unexpected internal server error"}}
        rng = r.headers.get("range", "")
        if not rng.startswith("items="):
            return 200, OFFENSES  # no Range: QRadar returns everything (what the old code relied on)
        lo, hi = (int(x) for x in rng[6:].split("-"))
        page = OFFENSES[lo:hi + 1]
        return 200, page, {"Content-Range": f"items {lo}-{lo + len(page) - 1}/{len(OFFENSES)}"}

    m.route("GET", "/api/system/about", auth=auth, reply={"release_name": "7.5.0 UpdatePackage 9"})
    m.route("GET", "/api/siem/offenses", auth=auth, query={"filter", "sort", "fields"}, required={"filter"},
            reply=offenses)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(base, token=TOKEN):
    return QRadarAdapter(console_url=base, credentials={"sec_token": token})


def test_test_connection(qr):
    m, _ = qr
    res = _a(m.base).test_connection()
    assert res.success and res.server_version == "7.5.0 UpdatePackage 9"
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_pages_by_range_header_and_maps_typed_source(qr):
    m, _ = qr
    since = datetime(2026, 11, 27, tzinfo=timezone.utc)
    events = _a(m.base).fetch_events(since=since)
    calls = m.requests_to("/api/siem/offenses")
    assert [c.headers["range"] for c in calls] == ["items=0-1", "items=2-3"]  # stops at Content-Range total
    assert calls[0].query["filter"] == f"status=OPEN AND last_updated_time>={int(since.timestamp() * 1000)}"
    assert calls[0].query["sort"] == "-last_updated_time"
    ip, host, user = events
    assert (ip.source_event_id, ip.severity, ip.cve_ids, ip.affected_ip, ip.affected_host) == (
        "101", "critical", ["CVE-2023-34362"], "203.0.113.9", None)
    assert ip.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)  # offense start_time
    assert ip.message == "Exploit of CVE-2023-34362 MOVEit"
    assert (host.affected_host, host.affected_ip, host.severity) == ("web01.bank.local", None, "medium")
    assert (user.user, user.affected_ip, user.severity) == ("ana", None, "high")


def test_server_error_is_clean(qr):
    m, state = qr
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"QRadar /siem/offenses returned 500"):
        _a(m.base).fetch_events()
