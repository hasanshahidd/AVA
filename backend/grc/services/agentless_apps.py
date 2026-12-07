"""Credentialed (agentless) reads of no-login software: the SAME read-only recipe the host's CAIVA agent runs
(agent/collectors/app.go: appWinPS + AppSummary), over the host's own WinRM login. Owner rule 2026-12-07: the agent
and the credentialed scan read every no-login product on a host the same way; only databases need their own login.

What it reads per product: installs (version, publisher, install path, scope), running processes, listening ports,
the signed binary, services, autostart entries, updater tasks, and for browsers the managed policies and extensions.
"""
from __future__ import annotations

import json
import logging
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_APP_GO = Path(__file__).resolve().parents[3] / "agent" / "collectors" / "app.go"
_UPDATER = re.compile(r"update|maintenance|adobearm", re.I)
_UPDATE_OFF_POLICY = re.compile(r"(UpdateDefault|AutoUpdateCheckPeriodMinutes|DisableAppUpdate|AppAutoUpdate|AutoUpdateEnabled|UpdatesSuppressed)", re.I)
_CHROMIUM_EXT = re.compile(r"^[a-p]{32}$")
READ_BUDGET_S = 300          # one host's credentialed app reads, all products together
_PER_APP_TIMEOUT_S = 120


@lru_cache(maxsize=1)
def win_script() -> str:
    """The agent's Windows recipe, verbatim.
    shortcut: read from the agent's Go source so both paths run one recipe; move it to a shared app_win.ps1 with
    go:embed at the next agent build."""
    m = re.search(r"const appWinPS = `(.*?)`", _APP_GO.read_text(encoding="utf-8"), re.S)
    if not m:
        raise RuntimeError(f"the Windows app recipe was not found in {_APP_GO}")
    return m.group(1)


