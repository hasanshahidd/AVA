"""Contract: CrowdStrike Falcon OAuth2 APIs (falcon.crowdstrike.com/documentation, Alerts v2 + Hosts).
POST /oauth2/token (form client_id/client_secret) -> 201 {access_token, expires_in};
GET /alerts/queries/alerts/v2 (limit<=10000, offset, sort, filter) -> ids + meta.pagination.total;
POST /alerts/entities/alerts/v2 {"composite_ids"} (<=1000); GET /devices/queries/devices-scroll/v1
(limit<=5000, opaque offset token) + POST /devices/entities/devices/v2 {"ids"} (<=5000)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.crowdstrike import CrowdStrikeAdapter
from tests.vendor_mock import VendorMock

CID, SECRET = "cs-client", "cs-secret-XYZ"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def cs(monkeypatch):
    st = {"n": 0, "valid": set()}
    alerts = [{"composite_id": f"cid:{i}", "severity": 90 if i == 0 else 30, "severity_name": "Critical" if i == 0 else "Low",
               "display_name": "Exploit of CVE-2021-34527" if i == 0 else f"alert {i}",
               "created_timestamp": "2026-11-20T10:00:00Z",
               "device": {"hostname": f"ws{i}", "local_ip": "10.0.0.2"}} for i in range(1500)]
    by_id = {a["composite_id"]: a for a in alerts}
    hosts = {f"dev{i}": {"device_id": f"dev{i}", "hostname": f"h{i}", "local_ip": f"10.1.{i // 250}.{i % 250}",
                         "mac_address": "00-50-56-aa-bb-cc", "serial_number": f"SN{i}", "os_version": "Windows 11",
                         "last_seen": NOW if i else "2026-01-01T00:00:00Z",
                         "status": "contained" if i == 1 else "normal"} for i in range(6000)}
    host_ids = list(hosts)

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, SECRET):
            return 401, {"errors": [{"code": 401, "message": "access denied, invalid client credentials"}]}
        st["n"] += 1
        tok = f"tok{st['n']}"
        st["valid"] = {tok}
        return 201, {"access_token": tok, "token_type": "bearer", "expires_in": 1799}

    def auth(r):
        return r.headers.get("authorization", "").removeprefix("Bearer ") in st["valid"]

    def alert_q(r):
        if st.get("fail"):
            return 503, {"errors": [{"code": 503, "message": "service unavailable"}]}
        lim, off = int(r.query["limit"]), int(r.query.get("offset") or 0)
        if lim > 10000:
            return 400, {"errors": [{"message": "limit must be <= 10000"}]}
        return {"meta": {"pagination": {"offset": off, "limit": lim, "total": len(alerts)}},
                "resources": [a["composite_id"] for a in alerts[off:off + lim]]}

    def alert_e(r):
        ids = r.json["composite_ids"]
        if len(ids) > 1000:
            return 400, {"errors": [{"message": "too many ids"}]}
        return {"resources": [by_id[i] for i in ids if i in by_id]}

    def dev_q(r):
        lim = int(r.query.get("limit") or 100)
        if lim > 5000:
            return 400, {"errors": [{"message": "limit must be <= 5000"}]}
        start = int(r.query["offset"].removeprefix("scroll-")) if r.query.get("offset") else 0
        page = host_ids[start:start + lim]
        nxt = start + len(page)
        return {"meta": {"pagination": {"offset": f"scroll-{nxt}", "expires_at": 0, "total": len(host_ids)}},
                "resources": page}

    def dev_e(r):
        ids = r.json["ids"]
        if len(ids) > 5000:
            return 400, {"errors": [{"message": "too many ids"}]}
        return {"resources": [hosts[i] for i in ids if i in hosts]}

    m = VendorMock("api.crowdstrike.com")
    m.route("POST", "/oauth2/token", form={"client_id": None, "client_secret": None}, reply=token)
    m.route("GET", "/alerts/queries/alerts/v2", auth=auth, query={"offset", "sort", "filter", "after"},
            required={"limit"}, reply=alert_q)
    m.route("POST", "/alerts/entities/alerts/v2", auth=auth, json={"composite_ids"}, reply=alert_e)
    m.route("GET", "/devices/queries/devices-scroll/v1", auth=auth, query={"limit", "offset", "sort", "filter"},
            reply=dev_q)
    m.route("POST", "/devices/entities/devices/v2", auth=auth, json={"ids"}, reply=dev_e)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _adapter(secret=SECRET):
    return CrowdStrikeAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret})


def test_test_connection_and_bad_secret(cs):
    assert _adapter().test_connection().success
    bad = _adapter("wrong-secret").test_connection()
    assert not bad.success and "401" in bad.message and "wrong-secret" not in bad.message


def test_alerts_paginate_batch_and_reauth_on_expired_token(cs):
    m, st = cs
    a = _adapter()
    events = a.fetch_events(since=datetime(2026, 11, 1), limit=1500)  # naive since = UTC
    assert len(events) == 1500 and len(m.requests_to("/alerts/queries/alerts/v2")) == 2
    assert len(m.requests_to("/alerts/entities/alerts/v2")) == 2  # 1000-id batches
    e = events[0]
    assert (e.source_event_id, e.severity, e.affected_host, e.affected_ip, e.cve_ids) == (
        "cid:0", "critical", "ws0", "10.0.0.2", ["CVE-2021-34527"])
    assert e.timestamp == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    assert m.requests_to("/alerts/queries/alerts/v2")[0].query["filter"] == "created_timestamp:>'2026-11-01T00:00:00Z'"
    st["valid"] = set()  # Falcon tokens live ~30 min: the next call is refused once, then re-auths
    assert len(a.fetch_events(limit=10)) == 10 and st["n"] == 2


def test_devices_scroll_two_pages_with_containment(cs):
    m, _ = cs
    devices = _adapter().fetch_devices()
    assert len(devices) == 5000 and len(m.requests_to("/devices/queries/devices-scroll/v1")) == 1
    devices = _adapter().fetch_devices(limit=6000)
    assert len(devices) == 6000
    scroll = m.requests_to("/devices/queries/devices-scroll/v1")[-2:]
    assert "offset" not in scroll[0].query and scroll[1].query["offset"] == "scroll-5000"
    d0, d1 = devices[0], devices[1]
    assert (d0.device_id, d0.host_name, d0.ip_address, d0.mac_address, d0.serial_number) == (
        "dev0", "h0", "10.1.0.0", "00-50-56-aa-bb-cc", "SN0")
    assert (d0.agent_status, d0.isolated) == ("stale", False)
    assert (d1.agent_status, d1.isolated) == ("online", True)


def test_server_error_is_clean(cs):
    _, st = cs
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"alerts query failed \(503\)"):
        _adapter().fetch_events()
