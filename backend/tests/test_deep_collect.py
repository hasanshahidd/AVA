"""Credential store + deep-collection guard rails.

DB-free: the encryption boundary, credential-selection logic, and transport
inference. The full authenticated round-trip is exercised live elsewhere.
"""
import pytest

from grc.models import CredentialProfile
from grc.modules.asset_discovery.services import deep_collect as dc


# ── Credential model / secrecy ───────────────────────────────────────────────

def test_credential_secret_column_is_separate_from_a_returnable_field():
    """The secret lives in secret_encrypted; there is no plaintext column that
    could accidentally be serialised."""
    cols = set(CredentialProfile.__table__.columns.keys())
    assert "secret_encrypted" in cols
    assert "secret" not in cols and "password" not in cols


def test_credential_name_unique_per_tenant():
    uqs = [c for c in CredentialProfile.__table__.constraints
           if c.__class__.__name__ == "UniqueConstraint"]
    cols = {tuple(sorted(col.name for col in u.columns)) for u in uqs}
    assert ("name", "tenant_id") in cols


def test_credential_dict_never_includes_the_secret():
    from grc.modules.asset_discovery.router import _credential_dict

    class C:
        id = 1; name = "x"; kind = "winrm"; username = "u"; secret_kind = "password"
        secret_encrypted = "ENCRYPTED_BLOB"; domain = None; port = None
        winrm_transport = None; ssh_accept_unknown_hosts = False
        applies_to_cidrs = None; priority = 100; is_active = True
        created_at = None; created_by_name = None
    d = _credential_dict(C())
    assert "secret" not in d and "secret_encrypted" not in d
    assert d["has_secret"] is True  # presence signalled, value hidden


# ── Transport inference ──────────────────────────────────────────────────────

class _Asset:
    def __init__(self, fam=None):
        self.os_family = fam; self.os_normalized = None; self.ip_address = "10.0.0.1"


class _Obs:
    def __init__(self, ports):
        self.raw = {"open_ports": ports}


def test_transport_prefers_known_os():
    assert dc._transport_for_host(_Asset("windows"), _Obs([22])) == "windows"
    assert dc._transport_for_host(_Asset("ubuntu"), _Obs([445])) == "linux"


def test_transport_infers_from_ports_when_os_unknown():
    assert dc._transport_for_host(_Asset(), _Obs([445])) == "windows"
    assert dc._transport_for_host(_Asset(), _Obs([3389])) == "windows"
    assert dc._transport_for_host(_Asset(), _Obs([22])) == "linux"
    assert dc._transport_for_host(_Asset(), _Obs([])) is None


# ── CIDR applicability ───────────────────────────────────────────────────────

def test_cidr_match_semantics():
    assert dc._cidr_match("10.0.0.5", ["10.0.0.0/24"]) is True
    assert dc._cidr_match("10.9.0.5", ["10.0.0.0/24"]) is False
    assert dc._cidr_match("1.2.3.4", None) is True     # no cidrs = applies to all
    assert dc._cidr_match("1.2.3.4", []) is True
    assert dc._cidr_match(None, ["10.0.0.0/24"]) is False  # scoped cred needs an IP


def test_credentials_dict_shape_for_each_transport():
    class P:
        username = "svc"; domain = "CORP"; port = None; winrm_transport = None
        secret_kind = "password"; secret_encrypted = None
        ssh_accept_unknown_hosts = False
    win = dc._credentials_dict(P(), "10.0.0.9", "windows")
    assert win["winrm_endpoint"].endswith(":5986/wsman")
    assert win["winrm_username"] == "CORP\\svc"
    lin = dc._credentials_dict(P(), "10.0.0.9", "linux")
    assert lin["ssh_host"] == "10.0.0.9" and lin["ssh_port"] == 22


def test_executor_runs_deep_collect_after_resolve():
    import inspect
    from grc.modules.asset_discovery.services import executor
    src = inspect.getsource(executor.execute_run)
    assert "deep_collect_run" in src, "execute_run must attempt deep-collection after resolving"


