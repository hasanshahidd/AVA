"""Agentless Linux reads run as root when the login has passwordless sudo, like the
agent (root): `sshd -T`, other users' home folders (AI tools 1 vs 5 on WSL Ubuntu).
`sudo -n` never prompts; without it the script runs as the login, unchanged."""
import os
import shutil
import subprocess
import sys

import pytest

from grc.modules.compliance_plugins.services import agentless_inventory as ai
from grc.modules.compliance_plugins.services import ai_agentless

_BASH = shutil.which("bash")
_POSIX_BASH = _BASH and "system32" not in _BASH.lower()   # Windows' bash.exe is WSL, not this box

_SCRIPT = "echo \"who=${AS_ROOT:-login}\"; echo 'it'\"'\"'s quoted'"


def _run_wrapped(tmp_path, sudo_ok: bool) -> str:
    fake = tmp_path / "sudo"
    fake.write_text('#!/bin/sh\n[ "$1" = "-n" ] && shift\n'
                    f'{"" if sudo_ok else "exit 1"}\nAS_ROOT=root exec "$@"\n', newline="\n")
    fake.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    if sys.platform == "win32":   # cygwin bash wants a posix PATH entry
        env["PATH"] = subprocess.run([_BASH, "-c", f"cygpath -u '{tmp_path}'"], capture_output=True,
                                     text=True).stdout.strip() + ":/usr/bin:/bin"
    return subprocess.run([_BASH, "-c", ai.with_sudo(_SCRIPT)], capture_output=True, text=True,
                          env=env, timeout=20).stdout


@pytest.mark.skipif(not _POSIX_BASH, reason="needs a POSIX bash")
def test_script_runs_as_root_when_sudo_is_passwordless(tmp_path):
    assert _run_wrapped(tmp_path, True).split("\n")[:2] == ["who=root", "it's quoted"]


@pytest.mark.skipif(not _POSIX_BASH, reason="needs a POSIX bash")
def test_script_runs_once_as_the_login_without_sudo(tmp_path):
    assert _run_wrapped(tmp_path, False).split("\n")[:3] == ["who=login", "it's quoted", ""]


class _Client:
    def __init__(self, sent):
        self.sent = sent

    def exec_command(self, cmd, timeout=None):
        import io
        self.sent.append(cmd)
        return None, io.BytesIO(b""), io.BytesIO(b"")

    def close(self):
        pass


@pytest.fixture()
def sent(monkeypatch):
    out: list = []
    monkeypatch.setattr(ai, "_ssh_client", lambda creds, timeout=30: _Client(out))
    return out


def test_inventory_probe_tries_sudo(sent):
    ai.collect_linux({"ssh_host": "h"})
    assert sent == [ai.with_sudo(ai._LINUX_PROBE_SH)]


def test_deep_probe_tries_sudo(sent):
    ai.collect_linux_deep({"ssh_host": "h", "ssh_username": "u", "ssh_password": "p"})
    assert sent == [ai.with_sudo(ai._LINUX_DEEP_SH)]


def test_ai_reads_try_sudo(sent):
    ai_agentless._ssh_exec({"ssh_host": "h"}, "ls /home")
    assert sent == [ai.with_sudo("ls /home")]


# sshd present but `sshd -T` refused without root: "requires elevated privileges", never "tool not present".
def test_sshd_without_root_is_permission_denied_not_missing():
    out = ai._parse_deep_linux("@@SEC:sshd@@\nno hostkeys available -- exiting.\n")
    assert out["ssh_config"]["status"] == ai.PERMISSION_DENIED and not out["ssh_config"].get("data")


def test_sshd_as_root_keeps_only_the_settings():
    out = ai._parse_deep_linux("@@SEC:sshd@@\nport 22\npermitrootlogin no\n")
    assert out["ssh_config"]["data"] == {"port": "22", "permitrootlogin": "no"}


@pytest.mark.skipif(not _POSIX_BASH, reason="needs a POSIX bash")
def test_probe_keeps_the_sshd_error_text(tmp_path):
    line = next(l for l in ai._LINUX_DEEP_SH.splitlines() if l.startswith("sec sshd;"))
    fake = tmp_path / "sshd"
    fake.write_text("#!/bin/sh\necho 'no hostkeys available -- exiting.' >&2\nexit 1\n", newline="\n")
    fake.chmod(0o755)
    p = subprocess.run([_BASH, "-c", "cygpath -u '%s' 2>/dev/null || echo '%s'" % (tmp_path, tmp_path)],
                       capture_output=True, text=True).stdout.strip()
    script = 'sec() { echo "@@SEC:$1@@"; }; PATH="%s:/usr/bin:/bin"; %s' % (p, line)
    out = subprocess.run([_BASH, "-c", script], capture_output=True, text=True, timeout=20).stdout
    assert "no hostkeys available" in out and "__NA__" not in out
