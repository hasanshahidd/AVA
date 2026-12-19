"""Agent and agentless on one machine store the same software rows and the same name/maker
(GRC re-test 2026-12-19): row shape, listening processes, the IP placeholder name, the MAC vendor."""
import os

os.environ.setdefault("SESSION_SECRET", "test-agent-agentless-rows")

from grc.models import ITAsset
from grc.modules.compliance_plugins.services import software_normaliser as sn
from grc.modules.compliance_plugins.services.agentless_inventory import name_from_hostname
from grc.routers import agents_router as ar

DPKG = [{"name": n, "version": "1", "source": "dpkg"} for n in ("openssh-server", "curl", "vim-runtime", "bash")]
PORTS = [{"port": 22, "proto": "tcp", "service": "sshd"}, {"port": 11434, "proto": "tcp", "service": "ollama"},
         {"port": 5353, "proto": "udp", "service": "avahi-daemon"}, {"port": 9000, "proto": "tcp", "service": "weird-proc"}]


def _no_db(monkeypatch):
    monkeypatch.setattr(sn, "benchmark_for_software_key", lambda db, key: "CIS " + key if key == "openssh" else None)


def test_agent_rows_match_agentless_rows_for_the_same_machine(monkeypatch):
    _no_db(monkeypatch)
    agentless = sn.enrich_inventory(None, DPKG + [{"name": p["service"], "version": None, "source": "listening_process"}
                                                  for p in PORTS if p["proto"] == "tcp"])
    agent = sn.annotate_agent_inventory(None, [dict(r, scope="machine") for r in DPKG], PORTS)
    key = lambda rows: sorted((r["name"], r["source"], r["software_key"], r["benchmark_name"]) for r in rows)
    assert key(agent) == key(agentless)
    assert [r["name"] for r in agent if r["source"] == "listening_process"] == ["ollama"]
    for r in agent:   # the agentless keys, plus the agent's own scope
        assert set(agentless[0]) <= set(r)
    assert next(r for r in agent if r["name"] == "openssh-server")["benchmark_available"] is True


def test_agent_keeps_every_row_it_reported(monkeypatch):
    # advisory/license matching read these; the agentless Windows noise filter must not drop them here
    _no_db(monkeypatch)
    rows = [{"name": "Microsoft Visual C++ 2015 Redistributable (x64)", "version": "14.0", "source": "registry"},
            {"name": "Microsoft Visual C++ 2015 Redistributable (x64)", "version": "14.1", "source": "registry"}]
    out = sn.annotate_agent_inventory(None, rows, None)
    assert [r["version"] for r in out] == ["14.0", "14.1"] and all(r["software_key"] for r in out)


def test_ip_placeholder_name_takes_the_hostname_typed_name_is_kept():
    a = ITAsset(name="172.23.188.175", ip_address="172.23.188.175")
    name_from_hostname(a, {"host_name": "cv-ubuntu-test"}, {"", a.ip_address})
    assert a.name == "cv-ubuntu-test"
    b = ITAsset(name="Payments DB", ip_address="10.0.0.5")
    name_from_hostname(b, {"host_name": "pay-db-01"}, {"", b.ip_address})
    assert b.name == "Payments DB"


def test_agent_maker_from_mac_vendor_when_no_dmi():
    a = ITAsset(primary_mac="00:15:5d:11:d1:bd")
    ar._fill_agent_columns(a, {}, {})
    assert a.manufacturer == "Microsoft Corporation" and a.vendor == "Microsoft Corporation"
    b = ITAsset(primary_mac="00:15:5d:11:d1:bd", manufacturer="HP")
    ar._fill_agent_columns(b, {}, {})
    assert b.manufacturer == "HP" and b.vendor == "HP"


def test_linux_agentless_deep_read_sets_the_same_storage_as_the_agent():
    # lsblk -P prints human sizes ("320G" = 320 GiB); both paths must read them as the agent does
    from grc.modules.asset_discovery.services.deep_collect import _fill_columns_from_deep
    disks = [{"name": "vda", "size": "320G", "interface": "virtio"}, {"name": "vdb", "size": "476.9M"}]
    asset = ITAsset(name="lab", ip_address="10.0.0.5")
    _fill_columns_from_deep(asset, {"storage_disks": {"status": "discovered", "data": disks}})
    agent = ar._storage_gb({"status": "discovered", "data": {"physical_disks": disks}})
    assert asset.storage_gb == agent == 344
    win = ITAsset(name="win", ip_address="10.0.0.6")
    _fill_columns_from_deep(win, {"storage": {"status": "discovered", "data": {"physical_disks": [{"size_gb": 238}]}}})
    assert win.storage_gb == 238
