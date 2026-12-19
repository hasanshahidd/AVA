"""An agent-only asset gets the same columns agentless fills (cpu_cores, memory_gb, storage_gb,
manufacturer/vendor, fqdn, primary_mac, platform_kind, asset_role) from the agent's own report.
Only empty columns are filled (the upsert_reported_asset rule)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-agent-fills-columns")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.routers import agents_router as ar


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


_LINUX_DEEP = (
    "@@SEC:identity@@\nhostname=wsl\nfqdn=wsl.corp.local\nmanufacturer=Microsoft Corporation\nmodel=Virtual Machine\n"
    "@@SEC:storage_disks@@\n"
    'NAME="sda" MODEL="Virtual Disk" SERIAL="" SIZE="1T" ROTA="1" TRAN=""\n'
    'NAME="loop0" MODEL="" SERIAL="" SIZE="50M" ROTA="0" TRAN=""\n'
    "@@SEC:net_link@@\n"
    "1: lo: <LOOPBACK,UP> mtu 65536 state UNKNOWN link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n"
    "2: docker0: <BROADCAST> mtu 1500 state DOWN link/ether 02:42:ac:11:00:01 brd ff:ff:ff:ff:ff:ff\n"
    "3: eth0: <BROADCAST,UP> mtu 1500 state UP link/ether 00:15:5d:aa:bb:cc brd ff:ff:ff:ff:ff:ff\n"
    "@@SEC:net_addr@@\n"
    "2: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\n"
    "3: eth0    inet 172.28.1.5/20 brd 172.28.15.255 scope global eth0\n"
)

_WIN_DEEP = (
    '{"identity":{"data":{"hostname":"PC1","fqdn":"PC1.corp.local","manufacturer":"Dell Inc.","model":"OptiPlex"}},'
    '"storage":{"data":{"physical_disks":[{"size_gb":477},{"size_gb":954}]}}}'
)


def _report(db, **body):
    agent = SimpleNamespace(id=7, tenant_id=1, asset_id=None, hostname=body.get("hostname"))
    return db.get(ITAsset, ar._upsert_asset_from_report(db, agent, ar.ReportIn(**body), datetime.utcnow()))


def test_linux_agent_fills_hardware_identity_and_kind(db):
    a = _report(db, hostname="wsl", os_family="linux", ip_address="172.28.1.5", deep=_LINUX_DEEP,
                inventory={"hardware": {"cpu_count": 8, "memory": "16303152 kB"},
                           "network": {"primary_ip": "172.28.1.5", "macs": ["02:42:ac:11:00:01", "00:15:5d:aa:bb:cc"]}})
    assert (a.cpu_cores, a.memory_gb, a.storage_gb) == (8, 16, 1100)   # 1 TiB in GB, like agentless lsblk -b / 1e9
    assert a.fqdn == "wsl.corp.local"
    assert a.primary_mac == "00:15:5d:aa:bb:cc"
    assert (a.manufacturer, a.vendor) == ("Microsoft Corporation", "Microsoft Corporation")
    assert (a.platform_kind, a.asset_role) == ("server", "host")


def test_windows_agent_fills_hardware_and_fqdn(db):
    a = _report(db, hostname="PC1", os_family="windows", deep=_WIN_DEEP,
                inventory={"hardware": {"cpu_count": 12, "memory": "31.7 GB"}})
    assert (a.cpu_cores, a.memory_gb, a.storage_gb) == (12, 32, 1431)
    assert a.fqdn == "PC1.corp.local" and a.vendor == "Dell Inc."
    assert (a.platform_kind, a.asset_role) == ("server", "host")


def test_curated_values_are_never_overwritten(db):
    db.add(ITAsset(tenant_id=1, name="PC1", host_name="PC1", asset_type="infrastructure", cpu_cores=4,
                   memory_gb=8, fqdn="pc1.keep", vendor="Keep", platform_kind="workstation", asset_role="endpoint"))
    db.commit()
    a = _report(db, hostname="PC1", os_family="windows", deep=_WIN_DEEP,
                inventory={"hardware": {"cpu_count": 12, "memory": "31.7 GB"}})
    assert (a.cpu_cores, a.memory_gb, a.fqdn, a.vendor) == (4, 8, "pc1.keep", "Keep")
    assert (a.platform_kind, a.asset_role, a.storage_gb) == ("workstation", "endpoint", 1431)