def test_deep_collect_reads_every_host_no_cap(monkeypatch):
    """No per-run cap (owner: as many PCs as there are); each host once, through the shared workers."""
    from types import SimpleNamespace as NS
    obs = [NS(id=i, resolved_asset_id=i % 700) for i in range(1400)]   # 700 hosts, each seen twice

    class Q:
        def filter(self, *a): return self
        def first(self): return 1
        def all(self): return obs

    class DB:
        def get(self, model, rid): return NS(tenant_id=1)
        def query(self, *a): return Q()
        def get_bind(self): return None

    seen = []
    monkeypatch.setattr(dc, "_collect_run_host", lambda bind, t, r, a, o: seen.append(a) or ("skipped" if a == 3 else "collected"))
    assert dc.deep_collect_run(DB(), 5) == {"collected": 699, "failed": 0, "skipped": 1}
    assert sorted(seen) == list(range(700))


def test_wmi_collect_stays_windows_and_reads_defender(monkeypatch):
    """transport='wmi' is Windows over DCOM: no SSH/Linux path may run, the OS
    comes from the WMI caption (healing the old 'linux' mislabel), and the WMI
    security read feeds the posture. Rows are shaped like impacket's — CIM
    booleans arrive as the STRINGS 'True'/'False'."""
    import re
    from grc.models import ITAsset
    from grc.modules.compliance_plugins.services import agentless_inventory as ai, os_detector

    # The WMI EDR map must stay the PowerShell probe's $known map.
    ps = re.search(r"\$known = @\{(.*?)\}", ai._WIN_DEEP_PS).group(1)
    assert ai._EDR_SERVICES == dict(re.findall(r"'([^']+)'='([^']+)'", ps))

    linux = []
    monkeypatch.setattr(os_detector, "detect_linux", lambda c: linux.append("os") or ("linux", None, None))
    monkeypatch.setattr(ai, "collect_linux_deep", lambda c: linux.append("deep") or {})
    monkeypatch.setattr(dc, "decrypt_secret", lambda s: "pw")
    monkeypatch.setattr(ai, "collect_windows_wmi", lambda c: ([], {"os_version": "Microsoft Windows 11 Pro"}))
    rows = {"MSFT_MpComputerStatus": [{"AntivirusEnabled": "True", "RealTimeProtectionEnabled": "False", "AMEngineVersion": "1.1.26110.6"}],
            "AntiVirusProduct": [{"displayName": "Windows Defender", "productState": 0x61100},
                                 {"displayName": "Old AV", "productState": 0x60110}],
            "Win32_Service": [{"Name": "Sense", "State": "Stopped"}]}
    q = lambda ns, wql: next(v for k, v in rows.items() if k in wql)  # noqa: E731
    monkeypatch.setattr(ai, "collect_windows_wmi_deep", lambda c: ai._wmi_security_sections(q))

    class P:
        username = "svc"; domain = None; secret_encrypted = "x"

    class DB:
        add = flush = lambda self, *a: None
        def query(self, *a): raise RuntimeError("no db")  # connection registration is best-effort

    a = ITAsset(ip_address="10.0.0.7", os_family="linux", os_normalized="linux")
    dc.collect_host(DB(), a, P(), "wmi")

    assert linux == []
    assert (a.os_family, a.os_normalized, a.os_edition) == ("windows", "windows-11", "Pro")
    d = a.platform_properties["defender"]["data"]
    assert d["antivirus_enabled"] is True and d["realtime_protection"] is False
    av = a.platform_properties["security_products"]["data"]["antivirus"]
    assert [(x["enabled"], x["up_to_date"]) for x in av] == [(True, True), (False, False)]
    assert a.security_posture["antivirus_products"] == ["Windows Defender"]
    assert a.security_posture["edr_stopped"] == ["Microsoft Defender for Endpoint"]


