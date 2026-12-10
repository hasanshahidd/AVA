"""r7 fixes (agent F2): honest credential / type labels, bindshell severity, ZAP launch.

#22 a failed Connect must not leave its login active      -> _shelve_unproven_login
#25 an imported asset with no login is not "credentialed" -> _surface_fields depth
#8  a general server with a DB port is a host, not a DB   -> fingerprint.classify / honest_device_type
#6  the 1524 root bind shell is not "info"                -> _open_port_severity
#3  ZAP must start when no ZAP_API_KEY is configured      -> _ensure_zap_daemon launch flags
"""
from types import SimpleNamespace

from grc.modules.asset_discovery.services.fingerprint import classify, honest_device_type
from grc.routers.assets_router import _surface_fields

MSF2_PORTS = [445, 22, 80, 139, 23, 5432, 3306]          # the lab Metasploitable 2 host
MSF2_FP = {"ssh_banner": "SSH-2.0-OpenSSH_4.7p1 Debian-8ubuntu1",
           "http_server": "Apache/2.2.8 (Ubuntu) DAV/2", "http_title": "Metasploitable2 - Linux"}


# ── #8 classification ────────────────────────────────────────────────────────
def test_general_server_with_db_ports_is_a_linux_host_not_a_database():
    out = classify(MSF2_PORTS, MSF2_FP)
    assert out["device_type"] == "host"
    assert out["os_guess"] == "linux"


def test_dedicated_database_box_stays_a_database():
    assert classify([3306], {})["device_type"] == "database"
    assert classify([22, 5432], {"ssh_banner": "SSH-2.0-OpenSSH_9.6 Ubuntu"})["device_type"] == "database"
    # web-only front + DB and no SSH/SMB: unchanged (never falls to "unknown")
    assert classify([80, 443, 8080, 3306], {})["device_type"] == "database"


def test_stored_database_label_is_corrected_at_read_time_only_for_general_servers():
    assert honest_device_type("database", MSF2_PORTS) == "host"
    assert honest_device_type("database", [3306]) == "database"
    assert honest_device_type("printer", MSF2_PORTS) == "printer"
    assert honest_device_type(None, None) is None


# ── #25 depth label ──────────────────────────────────────────────────────────
def _asset(**kw):
    base = dict(platform_properties=None, discovery_state=None, credential_profile_id=None)
    return SimpleNamespace(**{**base, **kw})


def test_imported_asset_without_login_is_not_credentialed():
    assert _surface_fields(_asset())[0] is None


def test_depth_follows_the_real_login_state():
    assert _surface_fields(_asset(discovery_state="unmanaged"))[0] == "surface"
    assert _surface_fields(_asset(discovery_state="managed"))[0] == "credentialed"
    assert _surface_fields(_asset(credential_profile_id=7))[0] == "credentialed"


def test_surface_device_type_uses_the_general_server_rule():
    a = _asset(discovery_state="unmanaged",
               platform_properties={"surface": {"open_ports": MSF2_PORTS, "device_type": "database"}})
    assert _surface_fields(a) == ("surface", MSF2_PORTS, "host")


# ── #6 bindshell severity ────────────────────────────────────────────────────
def test_root_bind_shell_port_is_not_info():
    from grc.modules.pentest.service import _open_port_severity
    assert _open_port_severity({"port": 1524, "service": "bindshell",
                                "version": "Metasploitable root shell"})[0] == "critical"
    assert _open_port_severity({"port": 1524, "service": "ingreslock?", "version": ""})[0] == "high"
    assert _open_port_severity({"port": 22, "service": "ssh", "version": "OpenSSH 4.7p1"}) == ("info", "")


# ── #3 ZAP launch without an API key ─────────────────────────────────────────
def _launch_cmd(monkeypatch, key):
    from grc.modules.pentest import service
    seen = {}

    def _down(*_a, **_k):
        raise RuntimeError("down")

    def _run(argv, **_k):
        seen["cmd"] = argv[-1]
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(service, "_zap_cfg", lambda: ("http://127.0.0.1:8090", key))
    monkeypatch.setattr(service, "_zap_get", _down)
    monkeypatch.setattr(service.subprocess, "run", _run)
    assert service._ensure_zap_daemon() is False       # probe stubbed down -> honest False
    return seen["cmd"]


def test_zap_uses_a_random_key_when_no_api_key_is_configured(monkeypatch):
    from grc.modules.pentest import service
    monkeypatch.delenv("ZAP_API_KEY", raising=False)
    _base, key = service._zap_cfg()
    assert len(key) == 32 and key == service._zap_cfg()[1]     # stable for the process, never empty
    cmd = _launch_cmd(monkeypatch, key)
    assert f"api.key={key}" in cmd and "api.disablekey=false" in cmd


def test_zap_keeps_key_checking_when_a_key_is_configured(monkeypatch):
    cmd = _launch_cmd(monkeypatch, "k123")
    assert "api.key=k123" in cmd and "api.disablekey=false" in cmd


# ── #22 failed Connect ───────────────────────────────────────────────────────
class _FakeDb:
    def __init__(self, prof, in_use):
        self.prof, self.in_use, self.commits = prof, in_use, 0

    def get(self, _model, _id):
        return self.prof

    def query(self, *_a):
        return self

    def filter(self, *_a):
        return self

    def first(self):
        return (1,) if self.in_use else None

    def commit(self):
        self.commits += 1


def test_failed_connect_deactivates_the_login_it_just_saved():
    from grc.modules.asset_discovery.router import _shelve_unproven_login
    prof = SimpleNamespace(id=9, is_active=True)
    db = _FakeDb(prof, in_use=False)
    _shelve_unproven_login(db, 1, 9, SimpleNamespace(credential_id=None))
    assert prof.is_active is False and db.commits == 1


def test_failed_connect_leaves_reused_or_proven_logins_alone():
    from grc.modules.asset_discovery.router import _shelve_unproven_login
    reused = SimpleNamespace(id=9, is_active=True)
    _shelve_unproven_login(_FakeDb(reused, in_use=False), 1, 9, SimpleNamespace(credential_id=9))
    assert reused.is_active is True
    proven = SimpleNamespace(id=9, is_active=True)      # already authenticated an asset
    _shelve_unproven_login(_FakeDb(proven, in_use=True), 1, 9, SimpleNamespace(credential_id=None))
    assert proven.is_active is True
