"""Endpoint availability checks (Cicada style). Standard library only. Every probe is read-only.

Kinds (endpoint_kind) and their credentials_extra_json keys (endpoint_host / endpoint_port / timeout for all):
  http | https  endpoint_url, endpoint_expect_status
  tcp           TCP connect
  ping          ICMP echo via the system ping
  ftp           port 21: connect + welcome banner; anonymous login only if endpoint_ftp_login is true (never uploads)
  modbus        port 502: Modbus TCP function 3 (read holding registers) only, never a write function;
                endpoint_modbus_unit (1), endpoint_modbus_address (0), endpoint_modbus_count (10, max 125)
  ipmi          port 623: `ipmitool -I lanplus ... sdr elist` (sensor list only, never chassis / power);
                endpoint_ipmi_user, endpoint_ipmi_pass (secret; handed over in the IPMI_PASSWORD env, not argv)
  zabbix        port 10050: Zabbix agent passive checks; endpoint_zabbix_keys (list) defaults to DEFAULT_ZABBIX_KEYS
  munin         port 4949: munin-node list / fetch cpu, load, memory, df
  checkmk       port 6556: Check_MK agent dump (<<<df>>>, <<<mem>>>, <<<cpu>>>, <<<uptime>>>)

connect() never raises: being unreachable is itself the `reachable` result. No settings() for endpoints.
The agent kinds (zabbix, munin, checkmk) and ipmi also grade `agent_metrics`.
"""
from __future__ import annotations

import ftplib
import os
import platform
import random
import re
import shutil
import socket
import ssl
import struct
import subprocess
import time
import zlib
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .engine import level as _level, level_low as _level_low, run_catalogue

