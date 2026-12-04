"""Host OS health (PMM node-exporter / WMI style) over a saved host login. Read-only, fixed commands.

Integration types (the service maps both to this engine):
  linux_ssh      paramiko; keys ssh_host, ssh_port, ssh_username, ssh_password | ssh_private_key,
                 ssh_known_hosts, ssh_accept_unknown_hosts (host-key trust exactly like the SSH runner:
                 system + supplied known_hosts, RejectPolicy unless ssh_accept_unknown_hosts is set)
  windows_winrm  pywinrm PowerShell; keys winrm_endpoint, winrm_username, winrm_password, winrm_transport,
                 winrm_server_cert_validation, winrm_ca_trust_path

Every command below is a constant string: nothing from the user or the target is interpolated.
Same check contract as the other engines: fn(target, th) -> (status, value, detail).
"""
from __future__ import annotations

import io
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .engine import level as _level, run_catalogue

Result = Tuple[str, Any, Dict[str, Any]]
TIMEOUT = 10

LINUX = {
    "uptime": "cat /proc/uptime",
    "loadavg": "cat /proc/loadavg",
    "nproc": "nproc",
    "meminfo": "cat /proc/meminfo",
    "df": "df -P -k",
    "stat": "head -n 1 /proc/stat; sleep 1; head -n 1 /proc/stat",
    "failed": "if command -v systemctl >/dev/null 2>&1; then systemctl --failed --no-legend --plain; else echo __NO_SYSTEMD__; fi",
}
WINDOWS = {
    "cpu": "(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average",
    "os": ("$o = Get-CimInstance Win32_OperatingSystem; [pscustomobject]@{free=$o.FreePhysicalMemory; "
           "total=$o.TotalVisibleMemorySize; uptime_h=[math]::Round(((Get-Date) - $o.LastBootUpTime).TotalHours, 2)} "
           "| ConvertTo-Json -Compress"),
    "disk": ("@(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,Size,FreeSpace) "
             "| ConvertTo-Json -Compress"),
    "services": ("@(Get-Service | Where-Object { $_.StartType -eq 'Automatic' -and $_.Status -eq 'Stopped' } "
                 "| Select-Object Name,DisplayName) | ConvertTo-Json -Compress"),
}
# Pseudo / image filesystems that are always "full" or not real disks (snap squashfs loops sit at 100 %).
_SKIP_FS = {"tmpfs", "devtmpfs", "overlay", "udev", "none", "shm", "squashfs", "efivarfs"}
# Automatic services that are routinely stopped by design (delayed / trigger start, updaters).
_SVC_NOISE = {s.lower() for s in (
    "gupdate", "gupdatem", "sppsvc", "RemoteRegistry", "edgeupdate", "edgeupdatem", "MapsBroker", "CDPSvc",
    "tiledatamodelsvc", "WbioSrvc", "ShellHWDetection", "sedsvc", "TrustedInstaller", "UsoSvc", "wuauserv",
    "BITS", "GoogleUpdaterService", "GoogleUpdaterInternalService", "OneSyncSvc", "WpnUserService")}


class _Ssh:
    os = "linux"

    def __init__(self, creds: Dict[str, Any]):
        import paramiko
        host, user = creds.get("ssh_host"), creds.get("ssh_username")
        password, pkey_pem = creds.get("ssh_password"), creds.get("ssh_private_key")
        if not host or not user or not (password or pkey_pem):
            raise RuntimeError("SSH login needs ssh_host, ssh_username and ssh_password or ssh_private_key")
        from .netguard import check_host
        check_host(host, allow_private=True)
        c = paramiko.SSHClient()
        try:    # same trust model as compliance_plugins/runners/ssh_runner.py
            c.load_system_host_keys()
        except Exception:  # noqa: BLE001
            pass
        if creds.get("ssh_known_hosts"):
            try:
                c.get_host_keys().load(io.StringIO(creds["ssh_known_hosts"]))  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                pass
        accept = str(creds.get("ssh_accept_unknown_hosts") or "").lower() in ("1", "true", "yes")
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy() if accept else paramiko.RejectPolicy())
        kw: Dict[str, Any] = dict(hostname=host, port=int(creds.get("ssh_port") or 22), username=user,
                                  timeout=TIMEOUT, banner_timeout=TIMEOUT, auth_timeout=TIMEOUT,
                                  look_for_keys=False, allow_agent=False)
        if pkey_pem:
            try:
                kw["pkey"] = paramiko.RSAKey.from_private_key(io.StringIO(pkey_pem))
            except paramiko.SSHException:
                kw["pkey"] = paramiko.Ed25519Key.from_private_key(io.StringIO(pkey_pem))
        else:
            kw["password"] = password
        c.connect(**kw)
        self._c = c

    def run(self, cmd: str) -> str:
        _, out, _ = self._c.exec_command(cmd, timeout=TIMEOUT)
        return out.read().decode("utf-8", "replace")

    def close(self) -> None:
        self._c.close()


