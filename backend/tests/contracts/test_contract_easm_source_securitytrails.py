"""Contract: SecurityTrails API v1 (docs.securitytrails.com/reference). `APIKEY` header.
GET /v1/ping; GET /v1/domain/{domain}/subdomains?children_only=&include_inactive= ->
{subdomains: [bare labels], subdomain_count} in one unpaged reply."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, header

KEY = "st-key-1"


@pytest.fixture()
def st(monkeypatch):
    state = {"fail": False}
    auth = header("APIKEY", KEY)
    m = VendorMock("api.securitytrails.com")

    def subs(r):
        if state["fail"]:
            return 500, {"message": "internal error"}
        return {"endpoint": "/v1/domain/bank.com/subdomains", "subdomain_count": 3, "meta": {"limit_reached": False},
                "subdomains": ["www", "mail.corp", "vpn"]}

    m.route("GET", "/v1/ping", auth=auth, reply={"success": True})
    m.route("GET", "/v1/domain/bank.com/subdomains", auth=auth, query={"children_only", "include_inactive"},
            reply=subs)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(st):
    assert_test_connection("securitytrails", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_joins_labels_to_the_seed(st, monkeypatch):
    obs = collect(monkeypatch, "securitytrails", {"api_key": KEY})
    assert set(obs) == {"www.bank.com", "mail.corp.bank.com", "vpn.bank.com"}
    assert all(o["raw"]["evidence"] == ["securitytrails"] for o in obs.values())


def test_server_error_is_clean(st):
    _, state = st
    state["fail"] = True
    assert_server_error("securitytrails", {"api_key": KEY}, KEY)
