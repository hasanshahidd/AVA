"""/agents/jobs never ships an empty job. A rule whose shell command is missing or blocked by the read-only gate
was sent with no payload; the agent skipped it and the endpoint re-sent it every poll, pending forever."""
from types import SimpleNamespace

from grc.routers import agents_router as ar


class _Q:
    def __init__(self, rows):
        self.rows = rows

    def join(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.rows


def test_unrunnable_rule_is_finalized_not_shipped(monkeypatch):
    agent = SimpleNamespace(id=7, tenant_id=1, pending_scan_at=None, asset_id=None, os_family="linux", agent_version="1.3.3")
    ok = SimpleNamespace(id=1, rule_id="1.1", plugin_key="k1", benchmark="B", runner_type="linux_ssh",
                         check_definition={"command": "nginx -V 2>&1"})
    blocked = SimpleNamespace(id=2, rule_id="2.3.1", plugin_key="k2", benchmark="B", runner_type="linux_ssh",
                              check_definition={"command": "find / -name x -exec rm {} \;"})
    empty = SimpleNamespace(id=3, rule_id="9.9", plugin_key="k3", benchmark="B", runner_type="linux_ssh", check_definition={})
    rows = [(SimpleNamespace(id=11), ok), (SimpleNamespace(id=12), blocked), (SimpleNamespace(id=13), empty)]
    db = SimpleNamespace(query=lambda *a: _Q(rows), commit=lambda: None)
    done = []
    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, auth: agent)
    monkeypatch.setattr(ar, "_finalize_unrunnable", lambda db, run, plugin, tid: done.append(run.id))
    monkeypatch.setattr(ar, "_software_requests", lambda db, a: [])
    out = ar.agent_jobs(authorization="Bearer x", db=db)
    assert [j["run_id"] for j in out["jobs"]] == [11] and out["jobs"][0]["sh"]["command"].startswith("nginx -V")
    assert done == [12, 13]


def test_fd_duplication_is_not_a_file_write():
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
    assert _is_command_safe("nginx -V 2>&1")[0] and _is_command_safe("apachectl -M 2>&1 | grep ssl")[0]
    assert _is_command_safe("echo x >&2")[0]
    for bad in ("nginx -V > /tmp/x", "nginx -V &>/etc/out", "nginx -V 2>&1 >> /root/log"):
        assert not _is_command_safe(bad)[0], bad


def test_rules_for_another_os_are_not_applicable():
    from grc.modules.compliance_plugins.services.run_service import agent_not_applicable as na
    shell, ps = {"command": "nginx -V"}, {"command": "Get-Service"}
    assert na(shell, "linux_ssh", "windows").status == "skipped"          # Linux-only check on Windows
    assert na(shell, "linux_ssh", "linux") is None and na(shell, "linux_ssh", "darwin") is None
    assert na(ps, "windows_winrm", "linux").status == "skipped"
    assert na({"sql": "select 1", "applicable_host_families": ["linux"]}, "postgres_sql", "windows").status == "skipped"
    assert na({"sql": "select 1"}, "postgres_sql", "windows") is None     # SQL is not tied to the host OS
    assert na({**shell, "windows_winrm": {"command": "Get-Item x"}}, "linux_ssh", "windows") is None  # has a Windows form
    assert na(shell, "linux_ssh", None) is None                              # unknown OS: run it


def test_agent_jobs_marks_wrong_os_rules_not_applicable(monkeypatch):
    import grc.modules.compliance_plugins.services.run_service as rs
    agent = SimpleNamespace(id=7, tenant_id=1, pending_scan_at=None, asset_id=None, os_family="windows")
    linux_only = SimpleNamespace(id=1, rule_id="2.2.1", plugin_key="k", benchmark="CIS_NGINX", runner_type="linux_ssh",
                                 check_definition={"command": "grep -E '^user' /etc/nginx/nginx.conf"})
    db = SimpleNamespace(query=lambda *a: _Q([(SimpleNamespace(id=21), linux_only)]), commit=lambda: None)
    finals = []
    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, auth: agent)
    monkeypatch.setattr(ar, "_software_requests", lambda db, a: [])
    monkeypatch.setattr(rs, "_finalize_run", lambda db, run, result, **k: finals.append((run.id, result.status)))
    out = ar.agent_jobs(authorization="Bearer x", db=db)
    assert out["jobs"] == [] and finals == [(21, "skipped")]


