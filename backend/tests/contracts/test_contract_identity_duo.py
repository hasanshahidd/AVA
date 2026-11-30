"""Contract: Duo Admin API v2 authentication logs (duo.com/docs/adminapi#authentication-logs).
Every request is HMAC-SHA1 signed (Date, METHOD, host, path, sorted params) and sent as HTTP basic
ikey:signature. GET /admin/v2/logs/authentication?mintime&maxtime&limit (maxtime >= 2 min ago),
paged by response.metadata.next_offset -> `next_offset` (comma-joined)."""
import base64
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import time
from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.duo import DuoAdapter, duo_signature
from tests.vendor_mock import VendorMock

HOST, IKEY, SKEY = "api-abc123.duosecurity.com", "DIXXXXXXXXXXXXXXXXXX", "duo-SECRET-key"
LOGS = [
    {"txid": "tx1", "timestamp": 1764231300, "isotimestamp": "2026-11-27T08:15:00+00:00", "result": "success",
     "reason": "user_approved", "factor": "duo_push", "event_type": "authentication",
     "user": {"name": "ana", "key": "DU1"}, "access_device": {"hostname": "LT-ANA-042", "ip": "203.0.113.9"}},
    {"txid": "tx2", "timestamp": 1764231600, "isotimestamp": "2026-11-27T08:20:00+00:00", "result": "fraud",
     "reason": "user_marked_fraud", "factor": "duo_push", "event_type": "authentication",
     "user": {"name": "bob"}, "access_device": {"hostname": None, "ip": "198.51.100.4"}},
    {"txid": "tx3", "timestamp": 1764231900, "isotimestamp": "2026-11-27T08:25:00+00:00", "result": "success",
     "reason": "bypass_user", "factor": "bypass_code", "event_type": "authentication",
     "user": {"name": "carl"}, "access_device": {"ip": "192.0.2.7"}},
]


def _signed(r):
    auth = r.headers.get("authorization", "")
    if not auth.startswith("Basic ") or "date" not in r.headers:
        return False
    ikey, _, sig = base64.b64decode(auth[6:]).decode().partition(":")
    return ikey == IKEY and sig == duo_signature(SKEY, r.headers["date"], r.method, r.host, r.path, r.query)


@pytest.fixture()
def duo(monkeypatch):
    st = {"fail": False}
    m = VendorMock(HOST)

    def logs(r):
        if st["fail"]:
            return 500, {"stat": "FAIL", "code": 50000, "message": "Internal error"}
        if int(r.query["maxtime"]) > time.time() * 1000 - 120_000 + 5_000:
            return 400, {"stat": "FAIL", "code": 40002, "message": "Invalid request parameters", "message_detail": "maxtime"}
        if "next_offset" not in r.query:
            page, nxt = LOGS[:2], ["1764231600000", "tx2"]
        elif r.query["next_offset"] == "1764231600000,tx2":
            page, nxt = LOGS[2:], None
        else:
            return 400, {"stat": "FAIL", "code": 40002, "message": "Invalid request parameters"}
        return {"stat": "OK", "response": {"authlogs": page, "metadata": {"next_offset": nxt, "total_objects": 3}}}

    m.route("GET", "/admin/v2/logs/authentication", auth=_signed,
            query={"mintime", "maxtime", "limit", "next_offset", "sort"}, required={"mintime", "maxtime"},
            reply=logs)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(skey=SKEY):
    return DuoAdapter(console_url=None, credentials={"integration_key": IKEY, "secret_key": skey},
                      config={"api_host": HOST})


def test_test_connection(duo):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_next_offset_and_maps(duo):
    m, _ = duo
    events = _a().fetch_events(since=datetime.utcnow() - timedelta(days=1))  # naive, like last_sync_at
    assert [e.source_event_id for e in events] == ["tx1", "tx2", "tx3"]
    assert len(m.requests_to("/admin/v2/logs/authentication")) == 2  # each page re-signed
    ok, fraud, bypass = events
    assert (ok.affected_host, ok.affected_ip, ok.user, ok.mfa, ok.severity) == (
        "LT-ANA-042", "203.0.113.9", "ana", True, "info")
    assert ok.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (fraud.severity, fraud.mfa, fraud.affected_host) == ("high", False, None)
    assert (bypass.mfa, bypass.privileged) == (False, None)  # bypass code: no second factor performed


def test_server_error_is_clean(duo):
    _, st = duo
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"Duo authentication log read failed \(500\)"):
        _a().fetch_events()
