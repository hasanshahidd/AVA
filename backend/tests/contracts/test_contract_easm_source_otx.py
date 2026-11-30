"""Contract: AlienVault OTX DirectConnect API v1 (otx.alienvault.com/api). `X-OTX-API-KEY` header.
GET /api/v1/users/me; GET /api/v1/indicators/domain/{domain}/passive_dns ->
{passive_dns: [{hostname, address, record_type, first, last}], count} in one unpaged reply."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, header

KEY = "otx-key-1"


@pytest.fixture()
def otx(monkeypatch):
    state = {"fail": False}
    auth = header("X-OTX-API-KEY", KEY)
    m = VendorMock("otx.alienvault.com")

    def pdns(r):
        if state["fail"]:
            return 502, {"detail": "bad gateway"}
        return {"count": 3, "passive_dns": [
            {"hostname": "mail.bank.com", "address": "198.51.100.2", "record_type": "A", "first": "2026-01-01T00:00:00"},
            {"hostname": "cdn.bank.com", "address": "cdn.akamai.net", "record_type": "CNAME"},
            {"hostname": "bank.com.evil.net", "address": "192.0.2.66", "record_type": "A"}]}

    m.route("GET", "/api/v1/users/me", auth=auth, reply={"username": "secops", "member_since": "2020-01-01"})
    m.route("GET", "/api/v1/indicators/domain/bank.com/passive_dns", auth=auth, reply=pdns)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(otx):
    assert_test_connection("otx", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_maps_passive_dns(otx, monkeypatch):
    obs = collect(monkeypatch, "otx", {"api_key": KEY})
    assert {k: o["raw"]["ip_addresses"] for k, o in obs.items()} == {"mail.bank.com": ["198.51.100.2"],
                                                                     "cdn.bank.com": []}


def test_server_error_is_clean(otx):
    _, state = otx
    state["fail"] = True
    assert_server_error("otx", {"api_key": KEY}, KEY, status="502")
