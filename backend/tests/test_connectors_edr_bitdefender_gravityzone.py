"""Bitdefender GravityZone EDR connector, offline: registration, test_connection success / failure,
an incident page mapped onto SecurityEvent, device state from the details call, and a JSON-RPC
error surfacing cleanly. No network."""
from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.bitdefender_gravityzone import GravityZoneAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.fake_http import FakeHTTP


@pytest.fixture()
def http(monkeypatch):
    return FakeHTTP(monkeypatch)


def _gz():
    return GravityZoneAdapter(console_url="https://cloud.gravityzone.bitdefender.com/api", credentials={"api_key": "K"})


def _ok(result):
    return {"jsonrpc": "2.0", "id": "1", "result": result}


def test_registered_non_beta_edr():
    meta = PROVIDER_REGISTRY["bitdefender_gravityzone"]
    assert meta.category == "edr" and not meta.beta and not meta.internal
    assert [f.key for f in meta.fields if f.kind == "password"] == ["api_key"]


def test_connect_uses_basic_key_and_strips_api_suffix(http):
    http.route("post", "/api/v1.0/jsonrpc/companies", 200, _ok({"id": "co1", "name": "Acme"}))
    assert _gz().test_connection().success
    url, kw = http.calls[0][1], http.calls[0][2]
    assert url == "https://cloud.gravityzone.bitdefender.com/api/v1.0/jsonrpc/companies"
    assert kw["auth"] == ("K", "") and kw["json"]["method"] == "getCompanyDetails"


def test_bad_key(http):
    http.route("post", "/jsonrpc/companies", 401, None, text="")
    res = _gz().test_connection()
    assert not res.success and "rejected" in res.message


def test_incident_and_device_mapping(http):
    http.route("post", "/v1.2/jsonrpc/incidents", 200, _ok({"pagesCount": 1, "items": [{
        "incidentId": "i1", "created": "2026-11-20T12:00:00+02:00", "severityScore": 65, "status": "open",
        "mainAction": "reported", "details": {"detectionName": "RegSecurityDump", "computerName": "dc01",
                                              "computerIp": "10.0.0.5"}}]}))
    [e] = _gz().fetch_events(since=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert (e.source_event_id, e.severity, e.rule_name, e.affected_host, e.affected_ip) == (
        "i1", "high", "RegSecurityDump", "dc01", "10.0.0.5")
    http.route("post", "/v1.0/jsonrpc/companies", 200, _ok({"id": "co1"}))
    http.route("post", "/v1.1/jsonrpc/network", 200, _ok({"pagesCount": 1, "items": [
        {"id": "ep1", "name": "dc01", "details": {"ip": "10.0.0.5", "macs": ["0050"], "operatingSystemVersion": "WS2022"}}]}))
    http.route("post", "/v1.0/jsonrpc/network", 200, _ok({"state": 2, "lastSeen": "2026-11-20T10:00:00"}))
    [d] = _gz().fetch_devices()
    assert (d.device_id, d.host_name, d.mac_address, d.agent_status, d.isolated) == ("ep1", "dc01", "0050", "offline", None)


def test_jsonrpc_error_is_clean(http):
    http.route("post", "/jsonrpc/companies", 200, {"jsonrpc": "2.0", "id": "1",
                                                   "error": {"code": -32001, "message": "API key not valid for this service"}})
    res = _gz().test_connection()
    assert not res.success and "-32001" in res.message
