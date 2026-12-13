"""Linux SSH check runner using paramiko.

`check_definition` shape:
    {
      "command": "cat /etc/ssh/sshd_config",       # the read-only shell command
      "expect": {
         "kind": "exit_zero" | "stdout_contains" | "stdout_not_contains"
                 | "stdout_regex" | "stdout_not_regex"
                 | "line_kv_equals",
         "value": "...",                # for *_contains / regex
         "field": "PermitRootLogin",    # for line_kv_equals
         "expected": "no"               # for line_kv_equals
      },
      "pass_message": "...",
      "fail_message": "...",
      "timeout_seconds": 15,
    }

Credentials dict expected keys: ssh_host, ssh_port, ssh_username,
ssh_password OR ssh_private_key (PEM string).
Read-only contract: commands are NEVER executed with sudo and the runner
performs no shell substitution on the command string.
"""
from __future__ import annotations

import io
import re
from typing import Any, Dict, Optional

from .registry import RunnerResult, register

try:
    import paramiko
    PARAMIKO_AVAILABLE = True
except ImportError:  # pragma: no cover
    PARAMIKO_AVAILABLE = False


_DENY_PATTERNS = [
    re.compile(r"\bsudo\b"),
    re.compile(r"\brm\b"),
    re.compile(r"\bmv\b"),
    re.compile(r"\bdd\b"),
    re.compile(r"\b(systemctl|service)\s+(start|stop|restart|reload)\b"),
    re.compile(r"\b(apt|yum|dnf|snap)\s+(install|remove|purge)\b"),
]
# Redirects that write to a real file are unsafe. Permit redirects to
# /dev/null and /dev/stderr (common no-op patterns like `2>/dev/null`).
_REDIRECT_RE = re.compile(r"(?<![0-9])[12]?>>?\s*(\S+)")


def _is_command_safe(cmd: str) -> tuple[bool, str]:
    for pat in _DENY_PATTERNS:
        if pat.search(cmd):
            return False, f"Command rejected by read-only safety filter: matches {pat.pattern!r}"
    for target in _REDIRECT_RE.findall(cmd):
        # "&1"/"&2" are fd duplications (2>&1), not files; "&>file" still matches ">file" and is refused
        if target not in ("/dev/null", "/dev/stderr", "/dev/stdout") and not re.fullmatch(r"&[0-9]", target):
            return False, f"Command rejected: write-redirect to '{target}' is not permitted"
    return True, ""


