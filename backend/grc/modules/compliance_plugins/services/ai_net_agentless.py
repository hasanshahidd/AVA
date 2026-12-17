"""Agentless AI network watch: one sample per scan / rescan ("seen at scan time"), over the scan's own SSH or WinRM
login, read-only. The same listing the agent reads every minute (agent/ai_net.go: netstat + the DNS cache on Windows,
ss on Linux, lsof on macOS), matched here and stored like the agent's push (ai_observability.net_usage).

Windows: names come from the host's DNS cache ("dns"; reading it needs an administrator login on recent builds).
Linux / macOS have no readable cache: the AI names are resolved by the CAIVA server ("ip"; the host may have been given
other CDN addresses, and CDN addresses can be shared with other sites). The DNS cache answers are used on Windows too,
the server-resolved ones only fill in."""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

RESOLVE_EVERY = 900               # seconds the server's lookups are reused
RESOLVE_SECONDS = 15
SCRIPT_SECONDS = 90
_RESOLVED: Dict[str, Any] = {"at": 0.0, "found": {}}
_RESOLVE_LOCK = threading.Lock()

# one round trip each; outputs are split on the @ marker lines
WIN_SCRIPT = """$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
'@netstat'; netstat -ano
'@dns'; ipconfig /displaydns
'@procs'
$ps=@(); try { $ps=@(Get-Process -IncludeUserName) } catch { }
if ($ps.Count -eq 0) { $ps=@(Get-Process) }
foreach ($p in $ps) { "$($p.Id)|$($p.ProcessName)|$($p.UserName)|$($p.Path)" }"""
UNIX_SCRIPT = ("echo @conns; if command -v ss >/dev/null 2>&1 ; then ss -tnp state established 2>/dev/null ; "
               "else lsof -nP -iTCP -sTCP:ESTABLISHED +c 0 2>/dev/null ; fi; echo @procs; ps -axo pid=,user= 2>/dev/null ; "
               # the program path, as the agent reports it (Linux: /proc/<pid>/exe; own processes unless root)
               "echo @exes; for d in /proc/[0-9]*; do x=$(readlink \"$d/exe\" 2>/dev/null ) && "
               "printf '%s|%s\\n' \"${d#/proc/}\" \"$x\"; done")

_NAME_OK = re.compile(r"^[a-z0-9][a-z0-9.-]{0,252}$")
HOST_RESOLVE_SECONDS = 20         # the agent's netResolveTotal


def unix_script(names: List[str]) -> str:
    """UNIX_SCRIPT plus the agent's own lookups on the host (Linux getent; the agent's netResolveAll): the addresses
    the host itself gets for the AI names. shortcut: macOS has no getent, so it keeps the server's lookups."""
    ok = [n for n in names if _NAME_OK.match(n)]
    return (UNIX_SCRIPT + " ; echo @resolve; command -v getent >/dev/null 2>&1 && { S=$(date +%s); for n in "
            + " ".join(ok) + "; do [ $(( $(date +%s) - S )) -lt " + str(HOST_RESOLVE_SECONDS)
            + " ] || break; timeout 3 getent ahosts \"$n\" 2>/dev/null | awk -v n=\"$n\" '{ print n\" \"$1 }' | sort -u; done; }")


# ─── parsing (mirror of agent/ai_net.go) ─────────────────────────────────────

def _remote(s: str) -> Optional[str]:
    """The address of "host:port" when it is a real remote one (not loopback, not unspecified)."""
    i = s.rfind(":")
    if i <= 0:
        return None
    h = s[:i].strip().lstrip("[").rstrip("]").split("%")[0]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return None if ip.is_loopback or ip.is_unspecified else str(ip)


def parse_netstat(text: str) -> List[Dict[str, Any]]:
    """Windows `netstat -ano` TCP rows; the state word is localized, so a remote address and a pid > 0 decide."""
    out = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 5 or not f[0].upper().startswith("TCP"):
            continue
        ip = _remote(f[2])
        if ip and f[-1].isdigit() and int(f[-1]) > 0:
            out.append({"ip": ip, "pid": int(f[-1]), "proc": "", "user": ""})
    return out


def parse_ipconfig(text: str) -> List[Tuple[List[str], List[str]]]:
    """`ipconfig /displaydns` blocks as (names, addresses); labels are localized, so only values are read."""
    lines = text.replace("\r", "").split("\n")
    blocks: List[Tuple[List[str], List[str]]] = []
    for i, line in enumerate(lines):
        t = line.strip()
        if t.startswith("---") and not t.strip("-"):
            if i > 0:
                blocks.append(([lines[i - 1].strip()], []))
            continue
        if not blocks or ": " not in t:
            continue
        v = t.split(": ", 1)[1].strip()
        try:
            blocks[-1][1].append(str(ipaddress.ip_address(v)))
        except ValueError:
            if "." in v and " " not in v:
                blocks[-1][0].append(v)
    return blocks


