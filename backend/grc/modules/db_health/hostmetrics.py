"""Host CPU / memory for database engines that do not expose them over SQL (PostgreSQL, MySQL, Oracle ...).

Two sources, tried in order:
1. A saved host login (Linux SSH / Windows WinRM) in the same workspace whose host matches the database host:
   the same read-only, fixed commands as the host health checks (os_checks).
2. The CAIVA server itself, when the database host is loopback (database on the CAIVA machine) and the operator
   allowed it with DB_HEALTH_LOCAL_HOST_METRICS=1. Off by default: on a shared server any workspace could
   otherwise read the CAIVA host's load.
Returns {"gauges": {...}, "counters": {...}, "source": str} or None. Never raises.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

HOST_ITYPES = ("linux_ssh", "windows_winrm")
_LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
FAIL_BACKOFF_S = 120
_FAILED: Dict[int, float] = {}          # host login id -> monotonic time of the last failure (per process)


def local_allowed() -> bool:
    return os.environ.get("DB_HEALTH_LOCAL_HOST_METRICS", "").strip().lower() in ("1", "true", "yes")


def _local() -> Optional[Dict[str, Any]]:
    """CAIVA host CPU as cumulative idle/total counters (rate taken between samples) and memory now. Stdlib only."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            idle, kern, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
                return None
            ft = (lambda f: (f.dwHighDateTime << 32) | f.dwLowDateTime)

            class MEM(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEM()
            m.dwLength = ctypes.sizeof(MEM)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            total_mb, used_mb = m.ullTotalPhys / 1048576, (m.ullTotalPhys - m.ullAvailPhys) / 1048576
            # kernel time includes idle time
            counters = {"cpu_idle": float(ft(idle)), "cpu_total": float(ft(kern) + ft(user))}
        elif os.path.exists("/proc/stat"):
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:]]
            counters = {"cpu_idle": float(v[3] + (v[4] if len(v) > 4 else 0)), "cpu_total": float(sum(v[:8]))}
            with open("/proc/meminfo") as f:
                mi = {ln.split(":")[0]: int(ln.split()[1]) for ln in f if ln.split()[1:2] and ln.split()[1].isdigit()}
            total_mb = mi.get("MemTotal", 0) / 1024
            used_mb = total_mb - mi.get("MemAvailable", mi.get("MemFree", 0)) / 1024
        else:
            return None
        return {"gauges": {"mem_total_mb": round(total_mb, 1), "mem_used_mb": round(used_mb, 1)},
                "counters": counters, "source": "this server (database runs on the CAIVA host)"}
    except Exception:  # noqa: BLE001
        logger.exception("local host metrics failed")
        return None


def _host_login(db, conn, host: str):
    """The active host login in the same workspace whose target is this host (exact name / IP match)."""
    from grc.models import IntegrationConnection as C
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from .service import target_host
    for h in (db.query(C).filter(C.tenant_id == conn.tenant_id, C.integration_type.in_(HOST_ITYPES),
                                 C.is_active.is_(True)).order_by(C.id).all()):
        try:
            creds = resolve_credentials_for_connection(h)
        except Exception:  # noqa: BLE001
            continue
        if str(target_host(h, creds) or "").strip().lower() == host:
            return h, creds
    return None


def _remote(db, conn, host: str) -> Optional[Dict[str, Any]]:
    from . import os_checks
    from .service import guard
    found = _host_login(db, conn, host)
    if not found:
        return None
    h, creds = found
    if time.monotonic() - _FAILED.get(h.id, -1e9) < FAIL_BACKOFF_S:
        return None
    c = None
    try:
        guard(h, creds)                                   # same SSRF guard as the host health checks
        c = os_checks.connect(creds)
        _, cpu, _ = os_checks.cpu(c, {"warn": 101, "crit": 101})
        _, mem_pct, det = os_checks.memory(c, {"warn": 101, "crit": 101})
        g: Dict[str, Any] = {}
        if cpu is not None:
            g["cpu_host"] = cpu
        if mem_pct is not None:
            total = (det or {}).get("total_gb")
            g["mem_used_pct"] = mem_pct
            if total:
                g["mem_total_mb"] = round(total * 1024, 1)
                g["mem_used_mb"] = round(total * 1024 * mem_pct / 100, 1)
        _FAILED.pop(h.id, None)
        return {"gauges": g, "counters": {}, "source": f"host login '{h.connection_name}'"} if g else None
    except Exception:  # noqa: BLE001 - host metrics are optional; the database sample still counts
        _FAILED[h.id] = time.monotonic()
        logger.warning("host metrics via host login %s failed for connection %s", h.id, conn.id)
        return None
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


def collect(db, conn, creds: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from .service import target_host
    host = str(target_host(conn, creds) or "").strip().lower()
    if not host:
        return None
    try:
        out = _remote(db, conn, host)
    except Exception:  # noqa: BLE001
        out = None
    # a Unix-socket host ("/var/run/postgresql") is this server too
    if out is None and (host in _LOOPBACK or host.startswith("/")) and local_allowed():
        out = _local()
    return out