def test_blank_defender_status_is_unreadable_not_antivirus_off():
    """Defender's blank placeholder (engine 0.0.0.0) - seen from an agent on prod 2026-12-09 - is an unreadable
    section, never antivirus/real-time/tamper off. The PS probe asks WMI before giving up."""
    from grc.modules.compliance_plugins.services import agentless_inventory as ai
    blank = {"AntivirusEnabled": "False", "AMEngineVersion": "0.0.0.0", "AntivirusSignatureAge": 65535}
    secs = ai._wmi_security_sections(lambda ns, wql: [blank] if "MpComputerStatus" in wql else [])
    assert secs["defender"]["status"] != "discovered" and not secs["defender"].get("data")
    assert "MSFT_MpComputerStatus" in ai._WIN_DEEP_PS and "Defender status unreadable" in ai._WIN_DEEP_PS


# ── Owner rule: a PC its CAIVA agent connected is never logged into by agentless ──

def test_agent_managed_host_is_never_logged_into(monkeypatch):
    from grc.models import ITAsset
    from grc.modules.compliance_plugins.services import agentless_inventory as ai
    called = []
    monkeypatch.setattr(ai, "collect_windows", lambda c: called.append("login") or ([], {}))
    monkeypatch.setattr(dc, "decrypt_secret", lambda s: "pw")

    class P:
        id = 1; username = "svc"; domain = None; secret_encrypted = "x"; port = None

    a = ITAsset(id=359, name="HP-PC", ip_address="10.0.0.7", origin_source="agent")
    with pytest.raises(RuntimeError, match=r"already connected by its CAIVA agent \(asset #359\)"):
        dc.collect_host(object(), a, P(), "windows")
    assert called == []



def test_a_swept_pc_that_got_the_agent_later_is_agent_managed(monkeypatch):
    """Owner rule (one method per PC): a PC a sweep or connector found first, with an ACTIVE agent bound now, is the
    agent's; agentless refuses it. A revoked agent hands it back. List pages pass the preloaded ids."""
    from grc.models import ITAsset
    from sqlalchemy.orm import Session as _S
    swept = ITAsset(id=296, tenant_id=1, name="DESKTOP-CE3EFJB", ip_address="10.11.11.212", origin_source="network_sweep")
    assert dc.agent_managed(swept, {296}) is True
    assert dc.agent_managed(swept, {5}) is False
    assert dc.agent_managed(swept) is False                       # not in a session: nothing to ask

    class _Db(_S):
        def __init__(self, active): super().__init__(); self.active = active
        def query(self, *a): return _Q((1,) if self.active else None)
    import sqlalchemy.orm as _orm
    monkeypatch.setattr(_orm, "object_session", lambda o: _Db(True))
    assert dc.agent_managed(swept) is True
    monkeypatch.setattr(_orm, "object_session", lambda o: _Db(False))
    assert dc.agent_managed(swept) is False

# ── Two machines with one hostname: the second's CIS connection must not clash (it rolled the scan back) ──

class _Q:
    def __init__(self, result): self.result = result
    def filter(self, *a): return self
    def first(self): return self.result


class _ConnDB:
    def __init__(self, results): self.results, self.added = list(results), []
    def query(self, *a): return _Q(self.results.pop(0))
    def add(self, o): self.added.append(o)
    def flush(self): pass


def test_connection_name_already_taken_gets_the_ip():
    from grc.models import ITAsset

    class P:
        username = "HP"; domain = None; secret_encrypted = "enc"; port = 5985

    a = ITAsset(tenant_id=1, host_name="HP-PC", ip_address="10.11.10.116")
    db = _ConnDB([None, (7,)])           # no connection for this host yet; the name is taken by another HP-PC
    dc._ensure_integration_connection(db, a, P(), "windows")
    assert db.added[0].connection_name == "Discovery — HP-PC (10.11.10.116)"

    db = _ConnDB([None, None])           # name free: unchanged
    dc._ensure_integration_connection(db, a, P(), "windows")
    assert db.added[0].connection_name == "Discovery — HP-PC"