Result = Tuple[str, Any, Dict[str, Any]]


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect is a new outbound request: same scheme + address rules as the configured URL.
        from .netguard import check_host
        u = urlsplit(newurl)
        if u.scheme not in ("http", "https"):
            raise urllib.error.URLError(f"redirect to a non-http(s) URL blocked: {u.scheme}")
        check_host(u.hostname or "", allow_private=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Endpoint:
    def __init__(self, creds: Dict[str, Any]):
        self.kind = (creds.get("endpoint_kind") or "http").lower()
        self.host = creds.get("endpoint_host") or ""
        self.port = creds.get("endpoint_port") or _DEFAULT_PORT.get(self.kind)
        self.creds = creds
        self.metrics: Optional[Dict[str, Any]] = None   # parsed agent / sensor values for agent_metrics
        self.timeout = float(creds.get("timeout") or 5)
        self.url = creds.get("endpoint_url") or (
            f"http://{self.host}" + (f":{self.port}" if self.port else "") + "/" if self.host else "")
        self.expect = _expect(creds.get("endpoint_expect_status"))
        self._probe: Optional[Result] = None
        self.ms: Optional[float] = None

    def close(self) -> None:
        pass

    def probe(self) -> Result:
        if self._probe is None:
            from .netguard import BlockedAddress, check_host
            try:   # never probe CAIVA's own host or cloud metadata (SSRF); private networks are the point
                check_host(urlsplit(self.url).hostname if self.kind in ("http", "https") else self.host, allow_private=True)
                self._probe = _PROBES.get(self.kind, _unknown)(self)
            except BlockedAddress as exc:
                self._probe = ("crit", None, {"note": f"blocked: {exc}"[:300]})
        return self._probe


def connect(creds: Dict[str, Any]) -> Endpoint:
    return Endpoint(creds)


def _expect(v) -> Optional[set]:
    """None = any 200..399; otherwise an int, a list or a "200,204" string of accepted codes."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return {int(v)}
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s]+", v) if x]
    return {int(x) for x in v}


def _unknown(e: Endpoint) -> Result:
    return "crit", None, {"note": f"unknown endpoint kind {e.kind!r} "
                                  "(use http, tcp, ping, ftp, modbus, ipmi, zabbix, munin or checkmk)"}


def _http(e: Endpoint) -> Result:
    parts = urlsplit(e.url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "crit", None, {"url": e.url, "note": "only http:// and https:// URLs are allowed"}
    opener = urllib.request.build_opener(_Redirects())
    req = urllib.request.Request(e.url, method="GET", headers={"User-Agent": "CAIVA-health-check"})
    start = time.perf_counter()
    try:
        with opener.open(req, timeout=e.timeout) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
        if 300 <= code < 400:
            return "crit", code, {"url": e.url, "status_code": code, "note": "too many redirects"}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return "crit", None, {"url": e.url, "note": f"unreachable: {getattr(exc, 'reason', exc)}"[:300]}
    e.ms = round((time.perf_counter() - start) * 1000, 1)
    ok = code in e.expect if e.expect else 200 <= code < 400
    return ("ok" if ok else "crit"), code, {"url": e.url, "status_code": code,
                                            "note": "" if ok else "unexpected status code"}


def _tcp(e: Endpoint) -> Result:
    if not e.host or not e.port:
        return "crit", None, {"note": "host and port are required for a TCP check"}
    start = time.perf_counter()
    try:
        socket.create_connection((e.host, int(e.port)), timeout=e.timeout).close()
    except OSError as exc:
        return "crit", None, {"host": e.host, "port": e.port, "note": f"unreachable: {exc}"[:300]}
    e.ms = round((time.perf_counter() - start) * 1000, 1)
    return "ok", True, {"host": e.host, "port": e.port}


def _ping(e: Endpoint) -> Result:
    if not e.host or e.host.startswith("-"):   # a leading dash would be read as a ping option
        return "crit", None, {"note": "a valid host is required for a ping check"}
    binary = shutil.which("ping")
    if not binary:
        return "n_a", None, {"note": "ping is not installed on the CAIVA server"}
    args = ["-n", "1", "-w", "2000"] if platform.system() == "Windows" else ["-c", "1", "-W", "2"]
    start = time.perf_counter()
    try:
        out = subprocess.run([binary, *args, e.host], capture_output=True, text=True, timeout=e.timeout + 3)
    except subprocess.TimeoutExpired:
        return "crit", None, {"host": e.host, "note": "ping timed out"}
    if out.returncode != 0:
        return "crit", None, {"host": e.host, "note": "no reply"}
    m = re.search(r"time[=<]\s*([\d.]+)\s*ms", out.stdout or "")
    e.ms = float(m.group(1)) if m else round((time.perf_counter() - start) * 1000, 1)
    return "ok", True, {"host": e.host}


_DEFAULT_PORT = {"ftp": 21, "modbus": 502, "ipmi": 623, "zabbix": 10050, "munin": 4949, "checkmk": 6556}
_MAX_READ = 8 << 20          # cap any agent reply at 8 MB


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _open(e: Endpoint) -> socket.socket:
    start = time.perf_counter()
    s = socket.create_connection((e.host, int(e.port)), timeout=e.timeout)
    e.ms = round((time.perf_counter() - start) * 1000, 1)
    return s


def _read_all(s: socket.socket, budget: float = 30.0) -> bytes:
    buf = b""
    deadline = time.monotonic() + budget        # a trickling agent cannot hold the scheduler tick
    while len(buf) < _MAX_READ:
        if time.monotonic() > deadline:
            raise TimeoutError("agent reply took too long")
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    return buf


def _recv_n(s: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise EOFError("connection closed mid-reply")
        buf += chunk
    return buf


def _bad_host(e: Endpoint) -> Optional[Result]:
    if not e.host or e.host.startswith("-"):     # a leading dash would be read as an option (ipmitool)
        return "crit", None, {"note": f"a valid host is required for a {e.kind} check"}
    return None


def _guarded(fn: Callable[[Endpoint], Result]) -> Callable[[Endpoint], Result]:
    """Shared host validation + 'unreachable' mapping for the socket probes."""
    def probe(e: Endpoint) -> Result:
        bad = _bad_host(e)
        if bad:
            return bad
        try:
            return fn(e)
        except (OSError, EOFError, ftplib.Error, ValueError, IndexError, struct.error, zlib.error) as exc:
            return "crit", None, {"host": e.host, "port": e.port, "note": f"unreachable: {exc}"[:300]}
    return probe


@_guarded
def _ftp(e: Endpoint) -> Result:
    ftp = ftplib.FTP()
    start = time.perf_counter()
    banner = ftp.connect(e.host, int(e.port), timeout=e.timeout)
    e.ms = round((time.perf_counter() - start) * 1000, 1)
    detail: Dict[str, Any] = {"host": e.host, "port": e.port, "banner": banner[:200]}
    status = "ok"
    try:
        if str(e.creds.get("endpoint_ftp_login") or "").lower() in ("1", "true", "yes"):
            try:
                detail["anonymous_login"] = ftp.login()[:200]      # anonymous only; never STOR / DELE
            except ftplib.error_perm as exc:
                status, detail["note"] = "warn", f"anonymous login refused: {exc}"[:300]
    finally:
        try:
            ftp.quit()
        except (OSError, ftplib.Error, EOFError):
            ftp.close()
    return status, True, detail


@_guarded
def _modbus(e: Endpoint) -> Result:
    unit = int(e.creds.get("endpoint_modbus_unit") or 1)
    addr = int(e.creds.get("endpoint_modbus_address") or 0)
    count = max(1, min(125, int(e.creds.get("endpoint_modbus_count") or 10)))
    tid = random.randint(1, 0xFFFF)
    pdu = struct.pack(">BHH", 3, addr, count)                     # function 3 ONLY: read holding registers
    with _open(e) as s:
        s.sendall(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)
        rtid, proto, length, _unit = struct.unpack(">HHHB", _recv_n(s, 7))
        body = _recv_n(s, length - 1)
    detail: Dict[str, Any] = {"host": e.host, "port": e.port, "unit": unit, "address": addr}
    if rtid != tid or proto != 0:
        return "crit", None, {**detail, "note": "reply is not Modbus TCP"}
    if body[0] == 0x83:
        return "warn", True, {**detail, "note": f"device answered with Modbus exception {body[1]}"}
    regs = list(struct.unpack(f">{body[1] // 2}H", body[2:2 + body[1]]))
    return "ok", True, {**detail, "registers": regs}


def parse_sdr(text: str) -> List[Dict[str, str]]:
    """`ipmitool sdr elist` lines: name | id | status | entity | reading."""
    rows = []
    for line in text.splitlines():
        p = [x.strip() for x in line.split("|")]
        if len(p) >= 3 and p[0]:
            rows.append({"name": p[0], "status": p[2].lower(), "reading": p[4] if len(p) > 4 else ""})
    return rows


def _ipmi(e: Endpoint) -> Result:
    bad = _bad_host(e)
    if bad:
        return bad
    binary = shutil.which("ipmitool")
    if not binary:
        return "n_a", None, {"note": "ipmitool is not installed on the CAIVA server"}
    user = str(e.creds.get("endpoint_ipmi_user") or "")
    if user.startswith("-"):
        return "crit", None, {"note": "invalid IPMI user"}
    # Sensor read only (sdr elist). -E reads the password from IPMI_PASSWORD, so it never shows in the process list.
    args = [binary, "-I", "lanplus", "-H", e.host, "-p", str(int(e.port)), "-U", user, "-E", "sdr", "elist"]
    env = {**os.environ, "IPMI_PASSWORD": str(e.creds.get("endpoint_ipmi_pass") or "")}
    start = time.perf_counter()
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=e.timeout + 20, env=env)
    except subprocess.TimeoutExpired:
        return "crit", None, {"host": e.host, "note": "ipmitool timed out"}
    if out.returncode != 0:
        return "crit", None, {"host": e.host, "note": f"ipmitool failed: {(out.stderr or '').strip()}"[:300]}
    e.ms = round((time.perf_counter() - start) * 1000, 1)
    e.metrics = {"sensors": parse_sdr(out.stdout)}
    return "ok", True, {"host": e.host, "sensors": len(e.metrics["sensors"])}


DEFAULT_ZABBIX_KEYS = ["agent.ping", "system.cpu.load[all,avg1]", "system.cpu.num",
                       "vm.memory.size[pavailable]", "vfs.fs.size[/,pused]"]


# Read-only item keys only: system.run / vfs.file.* / web.page.* would run commands or read files on the host.
_ZABBIX_OK = re.compile(r"^(agent\.(ping|version|hostname)|system\.(cpu\.[\w.]+|uptime|hostname|swap\.[\w.]+)|"
                        r"vm\.memory\.[\w.]+|vfs\.fs\.[\w.]+|net\.if\.[\w.]+|proc\.num)(\[[^\]|`$;&<>\n]*\])?$")


def zabbix_keys(keys) -> List[str]:
    """Normalise the configured key list; ValueError for anything outside the read-only allow list."""
    if isinstance(keys, str):
        keys = re.split(r"[\n;]+", keys)
    keys = [str(k).strip() for k in keys or [] if k and str(k).strip()][:50]
    bad = [k for k in keys if not _ZABBIX_OK.match(k)]
    if bad:
        raise ValueError(f"Zabbix key not allowed (read-only keys only: agent.*, system.cpu.*, vm.memory.*, "
                         f"vfs.fs.*, net.if.*): {bad[0][:80]}")
    return keys


def zabbix_get(e: Endpoint, key: str) -> Optional[str]:
    """One passive check: b'ZBXD\\x01' + 8-byte little-endian length + key; the reply has the same header."""
    data = key.encode()
    with _open(e) as s:
        s.sendall(b"ZBXD\x01" + struct.pack("<Q", len(data)) + data)
        raw = _read_all(s)
    if raw[:4] == b"ZBXD":
        flags = raw[4]
        if flags & 0x04:                                          # large packet: 8-byte sizes
            n, body = struct.unpack("<Q", raw[5:13])[0], raw[21:]
        else:
            n, body = struct.unpack("<I", raw[5:9])[0], raw[13:]
        body = zlib.decompressobj().decompress(body, 1 << 20) if flags & 0x02 else body[:n]   # bounded: no zip bomb
    else:
        body = raw                                                # very old agents answer bare text
    text = body.decode("utf-8", "replace")
    return None if text.startswith("ZBX_NOTSUPPORTED") else text.strip()


@_guarded
def _zabbix(e: Endpoint) -> Result:
    keys = zabbix_keys(e.creds.get("endpoint_zabbix_keys") or DEFAULT_ZABBIX_KEYS)
    values = {k: zabbix_get(e, k) for k in keys}
    ping = values["agent.ping"] if "agent.ping" in values else zabbix_get(e, "agent.ping")
    load1, cores = _num(values.get("system.cpu.load[all,avg1]")), _num(values.get("system.cpu.num"))
    e.metrics = {"disk_pct": _num(values.get("vfs.fs.size[/,pused]")),
                 "mem_avail_pct": _num(values.get("vm.memory.size[pavailable]")),
                 "load_per_core": round(load1 / cores, 2) if load1 is not None and cores else None}
    detail = {"host": e.host, "port": e.port, "values": values}
    if ping != "1":
        return "crit", None, {**detail, "note": f"agent.ping returned {ping!r}"}
    return "ok", True, detail


def _munin_block(f, s: socket.socket, cmd: str) -> List[str]:
    s.sendall(cmd.encode() + b"\n")
    lines = []
    while True:
        if len(lines) >= 5000:
            raise ValueError("munin-node reply too long")
        ln = f.readline(65536)
        if not ln:
            raise EOFError("munin-node closed the connection")
        ln = ln.decode("utf-8", "replace").rstrip("\r\n")
        if ln == ".":
            return lines
        lines.append(ln)


def _munin_values(lines: List[str]) -> Dict[str, float]:
    out = {}
    for ln in lines:
        m = re.match(r"^(\S+)\.value\s+(\S+)", ln)
        if m and _num(m.group(2)) is not None:
            out[m.group(1)] = float(m.group(2))
    return out


@_guarded
def _munin(e: Endpoint) -> Result:
    with _open(e) as s:
        f = s.makefile("rb")
        banner = f.readline().decode("utf-8", "replace").strip()
        if not banner.startswith("# munin node"):
            return "crit", None, {"host": e.host, "port": e.port, "note": f"not a munin-node banner: {banner[:100]!r}"}
        s.sendall(b"list\n")
        plugins = f.readline().decode("utf-8", "replace").split()
        got = {p: _munin_values(_munin_block(f, s, f"fetch {p}")) for p in ("cpu", "load", "memory", "df") if p in plugins}
        cores = None
        if "cpu" in plugins:      # the cpu plugin graphs up to 100 % x cores: --upper-limit N00
            m = re.search(r"--upper-limit\s+(\d+)", "\n".join(_munin_block(f, s, "config cpu")))
            cores = int(m.group(1)) // 100 if m else None
        s.sendall(b"quit\n")
    mem = got.get("memory") or {}
    total = sum(mem.get(k, 0) for k in ("apps", "page_tables", "swap_cache", "slab", "cached", "buffers", "free"))
    load1 = (got.get("load") or {}).get("load")
    e.metrics = {"disk_pct": max((got.get("df") or {}).values(), default=None),
                 "mem_avail_pct": round(100.0 * sum(mem.get(k, 0) for k in ("free", "buffers", "cached")) / total, 1)
                 if total else None,
                 "load_per_core": round(load1 / cores, 2) if load1 is not None and cores else None}
    return "ok", True, {"host": e.host, "port": e.port, "plugins": got, "cores": cores}


def parse_checkmk(text: str) -> Dict[str, Any]:
    """Check_MK agent dump -> disk_pct (worst volume), mem_avail_pct, load_per_core, uptime_h, volumes."""
    sec: Dict[str, List[str]] = {}
    cur = None
    for ln in text.splitlines():
        m = re.match(r"^<<<([^:>]+)[^>]*>>>", ln)
        if m:
            cur = m.group(1)
            sec.setdefault(cur, [])
        elif cur:
            sec[cur].append(ln)
    out: Dict[str, Any] = {"disk_pct": None, "mem_avail_pct": None, "load_per_core": None, "uptime_h": None, "volumes": []}
    inodes = False
    for ln in sec.get("df", []) + sec.get("df_v2", []):
        if ln.startswith("[df_inodes_"):
            inodes = ln.startswith("[df_inodes_start]")
            continue
        p = ln.split()           # device fstype size used avail use% mount
        if inodes or len(p) < 7 or not p[5].endswith("%") or p[1] in ("tmpfs", "devtmpfs", "overlay", "squashfs"):
            continue
        out["volumes"].append({"mount": " ".join(p[6:]), "used_pct": float(p[5].rstrip("%"))})
    if out["volumes"]:
        out["disk_pct"] = max(v["used_pct"] for v in out["volumes"])
    mem = {}
    for ln in sec.get("mem", []):
        m = re.match(r"^(\w+):\s+(\d+)", ln)
        if m:
            mem[m.group(1)] = int(m.group(2))
    if mem.get("MemTotal") and "MemAvailable" in mem:
        out["mem_avail_pct"] = round(100.0 * mem["MemAvailable"] / mem["MemTotal"], 1)
    cpu = (sec.get("cpu") or [""])[0].split()   # load1 load5 load15 running/total lastpid ncpu
    if len(cpu) >= 6 and _num(cpu[0]) is not None and _num(cpu[5]):
        out["load_per_core"] = round(float(cpu[0]) / float(cpu[5]), 2)
    up = (sec.get("uptime") or [""])[0].split()
    if up and _num(up[0]) is not None:
        out["uptime_h"] = round(float(up[0]) / 3600, 1)
    return out


@_guarded
def _checkmk(e: Endpoint) -> Result:
    with _open(e) as s:
        text = _read_all(s).decode("utf-8", "replace")
    if "<<<check_mk>>>" not in text:
        return "warn", True, {"host": e.host, "port": e.port,
                              "note": "port open but no Check_MK agent dump (the agent may require TLS registration)"}
    e.metrics = parse_checkmk(text)
    return "ok", True, {"host": e.host, "port": e.port, "uptime_h": e.metrics["uptime_h"], "volumes": e.metrics["volumes"][:50]}


_PROBES: Dict[str, Callable[[Endpoint], Result]] = {
    "http": _http, "https": _http, "tcp": _tcp, "ping": _ping,
    "ftp": _ftp, "modbus": _modbus, "ipmi": _ipmi, "zabbix": _zabbix, "munin": _munin, "checkmk": _checkmk}
_AGENT_KINDS = ("zabbix", "munin", "checkmk", "ipmi")


def reachable(e: Endpoint, th) -> Result:
    return e.probe()


def response_time(e: Endpoint, th) -> Result:
    status, _, _ = e.probe()
    if status != "ok" or e.ms is None:
        return "n_a", None, {"note": "endpoint not reachable"}
    return _level(e.ms, th), e.ms, {}


def tls_expiry(e: Endpoint, th) -> Result:
    parts = urlsplit(e.url) if e.kind in ("http", "https") else None
    if not parts or parts.scheme != "https" or not parts.hostname:
        return "n_a", None, {"note": "not a TLS endpoint"}
    host, port = parts.hostname, parts.port or 443
    try:
        from .netguard import check_host
        ip = str(check_host(host, allow_private=True)[0])          # connect to the checked address
        with socket.create_connection((ip, port), timeout=e.timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as s:
                cert = s.getpeercert()
    except ssl.SSLCertVerificationError as exc:      # (also a ValueError: must come first)
        return "crit", None, {"note": f"certificate failed verification: {exc.verify_message or exc}"[:300]}
    except (ssl.SSLError, OSError) as exc:
        return "n_a", None, {"note": f"TLS handshake failed: {exc}"[:300]}
    except ValueError as exc:                        # BlockedAddress
        return "n_a", None, {"note": f"blocked: {exc}"[:300]}
    expires = ssl.cert_time_to_seconds(cert["notAfter"])
    days = int((expires - time.time()) // 86400)
    subject = ", ".join(f"{k}={v}" for rdn in cert.get("subject", ()) for k, v in rdn)
    return _level_low(days, th), days, {"not_after": cert["notAfter"], "subject": subject}


def agent_metrics(e: Endpoint, th) -> Result:
    """Disk / memory / load from a monitoring agent, or IPMI sensor states. Value = metrics out of range."""
    if e.kind not in _AGENT_KINDS:
        return "n_a", None, {"note": "only for zabbix, munin, checkmk and ipmi endpoints"}
    status, _, _ = e.probe()
    if status == "crit" or not e.metrics:
        return "n_a", None, {"note": "agent not reachable or sent no metrics"}
    m, rows = e.metrics, []
    if e.kind == "ipmi":       # ipmitool status column: cr / nr = critical / non-recoverable, nc = non-critical
        for s in m["sensors"]:
            st = "crit" if s["status"] in ("cr", "nr") else "warn" if s["status"] == "nc" else None
            if st:
                rows.append({"metric": s["name"], "value": s["reading"], "status": st})
    else:
        for key, w, c, low in (("disk_pct", "disk_warn", "disk_crit", False),
                               ("mem_avail_pct", "mem_avail_warn", "mem_avail_crit", True),
                               ("load_per_core", "load_warn", "load_crit", False)):
            if m.get(key) is not None:
                lim = {"warn": th[w], "crit": th[c]}
                rows.append({"metric": key, "value": m[key], "status": (_level_low if low else _level)(m[key], lim)})
        if not rows:
            return "n_a", None, {"note": "agent answered but reported none of disk / memory / load"}
    bad = [r for r in rows if r["status"] != "ok"]
    worst = "crit" if any(r["status"] == "crit" for r in bad) else "warn" if bad else "ok"
    extra = {"sensors": len(m["sensors"])} if e.kind == "ipmi" else {}
    return worst, len(bad), {"metrics": rows[:100], **extra}


CHECKS: Dict[str, Tuple[str, str, Callable, Dict[str, float]]] = {
    "reachable":     ("Endpoint reachable", "status", reachable, {}),
    "response_time": ("Response time", "ms", response_time, {"warn": 1000, "crit": 5000}),
    "tls_expiry":    ("TLS certificate expiry", "days left", tls_expiry, {"warn": 30, "crit": 7}),
    "agent_metrics": ("Agent metrics (disk / memory / load / sensors)", "out of range", agent_metrics,
                      {"disk_warn": 85, "disk_crit": 95, "mem_avail_warn": 15, "mem_avail_crit": 5,
                       "load_warn": 1.5, "load_crit": 3}),
}


def run_checks(e: Endpoint, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, e, overrides)
