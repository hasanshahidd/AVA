"""Offline unit tests for the iTop adapter (FakeHTTP, no network). Wire contract:
tests/contracts/test_contract_cmdb_itop.py."""
import pytest

from grc.modules.connectors.providers import itop
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "s3cr3t-value"


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def test_registered_real_not_beta(key="itop", cat="cmdb"):
    meta = PROVIDER_REGISTRY[key]
    assert meta.category == cat and meta.beta is False and not meta.internal and meta.docs_url
    for f in meta.fields:
        assert f.is_credential == (f.kind == "password" or f.key == "username")


def test_itop_unauthorized_code_and_bad_url(fake):
    fake.add("POST", "/webservices/rest.php", FakeResp(json={"code": 1, "message": "Error: Invalid login"}))
    a = itop.ItopAdapter(console_url="https://itop.bank.example", credentials={"username": "u", "password": SECRET},
                         config={})
    r = a.test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message
    bad = itop.ItopAdapter(console_url="ftp://itop", credentials={"username": "u", "password": SECRET}, config={})
    assert "http(s)" in bad.test_connection().message


def test_itop_maps_other_classes_with_star_fields(fake):
    fake.add("POST", "/webservices/rest.php", FakeResp(json={"code": 0, "objects": {
        "PC::7": {"class": "PC", "key": "7", "fields": {"name": "lt7", "status": "stock", "org_name": "HR"}}}}))
    a = itop.ItopAdapter(console_url="https://itop.bank.example", credentials={"username": "u", "password": SECRET},
                         config={"ci_class": "PC"})
    (ci,) = a.fetch_cis()
    assert (ci.source_id, ci.status, ci.owner, ci.ci_type) == ("PC::7", "stock", "HR", "PC")
    import json
    assert json.loads(fake.calls[-1][2]["data"]["json_data"])["output_fields"] == "*+"
