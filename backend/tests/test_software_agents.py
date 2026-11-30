"""Software agents: library lookup (for-software aliases), install commands, installer
input whitelisting, and server-side scoring of SQL rules a software agent ran locally."""
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("SESSION_SECRET", "test-software-agents")  # routers import auth_router

from grc.routers import software_agents_router as sw  # noqa: E402
from grc.routers.agents_router import CisResultIn, _score_agent_sql  # noqa: E402


class _Req:
    def __init__(self, tenant="ava"):
        self.headers = {"host": "app.caiva.io"}
        self.url = SimpleNamespace(scheme="https", netloc="app.caiva.io")
        self.state = SimpleNamespace(tenant_slug=tenant)


@pytest.mark.parametrize("name,key", [
    ("postgresql-18", "postgresql"), ("PostgreSQL 18 (x64)", "postgresql"), ("Microsoft SQL Server 2022 (64-bit)", "mssql"),
    ("apache-httpd-2.4", "apache"), ("iis-10", "iis"), ("Google Chrome", "chrome"), ("chrome", "chrome"),
    ("WhatsApp Desktop", "whatsapp"), ("Microsoft Edge", "edge"), ("Zoom Workplace", "zoom"), ("Docker Desktop", "docker"),
    ("Microsoft Edge WebView2 Runtime", None), ("Chrome Remote Desktop Host", None), ("Notepad++", None), ("", None),
])
def test_for_software_aliases_map_to_the_library_card(name, key):
    assert sw.library_key_for(name) == key


def test_library_levels_and_binaries():
    by = {e["key"]: e for e in sw.LIBRARY}
    assert by["postgresql"]["level"] == "full" and by["chrome"]["level"] == "app" and by["oracle"]["level"] == "planned"
    assert sw._bin_name("postgresql", "windows-amd64") == "ava-swagent-postgresql-windows-amd64.exe"
    assert sw._bin_name("chrome", "linux-arm64") == "ava-swagent-app-linux-arm64"   # every app product shares the app agent
    pub = sw._public_entry(by["chrome"])
    assert "spec" not in pub and "aliases" not in pub and pub["mode"] == "sw:chrome"


def test_install_commands_per_os_and_none_where_unsupported():
    out = sw._install(_Req(), "iis", "enr_" + "a" * 40, "ava", "public")
    assert out["linux"] is None
    w = out["windows"]
    assert w["command"].startswith('iwr "https://app.caiva.io/api/agents/software-agents/installer/iis/windows/enr_')
    assert "tenant_slug=ava" in w["command"] and w["service"] == "AvaAgent-iis" and len(w["steps"]) == 4
    pg = sw._install(_Req(), "postgresql", "enr_" + "b" * 40, "ava", "public")
    assert pg["linux"]["command"].endswith("| sudo sh") and "peer" in pg["linux"]["steps"][2]
    assert "local.json" in pg["windows"]["steps"][2]


def test_installer_refuses_malformed_token_and_bakes_app_key():
    with pytest.raises(HTTPException) as e:
        sw.download_installer("postgresql", "linux", 'x"; rm -rf /', _Req())
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        sw.download_installer("oracle", "linux", "enr_" + "c" * 40, _Req())   # not built: no installer
    script = sw.download_installer("chrome", "windows", "enr_" + "d" * 40, _Req())
    assert '$Key = "chrome"' in script and "/bin/$Key/windows-amd64" in script and " --app chrome" in script
    lin = sw.download_installer("postgresql", "linux", "enr_" + "e" * 40, _Req())
    assert 'KEY="postgresql"' in lin and "--app" not in lin and 'AVA_TENANT="ava"' in lin


def test_for_software_unavailable_paths_need_no_token():
    user = SimpleNamespace(id=1)
    r = sw.for_software(_Req(), software_key="Notepad++", current_user=user, db=None)
    assert r["available"] is False and r["agent"] is None
    r = sw.for_software(_Req(), software_key="oracle-db-19c", current_user=user, db=None)
    assert r["available"] is False and r["agent"]["key"] == "oracle" and "not built" in r["reason"]


def _plugin(expect):
    return SimpleNamespace(check_definition={"sql": "SELECT setting FROM pg_settings WHERE name='ssl'", "expect": expect})


def test_agent_sql_results_are_scored_like_the_agentless_runner():
    ok = _score_agent_sql(_plugin({"kind": "first_value_equals", "expected": "on"}), CisResultIn(run_id=1, rows=[["on"]], rowcount=1))
    assert ok.status == "passed" and ok.raw_output["engine"] == "agent-sql"
    bad = _score_agent_sql(_plugin({"kind": "first_value_equals", "expected": "on"}), CisResultIn(run_id=1, rows=[["off"]], rowcount=1))
    assert bad.status == "failed"
    zero = _score_agent_sql(_plugin({"kind": "row_count_zero"}), CisResultIn(run_id=1, rows=[], rowcount=0))
    assert zero.status == "passed"
    err = _score_agent_sql(_plugin({"kind": "row_count_zero"}), CisResultIn(run_id=1, error="permission denied"))
    assert err.status == "error" and "permission denied" in err.summary


def _child(**kw):
    base = dict(id=9, name="PostgreSQL 18 @ host", os_normalized="postgresql-18", platform_properties={
        "agent_software_scan": {"status": "waiting", "agent_id": 4, "software_key": "postgresql-18"}},
        app_attributes_json=None, platform_kind=None, os_version=None, detected_software_json=None,
        last_seen_at=None, last_seen_source=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_host_agent_request_carries_the_collector_to_run():
    assert sw.host_agent_request(_child(), {"software_key": "postgresql-18"}) == {"library_key": "postgresql", "level": "full", "spec": None}
    chrome = sw.host_agent_request(_child(os_normalized="google-chrome"), {"software_key": "google-chrome", "name": "Google Chrome"})
    assert chrome["library_key"] == "chrome" and chrome["level"] == "app" and chrome["spec"]["win"]["procs"] == ["chrome"]
    assert sw.host_agent_request(_child(os_normalized="notepad"), {"name": "Notepad++"})["library_key"] is None


def test_host_agent_result_lands_like_a_software_report_and_flips_waiting():
    child = _child()
    agent = SimpleNamespace(id=4)
    changed = sw.land_host_agent_result(None, agent, child, {
        "software_key": "postgresql-18", "product": "PostgreSQL", "version": "18.0", "ports": [5433],
        "config_paths": ["/etc/postgresql/18/main/postgresql.conf"], "properties": {"settings": {"status": "discovered", "data": {"ssl": "on"}}},
        "unexpected": "ignored"})
    pp = child.platform_properties
    assert changed and child.os_version == "PostgreSQL 18.0" and child.os_normalized == "postgresql-18"
    assert child.platform_kind == "database" and pp["settings"]["data"]["ssl"] == "on"
    assert pp["agent_software_scan"]["status"] == "done" and pp["agent_software_scan"]["result"]["version"] == "18.0"
    assert pp["software_agent"]["agent_id"] == 4 and child.app_attributes_json["listen_port"] == 5433
    with pytest.raises(HTTPException):
        sw.land_host_agent_result(None, agent, _child(name="Notepad++ @ h", os_normalized="notepad"), {"product": "x", "properties": {}})
