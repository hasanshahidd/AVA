# Ported from Avacom (avacom/rca/fix_runner.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Where and how an approved fix step runs (Phase 6.6).

- A command runs only through an SSH provider installed for exactly its host
  (compared without case; a short name only when it is unambiguous) whose
  "allow approved fixes" switch is on, and only when the server has sign-in
  (AVACOM_FIX_SSH_WITHOUT_SIGN_IN=true overrides that for an isolated lab).
- With AVACOM_FIX_SIMULATE=true (dummy data only; refused in production) a
  host without such a provider gets a simulated run that changes nothing.
- Only one simple command runs: no chaining, pipes, redirection, substitution,
  escapes or control characters, and none of a list of programs and actions
  that delete data, stop machines, change accounts or fetch code. This catches
  mistakes; it is not a sandbox. The SSH account's rights are the real limit:
  give it only what the fixes need.
"""

import dataclasses
import ipaddress
import logging
import os
import posixpath
import re
import shlex
import time

from grc.modules.helpdesk_native.rca.compat.providers import ProvidersFactory
from grc.modules.helpdesk_native.rca.rca import fix_safety
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

TIMEOUT_S = 300
MAX_OUTPUT_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 8000
POLL_S = 0.2
_TRUTHY = {"1", "true", "yes", "on"}
_CONTROL = re.compile("[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]")
_SHELL_SYNTAX = re.compile(r"[;&|`<>$\\]")
_BLOCKED_PROGRAMS = {
    "rm", "rmdir", "unlink", "shred", "wipefs", "dd", "fdisk", "sfdisk", "sgdisk", "parted", "mkswap", "truncate",
    "shutdown", "reboot", "halt", "poweroff", "init", "telinit", "kill", "killall", "pkill",
    "userdel", "useradd", "usermod", "passwd", "chpasswd", "visudo", "crontab",
    "iptables", "ip6tables", "nft", "ufw", "firewall-cmd", "setenforce",
    "curl", "wget", "nc", "ncat", "netcat", "socat", "telnet", "ftp", "tftp", "ssh", "scp", "sftp",
    "bash", "sh", "zsh", "ksh", "dash", "python", "python3", "perl", "ruby", "node", "php", "eval", "exec", "source",
    "xargs", "env", "nohup", "setsid", "chroot",
    # they run another command or a string, which this check would then not see
    "su", "runuser", "pkexec", "flock", "watch", "script", "setpriv", "unshare", "nsenter", "busybox", "command",
    "builtin",
}
# taken off to check the command they run: who it runs as, and how much it may use
_UNWRAPPED = {"sudo", "doas", "nice", "ionice", "timeout", "stdbuf", "chrt", "taskset", "time"}
_NOT_A_PROGRAM = re.compile(r"[\s*?\[\]{}~]")  # sudo -i 'rm -rf /x', {rm,-rf,/x}, /bin/r[m]: the shell decides
_BLOCKED_PREFIXES = ("mkfs",)
_SYSTEMCTL_ALLOWED = {"start", "restart", "reload", "status", "is-active", "is-failed", "show", "list-units"}
_SQL_CHANGES = re.compile(r"(?i)\b(drop|truncate|delete|alter|grant|revoke)\b")
logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Runner:
    kind: str          # "ssh" or "simulated"
    label: str         # shown to people: "SSH (ssh db-core-01 as fixer@db-core-01.bank.local)"
    provider_id: str | None = None
    provider_type: str | None = None


@dataclasses.dataclass(frozen=True)
class StepResult:
    ok: bool
    exit_code: int | None
    output: str


def _flag(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).strip().lower() in _TRUTHY


def simulate_enabled() -> bool:
    return _flag("AVACOM_FIX_SIMULATE")


def without_sign_in() -> bool:
    return False  # CAIVA: every Help Desk request is signed in (Avacom could run with AUTH_TYPE=noauth)


def blocked_reason(command: str) -> str | None:
    """Why Avacom does not run this command itself (a person can), or None."""
    if _CONTROL.search(command):
        return "It contains control or invisible characters."
    if _SHELL_SYNTAX.search(command):
        return "It chains, pipes, redirects or substitutes (one of ; & | < > $ ` \\)."
    try:
        words = shlex.split(command)
    except ValueError:
        return "It cannot be read as one command."
    while words and (name := posixpath.basename(words[0])) in _UNWRAPPED:  # sudo -n -u postgres, timeout 5
        words = fix_safety.skip_options(words[1:], fix_safety.LAUNCHERS.get(name, ""),
                                        assignments=name in fix_safety.WITH_ASSIGNMENTS)
        words = words[1:] if name in fix_safety.VALUE_FIRST else words
    if not words:
        return "It is empty."
    if _NOT_A_PROGRAM.search(words[0]):
        return "Its program name holds spaces or shell patterns, so the shell would decide what runs."
    program = posixpath.basename(words[0])
    if program in _BLOCKED_PROGRAMS or program.startswith(_BLOCKED_PREFIXES):
        return f"`{program}` can delete data, stop machines, change accounts or fetch code."
    if (stopping := fix_safety.stops([program.lower(), *words[1:]])) and stopping[0] == "stopped":
        return "It stops a service or a machine; a person does that after approval."
    if program == "systemctl" and len(words) > 1 and words[1] not in _SYSTEMCTL_ALLOWED:
        return f"`systemctl {words[1]}` is not one of {', '.join(sorted(_SYSTEMCTL_ALLOWED))}."
    if program == "find" and any(word in ("-delete", "-exec", "-execdir", "-ok") for word in words):
        return "`find` with -delete or -exec can delete or change files."
    if program in ("chmod", "chown", "chgrp") and any(word.startswith("-") and "R" in word for word in words[1:]):
        return f"Recursive `{program}` can change a whole tree."
    if program in ("psql", "mysql", "sqlcmd", "sqlplus") and _SQL_CHANGES.search(" ".join(words[1:])):
        return "The SQL drops, deletes, alters or grants."
    if harm := fix_safety.harm_in(command):  # what the RCA's own check calls destructive
        return f"It is {harm[0]}, which the owner does with their own procedure."
    return None


def _normalized(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _is_short_name(host: str) -> bool:
    if "." in host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def _same_host(step_host: str, configured: str) -> int:
    """2: the same name; 1: the same machine by short name (one side has no domain); 0: different."""
    step_host, configured = _normalized(step_host), _normalized(configured)
    if not step_host or not configured:
        return 0
    if step_host == configured:
        return 2
    if _is_short_name(step_host) and configured.split(".", 1)[0] == step_host and not _is_ip(configured):
        return 1
    if _is_short_name(configured) and step_host.split(".", 1)[0] == configured and not _is_ip(step_host):
        return 1
    return 0


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def find_runner(tenant_id: str, host: str) -> tuple[Runner | None, str | None]:
    """The runner for this host, or None and why a person runs the step."""
    candidates = {2: [], 1: []}
    if host and (not without_sign_in() or _flag("AVACOM_FIX_SSH_WITHOUT_SIGN_IN")):
        for provider in ProvidersFactory.get_installed_providers(tenant_id=tenant_id, include_details=True):
            if provider.type != "ssh":
                continue
            match = _same_host(host, str((provider.details or {}).get("authentication", {}).get("host") or ""))
            if match:
                candidates[match].append(provider)
    matches = candidates[2] or candidates[1]
    allowed = []
    for provider in matches:
        instance = ProvidersFactory.get_installed_provider(tenant_id=tenant_id, provider_id=provider.id,
                                                           provider_type=provider.type)
        config = instance.authentication_config
        if getattr(config, "allow_fixes", False):
            name = (provider.details or {}).get("name") or provider.id
            allowed.append(Runner("ssh", f"SSH ({name} as {config.user}@{config.host})", provider.id, provider.type))
    if len(allowed) > 1:
        return None, f"More than one SSH provider matches {host}; say which machine it is."
    if allowed:
        return allowed[0], None
    if simulate_enabled():
        return Runner("simulated", "simulated (nothing runs)"), None
    if without_sign_in() and not _flag("AVACOM_FIX_SSH_WITHOUT_SIGN_IN"):
        return None, "Commands do not run over SSH while the server runs without sign-in."
    return None, f"No SSH provider for {host} allows approved fixes."


def _clip(data: bytes) -> str:
    text = Redactor().text(data.decode("utf-8", errors="replace"))  # output can echo secrets; it is stored
    return text if len(text) <= MAX_OUTPUT_CHARS else text[: MAX_OUTPUT_CHARS - 1] + "…"


def _read(channel, deadline: float) -> tuple[bytes, bool]:
    """At most MAX_OUTPUT_BYTES of output, until the command ends or the deadline; (output, ended)."""
    chunks, size = [], 0
    while True:
        if channel.recv_ready():
            data = channel.recv(4096)
            if size < MAX_OUTPUT_BYTES:
                chunks.append(data[: MAX_OUTPUT_BYTES - size])
            size += len(data)
        elif channel.exit_status_ready():
            return b"".join(chunks), True
        elif time.monotonic() > deadline:
            return b"".join(chunks), False
        else:
            time.sleep(POLL_S)


def run(tenant_id: str, runner: Runner, host: str, command: str) -> StepResult:
    if runner.kind == "simulated":
        return StepResult(True, 0, f"simulated on {host}: {command}\n(nothing was run)")
    provider = ProvidersFactory.get_installed_provider(tenant_id=tenant_id, provider_id=runner.provider_id,
                                                       provider_type=runner.provider_type)
    channel = None
    try:
        # the provider's own client: its _query formats the command, which would break on braces
        _, stdout, _ = provider.client.exec_command(command, timeout=TIMEOUT_S)
        channel = stdout.channel
        channel.set_combine_stderr(True)
        output, ended = _read(channel, time.monotonic() + TIMEOUT_S)
        if not ended:
            return StepResult(False, None, _clip(output) + f"\n(stopped: no end after {TIMEOUT_S} s)")
        return StepResult(channel.recv_exit_status() == 0, channel.recv_exit_status(), _clip(output))
    except Exception as exc:
        logger.warning("fix step could not run", extra={"host": host, "error": str(exc)})
        return StepResult(False, None, f"could not run the command over SSH ({type(exc).__name__})")
    finally:
        for close in (getattr(channel, "close", None), provider.dispose):
            try:
                if close:
                    close()
            except Exception:
                logger.exception("could not close the SSH connection")