def test_iis_from_the_w3svc_service():
    svc = {"status": "discovered", "data": [{"name": "W3SVC", "state": "Running"}, {"name": "Spooler"}]}
    e = ar.iis_software_entry(svc, "Microsoft Windows 11 Pro", [{"name": "Git", "version": "2.52"}])
    assert e["name"] == "Internet Information Services" and e["version"] == "10.0" and e["software_key"] == "iis-10"
    assert ar.iis_software_entry(svc, "Windows 11", [{"name": "IIS 10.0 Express"}])["name"] == "Internet Information Services"
    assert ar.iis_software_entry(svc, "Windows 11", [{"name": "Internet Information Services"}]) is None   # already listed
    assert ar.iis_software_entry({"data": [{"name": "Spooler"}]}, "Windows 11", []) is None                # no IIS
    assert ar.iis_software_entry(svc, "Windows Server 2012 R2", [])["version"] is None                   # unknown version


def test_windows_check_without_admin_rights_is_indeterminate_not_failed():
    from grc.modules.compliance_plugins.runners.winrm_runner import evaluate_windows_result
    cd = {"command": "Get-WebConfigurationProperty -pspath 'MACHINE/WEBROOT/APPHOST' -filter x", "expect": {"kind": "stdout_contains", "value": "Enabled"}}
    r = evaluate_windows_result(cd, "", 1, "Process should have elevated status to access IIS configuration data.")
    assert r.status == "error" and "administrator" in r.summary
    assert evaluate_windows_result(cd, "", 1, "Get-Content : Cannot find path 'web.config' because it does not exist.").status == "failed"
    assert evaluate_windows_result(cd, "Enabled : True", 0, "").status == "passed"


def test_deep_probe_lists_every_service_role_services_first():
    """The services list was cut at the first 300 (alphabetical), so a host with more services lost W3SVC and IIS never showed."""
    from grc.modules.compliance_plugins.services.agentless_inventory import _WIN_DEEP_PS, _win_deep_batches
    block = _WIN_DEEP_PS[_WIN_DEEP_PS.index("$out.services"):_WIN_DEEP_PS.index("$out.defender")]
    assert "-First 300" not in block and "-First 2000" in block
    assert block.index("$role") < block.index("Sort-Object") and all(s in block for s in ("W3SVC", "MSSQL", "postgresql", "NTDS"))
    assert max(len(b) for b in _win_deep_batches()) <= 2400   # still fits WinRM's command line on the agentless path


def test_timed_out_or_missing_command_is_error_not_fail(monkeypatch):
    """Exit -1 (timed out) / 127 (command not found) never evaluated the rule: grade "error", not "failed"."""
    import grc.modules.compliance_plugins.services.run_service as rs
    from grc.models import CompliancePlugin
    agent = SimpleNamespace(id=7, tenant_id=1, os_family="linux")
    plugin = SimpleNamespace(id=5, runner_type="linux_ssh", check_definition={
        "command": "nginx -t", "expect": {"kind": "exit_zero"}})
    runs = {i: SimpleNamespace(id=i, plugin_id=5, executed_by_agent_id=7, tenant_id=1, status="pending")
            for i in (31, 32, 33)}
    db = SimpleNamespace(get=lambda model, i: plugin if model is CompliancePlugin else runs.get(i), commit=lambda: None)
    finals = {}
    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, auth: agent)
    monkeypatch.setattr(rs, "_finalize_run", lambda db, run, result, **k: finals.__setitem__(run.id, result.status))
    body = ar.CisResultsIn(results=[
        ar.CisResultIn(run_id=31, exit_status=-1, stdout=""),
        ar.CisResultIn(run_id=32, exit_status=127, stderr="sh: nginx: not found"),
        ar.CisResultIn(run_id=33, exit_status=1, stdout="syntax error"),   # a real non-zero exit still fails
    ])
    out = ar.agent_jobs_results(body, authorization="Bearer x", db=db)
    assert out["applied"] == 3
    assert finals == {31: "error", 32: "error", 33: "failed"}
