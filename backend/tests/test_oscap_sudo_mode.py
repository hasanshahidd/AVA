"""Agentless oscap must run as root when the SSH user may sudo ONLY oscap (a locked-down scan
account), else root-only CIS rules come back "error" while the agent (root) gives pass/fail."""
import subprocess

from grc.modules.compliance_plugins.runners import oscap_runner as R

CREDS = {"ssh_username": "scan", "ssh_port": 22}


def _probe(monkeypatch, stdout):
    monkeypatch.setattr(R.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout, ""))
    return R._remote_sudo_mode("h", CREDS, [], False, {})


def test_sudo_mode_reads_the_probe_answer(monkeypatch):
    assert _probe(monkeypatch, "full\n") == "full"
    assert _probe(monkeypatch, "oscap\n") == "oscap"
    assert _probe(monkeypatch, "") == ""
    assert _probe(monkeypatch, "Welcome banner\noscap\n") == "oscap"
    assert _probe(monkeypatch, "something else\n") == ""


def test_oscap_only_sudo_runs_sudo_oscap_not_oscap_ssh():
    cmd = R._oscap_only_sudo_command("h", CREDS, ["-o", "X=1"], "xccdf_p; rm -rf /")
    assert cmd[0] == "ssh" and "scan@h" in cmd and "oscap-ssh" not in cmd
    script = cmd[-1]
    assert "sudo -n oscap xccdf eval --profile 'xccdf_p; rm -rf /'" in script  # profile is quoted
    assert 'cat > "$d/ds.xml"' in script and 'rm -rf "$d"' in script