class _WinRm:
    os = "windows"

    def __init__(self, creds: Dict[str, Any]):
        import winrm
        endpoint, user, password = creds.get("winrm_endpoint"), creds.get("winrm_username"), creds.get("winrm_password")
        if not endpoint or not user or not password:
            raise RuntimeError("WinRM login needs winrm_endpoint, winrm_username and winrm_password")
        from .netguard import check_host
        check_host(urlsplit(endpoint).hostname or "", allow_private=True)
        self._s = winrm.Session(endpoint, auth=(user, password),     # as compliance_plugins/runners/winrm_runner.py
                                transport=(creds.get("winrm_transport") or "ntlm").lower(),
                                server_cert_validation=(creds.get("winrm_server_cert_validation") or "validate").lower(),
                                ca_trust_path=creds.get("winrm_ca_trust_path"),
                                read_timeout_sec=TIMEOUT + 5, operation_timeout_sec=TIMEOUT)

    def run(self, cmd: str) -> str:
        r = self._s.run_ps(cmd)
        return (r.std_out or b"").decode("utf-8", "replace")

    def close(self) -> None:
        pass


def connect(creds: Dict[str, Any]):
    return _WinRm(creds) if creds.get("winrm_endpoint") else _Ssh(creds)


def _out(c, name: str) -> str:
    """Run each fixed command once per health run, whichever checks need it."""
    cache = c.__dict__.setdefault("_cache", {})
    if name not in cache:
        cache[name] = c.run((WINDOWS if c.os == "windows" else LINUX)[name])
    return cache[name]


def _json(c, name: str) -> Any:
    text = _out(c, name).strip()
    return json.loads(text) if text else None


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ── Linux parsers (pure, tested on captured output) ──────────────────────────
def parse_meminfo(text: str) -> Dict[str, int]:
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\w+):\s+(\d+)", text, re.M)}


def parse_df(text: str) -> List[Dict[str, Any]]:
    vols = []
    for line in text.splitlines()[1:]:
        p = line.split()
        if len(p) < 6 or not p[2].isdigit() or not p[3].isdigit():
            continue
        if p[0] in _SKIP_FS or p[0].startswith("/dev/loop"):
            continue
        used, avail = int(p[2]), int(p[3])
        if used + avail:
            vols.append({"mount": " ".join(p[5:]), "device": p[0], "size_gb": round(int(p[1]) / 1048576, 1),
                         "used_pct": round(100.0 * used / (used + avail), 1)})
    return vols


def parse_cpu(text: str) -> Optional[float]:
    rows = [[int(x) for x in ln.split()[1:]] for ln in text.splitlines() if ln.startswith("cpu ")]
    if len(rows) < 2:
        return None
    d = [b - a for a, b in zip(rows[0], rows[1])]
    total, idle = sum(d[:8]), d[3] + (d[4] if len(d) > 4 else 0)   # user..steal; idle + iowait
    return round(100.0 * (total - idle) / total, 1) if total > 0 else None


def parse_failed(text: str) -> Optional[List[str]]:
    if "__NO_SYSTEMD__" in text:
        return None
    return [ln.replace("●", "").split()[0] for ln in text.splitlines() if ln.strip()]