def _eval_single(kind: str, stdout: str, exit_status: int, expect: Dict[str, Any]) -> tuple[bool, str]:
    if kind == "exit_zero":
        return exit_status == 0, f"exit_status={exit_status}"
    if kind == "stdout_contains":
        v = expect.get("value", "")
        return v in stdout, f"contains {v!r}: {v in stdout}"
    if kind == "stdout_not_contains":
        v = expect.get("value", "")
        return v not in stdout, f"not contains {v!r}: {v not in stdout}"
    if kind == "stdout_equals":
        v = str(expect.get("value", expect.get("expected", "")))
        actual = (stdout or "").strip()
        return actual == v, f"equals {v!r}: {actual == v}"
    if kind == "stdout_regex":
        v = expect.get("value", "")
        ok = bool(re.search(v, stdout, re.MULTILINE))
        return ok, f"regex {v!r}: {ok}"
    if kind == "stdout_not_regex":
        v = expect.get("value", "")
        ok = not bool(re.search(v, stdout, re.MULTILINE))
        return ok, f"!regex {v!r}: {ok}"
    if kind == "line_kv_equals":
        field = expect.get("field", "")
        expected = str(expect.get("expected", ""))
        # Look for "field VALUE" or "field=VALUE" matching (case-insensitive),
        # ignoring lines that begin with '#'.
        pat = re.compile(rf"^\s*{re.escape(field)}\s*[=\s]\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
        # Use the LAST non-comment value, mirroring sshd/grub config semantics.
        non_comment = "\n".join(ln for ln in stdout.splitlines() if not ln.lstrip().startswith("#"))
        matches = pat.findall(non_comment)
        if not matches:
            return False, f"field '{field}' not found in stdout"
        actual = matches[-1].lower()
        ok = actual == expected.lower()
        return ok, f"{field}={actual} (expected {expected})"
    return False, f"Unknown expect kind: {kind}"


def _evaluate_ssh(stdout: str, exit_status: int, expect: Dict[str, Any]) -> tuple[bool, str]:
    kind = (expect or {}).get("kind", "exit_zero")
    # Compound kinds are pipe-separated (e.g. "exit_zero|stdout_contains"); ALL
    # sub-conditions must hold against the same expect dict.
    if "|" in kind:
        parts = [k.strip() for k in kind.split("|") if k.strip()]
        all_ok = True
        details = []
        for k in parts:
            ok, d = _eval_single(k, stdout, exit_status, expect)
            all_ok = all_ok and ok
            details.append(f"{k}={ok}")
        return all_ok, "; ".join(details)
    return _eval_single(kind, stdout, exit_status, expect)


def _sanitize_command(cmd: str) -> str:
    """Strip a trailing dangling pipe. A known library data bug leaves commands
    ending in `... | ` (nothing after the pipe) — a shell syntax error, so the
    command exits non-zero with empty output and the rule always false-fails."""
    c = cmd.rstrip()
    while c.endswith("|"):
        c = c[:-1].rstrip()
    return c


@register("linux_ssh")
@register("netdev_ssh")  # Cisco IOS/NX-OS/ASA/Firepower — same SSH transport
def linux_ssh_runner(check_definition: Dict[str, Any], credentials: Dict[str, Any]) -> RunnerResult:
    if not PARAMIKO_AVAILABLE:
        return RunnerResult(
            status="error",
            summary="paramiko is not installed on this server.",
            error_message="ImportError: paramiko",
        )

    command = check_definition.get("command")
    if not command or not isinstance(command, str):
        return RunnerResult(status="error", summary="Missing 'command' in check_definition.", error_message="invalid_check_definition")
    command = _sanitize_command(command)
    safe, reason = _is_command_safe(command)
    if not safe:
        return RunnerResult(status="error", summary=reason, error_message="unsafe_command")

    host = credentials.get("ssh_host")
    port = int(credentials.get("ssh_port") or 22)
    user = credentials.get("ssh_username")
    password = credentials.get("ssh_password")
    pkey_pem = credentials.get("ssh_private_key")
    if not host or not user or not (password or pkey_pem):
        return RunnerResult(status="error", summary="SSH credentials missing (need ssh_host, ssh_username, and ssh_password or ssh_private_key).", error_message="missing_credentials")

    timeout = int(check_definition.get("timeout_seconds") or 15)

    client = paramiko.SSHClient()
    # Read-only contract: refuse unknown hosts by default to prevent MITM. A
    # tenant can opt-in per-connection by setting `ssh_accept_unknown_hosts=true`
    # (e.g. ephemeral lab hosts). Production hosts should preload host keys via
    # the `ssh_known_hosts` credential entry.
    accept_unknown = str(credentials.get("ssh_accept_unknown_hosts", "")).lower() in ("1", "true", "yes")
    known_hosts_pem = credentials.get("ssh_known_hosts")
    # Always try to load the system known_hosts file (~/.ssh/known_hosts +
    # /etc/ssh/ssh_known_hosts) so operators can manage trust the standard
    # OpenSSH way — paramiko silently skips files that don't exist.
    try:
        client.load_system_host_keys()
    except Exception:
        pass
    if known_hosts_pem:
        try:
            client.get_host_keys().load(io.StringIO(known_hosts_pem))  # type: ignore[arg-type]
        except Exception:
            pass
    if accept_unknown:
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    else:
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    try:
        connect_kwargs: Dict[str, Any] = dict(
            hostname=host,
            port=port,
            username=user,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        if pkey_pem:
            try:
                pkey = paramiko.RSAKey.from_private_key(io.StringIO(pkey_pem))
            except paramiko.SSHException:
                pkey = paramiko.Ed25519Key.from_private_key(io.StringIO(pkey_pem))
            connect_kwargs["pkey"] = pkey
        else:
            connect_kwargs["password"] = password
        client.connect(**connect_kwargs)

        # Non-root: let the check's errors reach stderr (stdout + exit code are unchanged) so a
        # permission failure is seen as such instead of an empty "not configured".
        run_cmd = command if user == "root" else _SWALLOWS_ERRORS.sub("", command)
        stdin, stdout, stderr = client.exec_command(run_cmd, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = stdout.channel.recv_exit_status()
    except Exception as exc:  # noqa: BLE001
        return RunnerResult(
            status="error",
            summary=f"SSH execution failed: {exc}",
            error_message=str(exc),
        )
    finally:
        try:
            client.close()
        except Exception:
            pass

    return evaluate_ssh_result(check_definition, out, rc, err, command=command, login_is_root=(user == "root"))


# Same as the agent results endpoint (agents_router._UNEVALUABLE_EXIT): no evidence either way.
_UNEVALUABLE_EXIT = {-1: "the check timed out or could not start", 127: "the check command was not found"}
_SWALLOWS_ERRORS = re.compile(r"2>\s*/dev/null")
_NO_RIGHTS = re.compile(r"permission denied|operation not permitted|must be root|are you root|\(13:", re.I)


def evaluate_ssh_result(check_definition: Dict[str, Any], out: str, rc: int,
                        err: str = "", command: Optional[str] = None,
                        login_is_root: bool = True) -> RunnerResult:
    """Score a linux_ssh/netdev_ssh check from its RAW output + exit status.

    This is the SAME scoring the live SSH runner applies, factored out so an agent
    that ran the check LOCALLY (macOS endpoint agent: no SSH, runs the command as
    root and ships raw stdout) is scored IDENTICALLY to a credentialed SSH scan."""
    command = command if command is not None else (check_definition.get("command") or "")
    expect = check_definition.get("expect") or {}
    ok, detail = _evaluate_ssh(out, rc, expect)

    # Same integrity rule as the WinRM runner: a check whose command failed and
    # returned nothing cannot establish compliance. Negative expectations
    # ("must not contain", "must be empty") pass on empty output by
    # construction, so a broken command would otherwise be recorded as
    # compliant. This runner serves Linux, Cisco/netdev and the SQL benchmarks,
    # so the same false-pass class applies to all of them.
    no_evidence = (rc != 0) and not (out or "").strip()
    raw = {"command": command, "exit_status": rc, "stdout": (out or "")[:8192],
           "stderr": (err or "")[:2048], "expectation_detail": detail}
    if rc in _UNEVALUABLE_EXIT:
        return RunnerResult(status="error", summary=f"Could not evaluate: {_UNEVALUABLE_EXIT[rc]}.",
                            error_message=(err or "")[:500] or _UNEVALUABLE_EXIT[rc], raw_output=raw)
    # A non-root login that was refused: no evidence, not a fail (live: `nginx -T` as a sudo-less
    # user returned nothing -> 7 false fails vs the root agent).
    if not ok and no_evidence and not login_is_root and _NO_RIGHTS.search(err or ""):
        return RunnerResult(
            status="error",
            summary=("Indeterminate — this login is not root and the check was refused "
                     "(permission denied). Scan with a root login or the CAIVA agent. This is NOT a fail."),
            error_message=(err or "")[:500],
            raw_output={**raw, "suppressed_verdict": "failed"},
        )
    if ok and no_evidence:
        return RunnerResult(
            status="error",
            summary=(
                "Indeterminate — the check command failed and returned no output, "
                f"so compliance could not be established (exit_status={rc}). "
                "This is NOT a pass."
            ),
            error_message=(err or "")[:2048] or f"command exited {rc} with empty stdout",
            raw_output={
                "command": command,
                "exit_status": rc,
                "stdout": (out or "")[:8192],
                "stderr": (err or "")[:2048],
                "expectation_detail": detail,
                "suppressed_verdict": "passed",
            },
        )

    msg = (check_definition.get("pass_message") if ok else check_definition.get("fail_message")) or detail

    # Truncate stdout for storage (keep first 8KB).
    out = out or ""
    if len(out) > 8192:
        stored_out = out[:8192] + f"\n…[truncated, total {len(out)} bytes]"
    else:
        stored_out = out

    return RunnerResult(
        status="passed" if ok else "failed",
        summary=f"{msg} ({detail})",
        raw_output={
            "command": command,
            "exit_status": rc,
            "stdout": stored_out,
            "stderr": (err or "")[:2048],
            "expectation_detail": detail,
        },
    )
