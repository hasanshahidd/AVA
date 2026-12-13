"""Contract: Snipe-IT REST API (snipe-it.readme.io/reference/hardware-list). Bearer personal access token;
GET /api/v1/hardware?offset=&limit= -> {"total", "rows"} (limit capped by the server's max_results);
model / manufacturer / category / status_label / location / assigned_to are {"id", "name"} objects;
some failures come back as HTTP 200 + {"status": "error"}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.snipeit import SnipeItAdapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock, bearer

TOKEN = "snipe-pat-1"
MAX_RESULTS = 200


def _hw(i):
    return {"id": i, "name": f"lt{i:04d}", "asset_tag": f"AT{i}", "serial": f"SNP-{i}",
            "model": {"id": 2, "name": "MacBook Pro 14"}, "manufacturer": {"id": 1, "name": "Apple"},
            "category": {"id": 3, "name": "Laptops"}, "status_label": {"id": 1, "name": "Deployed", "status_meta": "deployed"},
            "location": {"id": 4, "name": "AT&amp;T Tower"}, "assigned_to": {"id": 9, "name": "Jane Doe", "type": "user"},
            "custom_fields": {"MAC Address": {"field": "_snipeit_mac_address_1", "value": "a4:83:e7:00:00:01"}},
            # rest of an AssetsTransformer row
            "model_number": "A2442", "byod": False, "requestable": True, "order_number": "PO-77",
            "rtd_location": {"id": 4, "name": "HQ Store"}, "depreciation": {"id": 1, "name": "Laptops 3y", "months": 36},
            "last_audit_date": {"datetime": "2026-01-05 10:00:00", "formatted": "05/01/2026 10:00AM"},
            "created_by": {"id": 1, "name": "Admin User"}, "book_value": "1,200.00"}


@pytest.fixture()
def snipe(monkeypatch):
    rows = [_hw(i) for i in range(1, 451)]
    m = VendorMock()

    def page(r):
        off, lim = int(r.query.get("offset", 0)), min(int(r.query.get("limit", 50)), MAX_RESULTS)
        return {"total": len(rows), "rows": rows[off:off + lim]}

    m.route("GET", "/api/v1/hardware", auth=bearer(TOKEN), query={"offset", "limit", "sort", "order"}, reply=page)
    m.start(monkeypatch)
    yield m
    m.stop()


def _a(base, token=TOKEN):
    return SnipeItAdapter(console_url=base, credentials={"api_token": token}, config={})


def test_test_connection_ok_and_bad_token(snipe):
    ok = _a(snipe.base).test_connection()
    assert ok.success and ok.details["total_records"] == 450
    bad = _a(snipe.base, "bad-pat").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-pat" not in bad.message


def test_offset_paged_import_with_telemetry(snipe):
    cis = _a(snipe.base).fetch_cis()
    assert len(cis) == 450 and len(snipe.requests_to("/api/v1/hardware")) == 3  # server caps at 200/call
    c = cis[0]
    assert (c.source_id, c.name, c.serial_number, c.model, c.manufacturer, c.ci_type, c.mac_address, c.location) == \
        ("1", "lt0001", "SNP-1", "MacBook Pro 14", "Apple", "Laptops", "a4:83:e7:00:00:01", "AT&T Tower")
    # checked out to a user = a person: never put on the asset (owner rule)
    assert (c.status, c.owner, c.criticality, c.environment) == ("Deployed", None, None, None)
    data = pick_fields(ASSET_FIELDS["snipeit"], c.raw)
    assert (data["model_number"], data["default_location"], data["depreciation"], data["last_audit"], data["requestable"]) == \
        ("A2442", "HQ Store", "Laptops 3y", "2026-01-05 10:00:00", True)
    allf = flatten_record(c.raw)
    assert allf["book_value"] == "1,200.00" and "Jane" not in str(allf) and "Admin User" not in str(allf)


def test_error_payload_is_clean(snipe):
    snipe.route("GET", "/api/v1/hardware", reply={"status": "error", "messages": "Server Error", "payload": None})
    snipe.routes.insert(0, snipe.routes.pop())
    with pytest.raises(RuntimeError, match="Snipe-IT: Server Error"):
        _a(snipe.base).fetch_cis()
