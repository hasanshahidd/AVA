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
