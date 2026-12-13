"""Contract: Device42 REST API v1.0 (api.device42.com, Devices -> getDevicesAll).
Basic auth; GET /api/1.0/devices/all/?offset=&limit= -> {"Devices": [...], "total_count", "offset", "limit"};
each device carries ip_addresses / mac_addresses lists, service_level (environment), in_service, customer."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.connectors.providers.device42 import Device42Adapter
from grc.modules.connectors.asset_fields import ASSET_FIELDS
from grc.services.connector_asset import flatten_record, pick_fields
from tests.vendor_mock import VendorMock, basic

USER, PASSWORD = "api_ro", "d42-pass-1"
SERVER_CAP = 400  # server answers at most this many per call, below the adapter's 500


def _dev(i):
    return {"device_id": i, "name": f"esx{i:03d}.corp.local", "serial_no": f"D42-{i}", "hw_model": "UCS B200",
            "manufacturer": "Cisco", "os": "VMware ESXi", "osver": "8.0", "type": "physical",
            "service_level": "Production" if i % 2 else "QA", "in_service": i != 3, "customer": "Treasury",
            "building": "DC North", "ip_addresses": [{"ip": f"10.4.{i // 250}.{i % 250}", "label": "mgmt"}],
            "mac_addresses": [{"mac": "aa:bb:cc:dd:ee:01", "port_name": "vmnic0"}],
            # rest of the documented devicesAll row (api.device42.com openapi.yaml)
            "cpucore": 16, "cpuspeed": 2400, "hddcount": 2, "uuid": f"4c4c-{i}", "room": "R1", "rack": "A07",
            "is_it_virtual_host": "yes", "is_it_switch": "no", "agent_version": "18.00.00",
            "custom_fields": [{"key": "Patch window", "value": "Sun 02:00"}], "notes": ""}


@pytest.fixture()
def d42(monkeypatch):
    devices = [_dev(i) for i in range(1, 901)]
    m = VendorMock()

    def page(r):
        off, lim = int(r.query.get("offset", 0)), min(int(r.query.get("limit", 100)), SERVER_CAP)
        return {"Devices": devices[off:off + lim], "total_count": len(devices), "offset": off, "limit": lim}

    m.route("GET", "/api/1.0/devices/all/", auth=basic(USER, PASSWORD), query={"offset", "limit"}, reply=page)
    m.start(monkeypatch)
    yield m
    m.stop()


def _a(base, password=PASSWORD):
    return Device42Adapter(console_url=base, credentials={"username": USER, "password": password}, config={})


def test_test_connection_ok_and_bad_credentials(d42):
    ok = _a(d42.base).test_connection()
    assert ok.success and ok.details["total_records"] == 900
    bad = _a(d42.base, "bad-pass").test_connection()
    assert not bad.success and "authentication rejected" in bad.message and "bad-pass" not in bad.message


def test_offset_paged_import_with_telemetry(d42):
    cis = _a(d42.base).fetch_cis()
    assert len(cis) == 900 and len(d42.requests_to("/api/1.0/devices/all/")) == 3  # 400 + 400 + 100
    c = cis[2]  # device 3: out of service, odd -> Production
    assert (c.source_id, c.fqdn, c.ip_address, c.mac_address, c.serial_number, c.os_name) == \
        ("3", "esx003.corp.local", "10.4.0.3", "aa:bb:cc:dd:ee:01", "D42-3", "VMware ESXi 8.0")
    assert (c.status, c.owner, c.environment, c.criticality) == ("out of service", "Treasury", "Production", None)
    assert (cis[1].status, cis[1].environment) == ("in service", "QA")
    data = pick_fields(ASSET_FIELDS["device42"], c.raw)
    assert (data["cpu_cores"], data["rack"], data["virtual_host_flag"], data["agent_version"]) == (16, "A07", "yes", "18.00.00")
    assert flatten_record(c.raw)["custom_fields.0.value"] == "Sun 02:00"


def test_server_error_is_clean(d42):
    d42.route("GET", "/api/1.0/devices/all/", reply=(500, {"msg": "db error"}))
    d42.routes.insert(0, d42.routes.pop())
    with pytest.raises(RuntimeError, match=r"device read failed \(500\)"):
        _a(d42.base).fetch_cis()