def parse_ss(text: str) -> List[Dict[str, Any]]:
    """Linux `ss -tnp[H] [state established]`: the peer is the second host:port field."""
    out = []
    for line in text.splitlines():
        addrs = [f for f in line.split() if not f.startswith("users:") and ":" in f
                 and (f.rsplit(":", 1)[1].isdigit() or f.endswith(":*"))]
        if len(addrs) < 2 or not (ip := _remote(addrs[1])):
            continue
        c = {"ip": ip, "pid": 0, "proc": "", "user": ""}
        i = line.find('users:(("')
        if i >= 0:
            seg = line[i + 9:]
            c["proc"] = seg.split('"', 1)[0]
            j = seg.find("pid=")
            if j >= 0:
                digits = ""
                for ch in seg[j + 4:]:
                    if not ch.isdigit():
                        break
                    digits += ch
                c["pid"] = int(digits or 0)
        out.append(c)
    return out


def parse_lsof(text: str) -> List[Dict[str, Any]]:
    """macOS `lsof -nP -iTCP -sTCP:ESTABLISHED +c 0`."""
    out = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 9 or f[0] == "COMMAND":
            continue
        name = f[-2] if f[-1].startswith("(") else f[-1]
        if "->" not in name or not f[1].isdigit():
            continue
        ip = _remote(name.split("->", 1)[1])
        if ip:
            out.append({"ip": ip, "pid": int(f[1]), "proc": f[0].replace("\\x20", " "), "user": f[2]})
    return out


def _sections(text: str) -> Dict[str, str]:
    out: Dict[str, List[str]] = {}
    cur = None
    for line in text.splitlines():
        if line.strip() in ("@netstat", "@dns", "@procs", "@conns", "@exes", "@resolve"):
            cur = line.strip()[1:]
            out[cur] = []
        elif cur:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


# ─── matching ────────────────────────────────────────────────────────────────

def classify(blocks: List[Tuple[List[str], List[str]]], match: str) -> Dict[str, Tuple[str, str]]:
    """{address: (service, dns|ip)}: an address also given for a non-AI name is only "ip"; one given for two AI
    services is left out (ambiguous)."""
    from grc.modules.ai_observability.net_usage import service_of
    ai: Dict[str, str] = {}
    other, clash = set(), set()
    for names, ips in blocks:
        svc = next((s for s in (service_of(n) for n in names) if s), None)
        for ip in ips:
            if svc is None:
                other.add(ip)
            elif ai.get(ip, svc) != svc:
                clash.add(ip)
            else:
                ai[ip] = svc
    return {ip: (svc, "ip" if ip in other or match == "ip" else match) for ip, svc in ai.items() if ip not in clash}


def server_resolved() -> Dict[str, Tuple[str, str]]:
    """The AI names resolved by this server (reused for RESOLVE_EVERY seconds), as "ip" matches."""
    from grc.modules.ai_observability.net_usage import resolve_names
    with _RESOLVE_LOCK:
        if time.time() - _RESOLVED["at"] < RESOLVE_EVERY:
            return _RESOLVED["found"]

        def one(name: str) -> Tuple[List[str], List[str]]:
            try:
                return [name], sorted({ai[4][0] for ai in socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)})
            except OSError:
                return [name], []
        pool = ThreadPoolExecutor(max_workers=8)
        futs = [pool.submit(one, n) for n in resolve_names()]
        done, _ = wait(futs, timeout=RESOLVE_SECONDS)
        pool.shutdown(wait=False, cancel_futures=True)
        found = classify([f.result() for f in done], "ip")
        _RESOLVED.update(at=time.time(), found=found)
        return found


def rows_from(conns: List[Dict[str, Any]], addrs: Dict[str, Tuple[str, str]], procs: Dict[int, Tuple[str, str, str]],
              minute: int) -> List[Dict[str, Any]]:
    """One sample as push rows (net_usage.store_push): per (user, program, service) the connections open now."""
    acc: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for c in conns:
        hit = addrs.get(c["ip"])
        if hit is None:
            continue
        name, user, path = procs.get(c["pid"], ("", "", ""))
        key = (user or c["user"], name or c["proc"], hit[0])
        r = acc.setdefault(key, {"user": key[0], "process": key[1], "path": path or None, "service": hit[0], "match": "ip", "n": 0})
        r["n"] += 1
        if hit[1] == "dns":
            r["match"] = "dns"
    return [{**{k: v for k, v in r.items() if k != "n"}, "samples": [[minute, r["n"]]]} for r in acc.values()]