def _disk_list(c) -> List[Dict[str, Any]]:
    if c.os == "linux":
        return parse_df(_out(c, "df"))
    raw = _json(c, "disk") or []
    vols = []
    for d in raw if isinstance(raw, list) else [raw]:
        size, free = _num(d.get("Size")), _num(d.get("FreeSpace"))
        if size:
            vols.append({"mount": d.get("DeviceID"), "size_gb": round(size / 1024 ** 3, 1),
                         "used_pct": round(100.0 * (size - (free or 0)) / size, 1)})
    return vols


# ── checks ───────────────────────────────────────────────────────────────────
def availability(c, th) -> Result:
    if c.os == "linux":
        parts = _out(c, "uptime").split()
        hours = round(float(parts[0]) / 3600, 1) if parts else None
    else:
        hours = _num((_json(c, "os") or {}).get("uptime_h"))
    if hours is None:
        return "warn", None, {"note": "host answered but did not report its uptime"}
    recent = hours < th["restart_hours"]
    return ("warn" if recent else "ok"), hours, {"note": "restarted recently" if recent else ""}


def cpu(c, th) -> Result:
    pct = parse_cpu(_out(c, "stat")) if c.os == "linux" else _num(_out(c, "cpu").strip())
    if pct is None:
        return "n_a", None, {"note": "CPU usage could not be read"}
    return _level(pct, th), round(pct, 1), {}


def memory(c, th) -> Result:
    if c.os == "linux":
        m = parse_meminfo(_out(c, "meminfo"))
        total = m.get("MemTotal")
        avail = m.get("MemAvailable", m.get("MemFree", 0) + m.get("Buffers", 0) + m.get("Cached", 0))
    else:
        o = _json(c, "os") or {}
        total, avail = _num(o.get("total")), _num(o.get("free"))
    if not total:
        return "n_a", None, {"note": "memory totals could not be read"}
    pct = round(100.0 * (total - (avail or 0)) / total, 1)
    return _level(pct, th), pct, {"total_gb": round(total / 1048576, 1), "available_gb": round((avail or 0) / 1048576, 1)}


def disk(c, th) -> Result:
    vols = sorted(_disk_list(c), key=lambda v: -v["used_pct"])
    if not vols:
        return "n_a", None, {"note": "no local fixed disks reported"}
    worst = vols[0]["used_pct"]
    return _level(worst, th), worst, {"worst": vols[0]["mount"], "volumes": vols[:50]}


def load(c, th) -> Result:
    if c.os != "linux":
        return "n_a", None, {"note": "load average is a Linux metric (see cpu on Windows)"}
    load1, cores = float(_out(c, "loadavg").split()[0]), int(_out(c, "nproc").strip() or 1)
    per_core = round(load1 / max(cores, 1), 2)
    return _level(per_core, th), per_core, {"load1": load1, "cores": cores}


def services(c, th) -> Result:
    if c.os == "linux":
        names = parse_failed(_out(c, "failed"))
        if names is None:
            return "n_a", None, {"note": "no systemd on this host"}
    else:
        raw = _json(c, "services") or []
        names = [s.get("Name") for s in (raw if isinstance(raw, list) else [raw])
                 if re.sub(r"_[0-9a-f]{4,}$", "", str(s.get("Name") or ""), flags=re.I).lower() not in _SVC_NOISE]
    return _level(len(names), th), len(names), {"services": names[:100]}


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "availability": ("Host up (uptime)", "hours up", availability, {"restart_hours": 1}),
    "cpu":          ("CPU usage", "%", cpu, {"warn": 80, "crit": 95}),
    "memory":       ("Memory used", "%", memory, {"warn": 85, "crit": 95}),
    "disk":         ("Disk used, worst volume", "% used", disk, {"warn": 85, "crit": 95}),
    "load":         ("Load per CPU core (1 min)", "load / core", load, {"warn": 1.5, "crit": 3}),
    "services":     ("Failed / stopped automatic services", "services", services, {"warn": 1, "crit": 5}),
}


def run_checks(target, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides)
