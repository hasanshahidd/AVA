"""The normalised shapes the risk telemetry reader (risk_posture/telemetry.py) consumes from a
stored sync run: SIEM / identity events keep the source IP and the event's own time (plus
user / mfa / privileged when the vendor says), EDR runs carry devices[] with agent_status and
isolated, and a CMDB sync stamps status / owner / criticality / environment on the asset."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-telemetry-shapes")

from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import (ConfigurationItem, EndpointDevice, SecurityEvent, SiemAdapter,
                                         agent_status_from_last_seen)

WHEN = datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)


class _Feed(SiemAdapter):
    provider = "fake"

    def __init__(self, devices=(), boom=False):
        super().__init__(console_url=None, credentials={})
        self._devices, self._boom = list(devices), boom

    def test_connection(self):  # pragma: no cover
        raise AssertionError

    def fetch_events(self, *, since=None, limit=500):
        return [SecurityEvent("e1", WHEN, "high", "Risky sign-in", affected_host="lt-042",
                              affected_ip="203.0.113.9", user="ana@bank.example", mfa=False, privileged=True)]

    def fetch_devices(self, *, limit=5000):
        if self._boom:
            raise RuntimeError("inventory 503")
        return self._devices


def test_events_keep_ip_event_time_and_identity_flags():
    ev = _Feed().run_sync().details["events"][0]
    assert ev == {"id": "e1", "severity": "high", "cves": [], "host": "lt-042", "ip": "203.0.113.9",
                  "timestamp": "2026-11-27T08:15:00+00:00", "rule": "Risky sign-in",
                  "user": "ana@bank.example", "mfa": False, "privileged": True}


def test_edr_devices_ride_beside_detections():
    res = _Feed([EndpointDevice("d1", host_name="lt-042", ip_address="10.1.2.3", agent_status="stale",
                                isolated=True, last_seen=WHEN)]).run_sync()
    assert res.success and res.details["devices"] == [{
        "id": "d1", "host": "lt-042", "ip": "10.1.2.3", "mac": None, "serial": None, "os": None,
        "agent_status": "stale", "isolated": True, "last_seen": "2026-11-27T08:15:00+00:00"}]
    assert "devices" not in _Feed().run_sync().details  # event-only feeds add nothing


def test_device_inventory_failure_keeps_the_events():
    res = _Feed(boom=True).run_sync()
    assert not res.success and res.details["events"] and "devices: inventory 503" in res.errors


def test_agent_status_from_last_seen():
    now = datetime.now(timezone.utc)
    assert agent_status_from_last_seen(now - timedelta(hours=2)) == "online"
    assert agent_status_from_last_seen(now - timedelta(days=3)) == "offline"
    assert agent_status_from_last_seen(now - timedelta(days=30)) == "stale"
    assert agent_status_from_last_seen(None) is None


def test_cmdb_marker_carries_status_owner_criticality_environment():
    asset = SimpleNamespace(platform_properties={"cmdb": {"other": {"ci_id": "x"}}}, asset_type="server")
    ci = ConfigurationItem("ci-9", "web01", ci_type="server", status="Retired", owner="ops@bank.example",
                           criticality="High", environment="Production")
    sync_runner._apply_ci(asset, ci, "servicenow_cmdb", "cmdb:servicenow_cmdb")
    assert asset.platform_properties["cmdb"]["servicenow_cmdb"] == {
        "ci_id": "ci-9", "ci_type": "server", "status": "Retired", "owner": "ops@bank.example",
        "criticality": "High", "environment": "Production"}
    assert asset.platform_properties["cmdb"]["other"] == {"ci_id": "x"}  # other providers' markers kept
