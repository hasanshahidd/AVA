"""Contract: Freshservice API v2 assets (api.freshservice.com/#view_all_assets). Basic `<api key>:X`;
GET /api/v2/assets?include=type_fields&page=&per_page= (per_page <= 100) -> {"assets": [...]}, a page past
the end is empty; type_fields keys carry the asset-type id as a suffix; top-level `impact` is low|medium|high."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.freshservice_assets import FreshserviceAssetsAdapter
from tests.vendor_mock import VendorMock, basic

KEY = "fs-assets-key"


def _asset(i):
    return {"id": 9000 + i, "display_id": i, "name": f"srv{i:03d}", "impact": "high" if i % 2 else "low",
            "asset_type_id": 21000123, "usage_type": "permanent",
            "type_fields": {"hostname_21000123": f"srv{i:03d}", "domain_21000123": "corp.local",
                            "serial_number_21000123": f"FS-{i}", "computer_ip_address_21000123": f"10.6.0.{i}",
                            "mac_address_21000123": "3c:52:82:00:00:01", "os_21000123": "Ubuntu",
                            "os_version_21000123": "24.04", "asset_state_21000123": "In Use"}}


@pytest.fixture()
def fs(monkeypatch):
    assets = [_asset(i) for i in range(1, 231)]
    m = VendorMock()

    def page(r):
        per = int(r.query.get("per_page", 30))
        if per > 100:
            return 400, {"description": "Validation failed", "errors": [{"field": "per_page", "code": "invalid_value"}]}
        p = int(r.query.get("page", 1))
        rows = assets[(p - 1) * per:p * per]
        if r.query.get("include") != "type_fields":
            rows = [{k: v for k, v in a.items() if k != "type_fields"} for a in rows]
        return {"assets": rows}

    m.route("GET", "/api/v2/assets", auth=basic(KEY, "X"), query={"include", "page", "per_page"}, reply=page)
    m.start(monkeypatch)
    yield m
    m.stop()


def _a(base, key=KEY):
    return FreshserviceAssetsAdapter(console_url=base, credentials={"api_key": key}, config={})


def test_test_connection_ok_and_bad_key(fs):
    assert _a(fs.base).test_connection().success
    bad = _a(fs.base, "bad-key").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-key" not in bad.message


def test_page_paged_import_with_telemetry(fs):
    cis = _a(fs.base).fetch_cis()
    assert len(cis) == 230 and len(fs.requests_to("/api/v2/assets")) == 4  # 100 + 100 + 30 + empty
    c = cis[0]
    assert (c.source_id, c.host_name, c.fqdn, c.ip_address, c.mac_address, c.serial_number, c.os_name) == \
        ("1", "srv001", "srv001.corp.local", "10.6.0.1", "3c:52:82:00:00:01", "FS-1", "Ubuntu 24.04")
    assert (c.status, c.criticality, c.owner, c.environment) == ("In Use", "high", None, None)
    assert cis[1].criticality == "low"


def test_server_error_is_clean(fs):
    fs.route("GET", "/api/v2/assets", reply=(500, {"description": "internal"}))
    fs.routes.insert(0, fs.routes.pop())
    with pytest.raises(RuntimeError, match=r"asset read failed \(500\)"):
        _a(fs.base).fetch_cis()