def _user(u: str) -> str:
    return u.strip().rsplit("\\", 1)[-1]          # DOMAIN\user -> user


def sample(text: str, windows: bool, minute: int, resolved: Dict[str, Tuple[str, str]]) -> List[Dict[str, Any]]:
    """The push rows for one script output. DNS-cache matches (Windows) win over the server-resolved ones."""
    sec = _sections(text)
    procs: Dict[int, Tuple[str, str, str]] = {}
    if windows:
        conns = parse_netstat(sec.get("netstat", ""))
        addrs = {**resolved, **classify(parse_ipconfig(sec.get("dns", "")), "dns")}
        for line in sec.get("procs", "").splitlines():
            f = line.strip().split("|", 3)
            if len(f) >= 2 and f[0].isdigit():
                procs[int(f[0])] = (f[1].strip(), _user(f[2]) if len(f) > 2 else "", f[3].strip() if len(f) > 3 else "")
    else:
        raw = sec.get("conns", "")
        conns = parse_lsof(raw) if "->" in raw else parse_ss(raw)
        found: Dict[str, List[str]] = {}
        for line in sec.get("resolve", "").splitlines():
            f = line.split()
            if len(f) == 2:
                found.setdefault(f[0], []).append(f[1])
        # the host's own lookups, as the agent's; the server's only where the host could not look up (no getent)
        addrs = classify([([n], ips) for n, ips in found.items()], "ip") if found else resolved
        exes = {int(a): b.strip() for a, _, b in (ln.partition("|") for ln in sec.get("exes", "").splitlines())
                if a.strip().isdigit()}
        for line in sec.get("procs", "").splitlines():
            f = line.split()
            if len(f) == 2 and f[0].isdigit():
                procs[int(f[0])] = ("", f[1], exes.get(int(f[0]), ""))
    return rows_from(conns, addrs, procs, minute)


# ─── one scan ────────────────────────────────────────────────────────────────

def collect(db, host, creds: Dict[str, Any], transport: str) -> Dict[str, Any]:
    from grc.modules.ai_observability.net_usage import minute_of, store_push
    from grc.modules.compliance_plugins.services.ai_usage_agentless import _Remote
    windows = transport == "windows"
    from grc.modules.ai_observability.net_usage import resolve_names
    text = _Remote(creds, transport).run(WIN_SCRIPT if windows else unix_script(resolve_names()), SCRIPT_SECONDS)
    rows = sample(text, windows, minute_of(datetime.utcnow()), server_resolved())
    return store_push(db, host.tenant_id, host, {"rows": rows}, "agentless")


def run_for_host(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> Optional[Dict[str, Any]]:
    """Skipped when AI discovery is off or the host's agent watches it (every minute, better than a scan)."""
    from sqlalchemy.orm import Session as _S
    from grc.models import ITAsset
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from grc.modules.compliance_plugins.services.ai_usage_agentless import ASSET_WAIT_SECONDS, _agent_reads
    db = _S(bind=bind, expire_on_commit=False)
    try:
        host, waited = None, 0
        while host is None and waited <= ASSET_WAIT_SECONDS:     # a host first created by this collect: after its commit
            host = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.id == host_id).first()
            if host is None:
                time.sleep(5)
                waited += 5
                db.rollback()
        if host is None or not ai_discovery_enabled(db, tenant_id) or _agent_reads(db, tenant_id, host_id):
            return None
        db.commit()   # gives the connection back while the PC is read; the store takes one again
        out = collect(db, host, creds, transport)
        logger.info("AI network watch (agentless) for host %s: %s", host_id, out)
        return out
    except Exception:  # noqa: BLE001 - one missed sample; the next scan takes another
        db.rollback()
        logger.warning("AI network watch (agentless) failed for host %s", host_id, exc_info=True)
        return None
    finally:
        db.close()


def start_in_background(bind, tenant_id: int, host_id: int, creds: Dict[str, Any], transport: str) -> None:
    if transport == "wmi":                                       # no shell over WMI
        return
    from grc.services import agentless_jobs
    agentless_jobs.submit("ai_net", host_id, run_for_host, bind, tenant_id, host_id, creds, transport)