def _q(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def win_env(spec: Dict[str, Any]) -> str:
    """The recipe's inputs, as the agent passes them (environment variables), set at the top of the script."""
    w = spec.get("win") or {}
    env = {"CAIVA_APP_DISPLAY": w.get("display") or "", "CAIVA_APP_APPX": w.get("appx") or "",
           "CAIVA_APP_PROCS": ",".join(w.get("procs") or []), "CAIVA_APP_SERVICES": ",".join(w.get("services") or []),
           "CAIVA_APP_TASKS": w.get("tasks") or "", "CAIVA_APP_POLICY": ";".join(w.get("policy") or []),
           "CAIVA_APP_EXT": ";".join(w.get("ext") or []), "CAIVA_APP_EXE": ";".join(w.get("exe") or [])}
    return "".join(f"$env:{k}={_q(v)}\n" for k, v in env.items())


def summary(spec: Dict[str, Any], f: Dict[str, Any]) -> Dict[str, Any]:
    """Port of collectors.AppSummary: version, install path, publisher, signature, running, boot, ports, auto-update."""
    rows = list(f.get("installs") or []) + list(f.get("packages") or [])
    first = lambda k: next((str(r.get(k)) for r in rows if isinstance(r, dict) and r.get(k)), "")  # noqa: E731
    binary = f.get("binary") if isinstance(f.get("binary"), dict) else None
    s: Dict[str, Any] = {"installed": bool(rows), "version": first("version") or (binary or {}).get("file_version") or "",
                         "install_path": first("install_path"), "publisher": first("publisher")}
    if not s["install_path"] and binary and binary.get("path"):
        s["install_path"] = re.sub(r"[\\/][^\\/]*$", "", str(binary["path"]))
    if binary:
        s["signature"] = binary.get("signature") or ""
        if binary.get("signer"):
            s["signed_by"] = binary["signer"]
    s["running"] = bool(f.get("running"))
    boot, updater = bool(f.get("autostart")), ""
    for sv in f.get("services") or []:
        name, mode = str(sv.get("name") or ""), str(sv.get("start_mode") or "")
        on = mode.lower() == "auto" or mode.startswith("enabled")
        if _UPDATER.search(name):
            if on or mode.lower() == "manual":
                updater = name
            continue
        boot = boot or on
    s["starts_at_boot"] = boot
    s["listening_ports"] = list(f.get("ports") or [])
    auto = f"on ({updater} service)" if updater else "not detected"
    for t in f.get("update_tasks") or []:
        if str(t.get("state") or "").lower() != "disabled":
            auto = f"on ({t.get('name')})"
            break
    for k, v in (f.get("policies") or {}).items():
        if _UPDATE_OFF_POLICY.search(k) and str(v).lower() in ("0", "false"):
            auto = f"off by policy ({k})"
    s["auto_update"] = auto
    if spec.get("kind") == "browser":
        s["managed_policies"] = len(f.get("policies") or {})
        s["extensions"] = len(f.get("extensions") or [])
    return s


def _sec(data: Any) -> Dict[str, Any]:
    return {"status": "discovered", "data": data}


def report(spec: Dict[str, Any], f: Dict[str, Any]) -> Dict[str, Any]:
    """The read in the shape the agent posts (product, version, edition, ports, config_paths, properties)."""
    # a Chromium extension folder is a 32-letter a-p id; the local folder path is not reported
    f["extensions"] = [{k: v for k, v in e.items() if k != "dir"} for e in (f.get("extensions") or [])
                       if isinstance(e, dict) and (not e.get("dir") or _CHROMIUM_EXT.match(str(e.get("id") or "")))]
    s = summary(spec, f)
    props: Dict[str, Any] = {"engine": spec.get("name"), "version": s["version"], "summary": _sec(s),
                             "installs": _sec(list(f.get("installs") or []) + list(f.get("packages") or [])),
                             "running": _sec(f.get("running") or []), "services": _sec(f.get("services") or []),
                             "autostart": _sec(f.get("autostart") or []), "update_tasks": _sec(f.get("update_tasks") or [])}
    if f.get("binary"):
        props["binary"] = _sec(f["binary"])
    if spec.get("kind") == "browser":
        props["policies"] = _sec(f.get("policies") or {})
        props["extensions"] = _sec(f.get("extensions") or [])
    return {"product": spec.get("name"), "version": s["version"], "edition": s["publisher"], "ports": s["listening_ports"],
            "config_paths": [s["install_path"]] if s["install_path"] else [], "properties": props}


def run_ps_stdin(session, script: str, timeout: int = _PER_APP_TIMEOUT_S) -> str:
    """Run a long read-only script over WinRM through stdin: run_ps sends it on the command line, which Windows caps
    near 8 KB. Returns stdout."""
    p = session.protocol
    shell = p.open_shell()
    try:
        cmd = p.run_command(shell, "powershell", ["-NoProfile", "-NonInteractive", "-Command",
                                                  "& ([scriptblock]::Create([Console]::In.ReadToEnd()))"])
        try:
            p.send_command_input(shell, cmd, script.encode("utf-8"), end=True)
            out, _err, _rc = p.get_command_output(shell, cmd)
        finally:
            p.cleanup_command(shell, cmd)
    finally:
        p.close_shell(shell)
    return (out or b"").decode("utf-8", errors="replace")


def read_windows_apps(session, host, now=None) -> int:
    """Read every no-login library product installed on this Windows host (over its WinRM login) into the host's
    software_facts, the same store the host's agent fills. One product failing never stops the next. Returns how many
    were read."""
    from grc.routers.software_agents_router import LIB
    from grc.services.software_track import host_reads, store_host_facts
    keys: List[str] = []
    for e in host.detected_software_json or []:
        k = host_reads(e.get("name"), e.get("software_key")) if isinstance(e, dict) else None
        if k and k not in keys and (LIB.get(k) or {}).get("level") == "app" and (LIB[k].get("spec") or {}).get("win"):
            keys.append(k)
    script, done, start = win_script(), 0, time.monotonic()
    for k in keys:
        if time.monotonic() - start > READ_BUDGET_S:
            logger.info("agentless_apps: read budget spent on %s after %d of %d products", host.ip_address, done, len(keys))
            break
        spec = LIB[k]["spec"]
        try:
            out = run_ps_stdin(session, win_env(spec) + script).strip()
            facts = json.loads(out[out.index("{"):]) if "{" in out else None
        except Exception as exc:  # noqa: BLE001 — one product's read must not stop the next
            logger.info("agentless_apps: %s on %s failed: %s", k, host.ip_address, exc)
            continue
        if isinstance(facts, dict):
            store_host_facts(host, k, report(spec, facts), now, via="credentialed_scan")
            done += 1
    return done
