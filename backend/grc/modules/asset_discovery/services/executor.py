"""Discovery execution — turn a campaign's scopes into a run, jobs, and
observations.

This is the worker the foundation was built for. It reuses the existing
per-host probe primitive (modules/onboarding.service._probe_one) — the actual,
already-shipping network touch — and wraps it in discovery-specific
orchestration: one job per scope, exclusion-aware target expansion, and a write
of one DiscoveryObservation per reachable host.

Two invariants it must never break:
  1. It writes ONLY to the discovery tables. It never touches grc_it_assets —
     every observation lands with resolution='pending' and waits for the
     identity resolver. That is what makes running scans safe today.
  2. Excluded ranges are removed from the target set BEFORE probing, not
     filtered out of the results afterwards. An excluded host is never touched.

Threading: probes run in a ThreadPoolExecutor (network I/O), but every DB write
happens on the caller's session in the main thread — the Session is not
thread-safe, so threads only ever return plain dicts.

Execution is synchronous today, matching the existing /onboarding/discover
endpoint. `start_run` is written so the scheduling increment can call it
unchanged from a Celery task.
"""
from __future__ import annotations

import csv
import ipaddress
import logging
import os
import threading as _thr
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Set

from sqlalchemy.orm import Session

from grc.services.asset_change_log import change_source

from grc.models import (
    DiscoveryCampaign, DiscoveryScope, DiscoveryRun, DiscoveryJob, DiscoveryObservation,
    IntegrationConnection,
)
from grc.services.connector_credentials import decrypt_credentials
from grc.modules.onboarding.service import _probe_one, MAX_HOSTS
from .fingerprint import (  # noqa: F401
    FingerprintFn, fingerprint_host, noop_fingerprint, classify as _classify_fp,
    netbios_name, reverse_dns, mdns_name, ssdp_info, winrm_ntlm_name,
)

logger = logging.getLogger(__name__)

# "Is this host up?" — probe a small set of ports that cover the common cases
# (SMB/Windows, SSH/Linux, RDP). A host answering ANY of them is recorded. This
# is host-presence discovery, not a service scan; deep fingerprinting is a later
# authenticated step.
# 5985/5986 are WinRM (HTTP/HTTPS) — the port the agentless Windows collector
# actually dials. Without probing them, a host that answers on 445 looks
# "Windows, ready to connect", the collector then waits out a 65s connect
# timeout on 5986, and the failure gets reported as a refused login. Knowing up
# front whether WinRM is listening is the difference between "your password is
# wrong" and "WinRM is not enabled on this machine" — completely different fixes.
# 80/443 catch web-managed appliances.
#
# IMPORTANT: this is the TCP set — it only finds hosts that answer on a TCP
# port. Network gear that speaks only SNMP (UDP/161) or a DNS box (UDP/53) is
# invisible to a TCP connect, which is why discovery used to surface only
# Windows/Linux. Those UDP protocols + service fingerprinting live in
# fingerprint.py and run per-host in _sweep_host, so an SNMP-only router is
# still discovered and classified. Keep 445 first: a unit test uses
# NETWORK_SWEEP_PORTS[0] as the host's "answering" port.
#
# Two families here. The first are HOST-LOGIN ports (a credential can be used).
# The rest are IDENTITY ports: a device that takes no host login still reveals
# WHAT IT IS by which of these it answers — a printer on 9100, a camera on 554,
# a phone on 5060. This is what turns "Unknown / no ports" into a real type.
NETWORK_SWEEP_PORTS: tuple = (
    445, 22, 3389, 5985, 5986,      # host login: SMB / SSH / RDP / WinRM
    135,                            # host login: WMI/DCOM endpoint mapper — without it a
                                    # WMI-only Windows box can never read as reachable
    80, 443, 8080, 8443,            # web management consoles
    9100, 515, 631,                 # printer: JetDirect / LPD / IPP
    554,                            # IP camera: RTSP
    5060,                           # VoIP phone / PBX: SIP
    139, 23,                        # NetBIOS / Telnet (legacy gear)
    # SERVICE ports — each maps to a typed platform collector, so discovery can
    # say "this is a PostgreSQL box → connect with a postgres credential" instead
    # of hiding every service behind a generic host login (the discovery→kind
    # bridge). Kept AFTER the identity ports: same sweep, richer classification.
    5432, 3306, 1433, 1521,         # databases: PostgreSQL / MySQL / MSSQL / Oracle
    6443,                           # Kubernetes API
    389, 636,                       # LDAP / LDAPS (Active Directory)
    # NoSQL / search — we have no typed collector for these YET, but probing them
    # turns an otherwise "Unknown" box into "MongoDB / Redis / Elasticsearch host",
    # which is the honest identification the operator asked for.
    27017, 6379, 9200,              # MongoDB / Redis / Elasticsearch
    3000, 8000, 8888,               # app/web servers on non-standard ports (Node, Django, Jupyter…)
    11434, 1234, 7860, 8188,        # local AI APIs: Ollama / LM Studio / Gradio web UIs / ComfyUI (ai_probe)
)
# Ports that mean "an agentless credential can actually be used here".
WINRM_PORTS = (5985, 5986)
SSH_PORT = 22

# SPEED: the pure database/service ports (Postgres/MySQL/MSSQL/Oracle/K8s/LDAP/
# Mongo/Redis/Elasticsearch). A real box running one of these ALSO answers a
# presence port (SSH/RDP/SMB/web) — nobody administers a DB host with zero
# remote login — so we only probe these on a host that already showed life.
# That skips ~10 dead 2.5s timeouts on every empty address in a /24, which is
# almost all of them. Presence ports keep 5060 (SIP): the client firewall
# SYN-proxies it for the whole subnet, so a 5060 echo is enough to keep a ghost
# VISIBLE + labelled (don't-drop rule) but NOT enough to trigger the DB sweep.
# ponytail: heuristic gate — a box exposing ONLY a raw DB port and no
# SSH/RDP/SMB/web/SNMP would be missed; if that ever appears, drop it back into
# the presence tuple. One runnable check lives in the module self-test.
_SERVICE_ONLY_PORTS = frozenset({5432, 3306, 1433, 1521, 6443, 389, 636, 27017, 6379, 9200,
                                 3000, 8000, 8888, 11434, 1234, 7860, 8188})
_PRESENCE_PORTS: tuple = tuple(p for p in NETWORK_SWEEP_PORTS if p not in _SERVICE_ONLY_PORTS)
_SERVICE_PORTS_ORDERED: tuple = tuple(p for p in NETWORK_SWEEP_PORTS if p in _SERVICE_ONLY_PORTS)

# Type of the injectable probe: (ip, port, timeout_s) -> result dict with a
# 'status' of 'reachable'|'unreachable' and optional 'hostname'/'rtt_ms'.
ProbeFn = Callable[[str, int, float], Dict[str, Any]]

_MAC_RE = re.compile(
    r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})")


def read_neighbor_table() -> Dict[str, str]:
    """The OS ARP / neighbor table as {ip: mac}.

    Why this matters: an ordinary IP firewall drops TCP/UDP probes but generally
    cannot hide a host from ARP while still allowing normal Layer-2/IP
    connectivity — so ARP/NDP discovers REACHABLE hosts on the scanner's local
    Layer-2 segment, including ones that answer no port. This is NOT literally
    "every powered-on device": static / proxy-ARP setups, private-VLAN or
    wireless client isolation, non-participating hosts, IPv6-only devices (which
    use NDP, not ARP), and some virtual environments can still be missed. ARP is
    layer-2, so remote / cross-router targets never appear (no false positives
    for an off-LAN range). Best-effort; never raises. The TCP sweep populates the
    cache (a connect attempt resolves ARP even when the SYN is later dropped), so
    this is read AFTER the sweep."""
    table: Dict[str, str] = {}
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/net/arp") as fh:
                next(fh, None)  # header
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 4 and parts[3] not in ("00:00:00:00:00:00", "0x0"):
                        table[parts[0]] = parts[3].lower()
        else:  # windows / macos: parse `arp -a`
            out = subprocess.run(["arp", "-a"], capture_output=True, text=True,
                                 timeout=15).stdout
            for line in out.splitlines():
                m = _MAC_RE.search(line)
                if m:
                    table[m.group(1)] = m.group(2).replace("-", ":").lower()
    except Exception:
        logger.debug("read_neighbor_table failed", exc_info=True)
    return table


# OUI -> vendor lookup. Best-effort, NOT authoritative: modern phones/laptops
# use RANDOMIZED (locally-administered) MACs that map to no vendor, so those
# return None (never a guess). For a globally-administered MAC we resolve from
# (a) the full IEEE OUI dataset when bundled at _OUI_FILE, else (b) a small
# confident curated map. Drop the IEEE `oui.csv` (columns: assignment,
# organization) at _OUI_FILE for complete coverage — read once, offline.
_OUI_FILE = os.path.join(os.path.dirname(__file__), "data", "oui.csv")

_OUI_CURATED = {
    "b8:27:eb": "Raspberry Pi", "dc:a6:32": "Raspberry Pi", "e4:5f:01": "Raspberry Pi",
    "00:0c:29": "VMware", "00:50:56": "VMware", "00:05:69": "VMware",
    "3c:07:54": "Apple", "f0:18:98": "Apple", "a4:83:e7": "Apple",
    "52:54:00": "QEMU/KVM", "00:15:5d": "Microsoft (Hyper-V)", "00:1c:42": "Parallels",
}


@lru_cache(maxsize=1)
def _oui_db() -> Dict[str, str]:
    """Curated map, merged with the full IEEE dataset when bundled. Loaded once."""
    db = dict(_OUI_CURATED)
    try:
        if os.path.exists(_OUI_FILE):
            with open(_OUI_FILE, newline="", encoding="utf-8", errors="replace") as fh:
                for row in csv.reader(fh):
                    if len(row) >= 2 and row[1].strip():
                        h = re.sub(r"[^0-9a-fA-F]", "", row[0])[:6].lower()
                        if len(h) == 6:
                            db[f"{h[0:2]}:{h[2:4]}:{h[4:6]}"] = row[1].strip()
    except Exception:
        logger.debug("OUI dataset load failed", exc_info=True)
    return db


def _is_randomized_mac(mac: str) -> bool:
    """A locally-administered MAC (bit 0x02 of the first octet) is almost always
    a privacy-randomized address that maps to no real vendor."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except Exception:
        return False


def _parse_snmp_communities(raw: Optional[str]) -> Optional[List[bytes]]:
    """Comma-separated campaign SNMP communities -> list of bytes, or None to let
    fingerprinting fall back to the env default."""
    if not raw:
        return None
    out = [c.strip().encode() for c in raw.split(",") if c.strip()]
    return out or None


def _oui_vendor(mac: Optional[str]) -> Optional[str]:
    """Vendor from the MAC OUI, or None. Returns None for randomized/private
    MACs and for any prefix not in the curated map — a best-effort hint that
    never asserts a vendor it isn't sure of."""
    if not mac:
        return None
    m = mac.lower().replace("-", ":")
    if _is_randomized_mac(m):
        return None
    return _oui_db().get(m[:8])


# Infer OS from a resolved hostname. A Windows "DESKTOP-…" / "LAPTOP-…" NetBIOS
# name is Windows; "MacBook…"/"iMac" is macOS; "iPhone"/"iPad" is iOS; an
# "Android-…" name is Android. This is a medium-confidence NAME+protocol signal —
# it turns the honest-but-vague "Host" into "Windows host" / "macOS host" /
# "Android" where the name makes it clear. It NEVER overrides an OS a probe proved.
_WIN_NAME_RE = re.compile(r"^(desktop|laptop|win|pc|wks)[-_]", re.I)
_ANDROID_NAME_RE = re.compile(r"^android[-_ ]", re.I)


def _os_from_hostname(name: Optional[str]) -> Optional[str]:
    n = (name or "").strip()
    if not n:
        return None
    low = n.lower()
    if _WIN_NAME_RE.match(n):
        return "windows"
    if "macbook" in low or "imac" in low or low.startswith(("mac-", "mac_")) or low.endswith(("-mac", "_mac")):
        return "macos"
    if "iphone" in low or "ipad" in low or "ipod" in low:
        return "ios"
    if _ANDROID_NAME_RE.match(n):
        return "android"
    return None


def is_in_blackout(campaign: DiscoveryCampaign, now: datetime) -> bool:
    """Is `now` inside one of the campaign's blackout windows?

    Windows are [{ "days": [0-6 Mon..Sun], "start": "HH:MM", "end": "HH:MM" }].
    A window with start > end crosses midnight (e.g. 22:00–06:00). Scheduled runs
    must not start during a blackout — a change freeze or end-of-day batch is
    exactly when a scan must stay off the network. Malformed windows are ignored
    (fail-open on the individual window, not the whole check) rather than
    crashing a scheduler tick.
    """
    windows = campaign.blackout_windows or []
    if not isinstance(windows, list):
        return False
    wd = now.weekday()
    cur = now.hour * 60 + now.minute
    for w in windows:
        try:
            days = w.get("days")
            if days and wd not in days:
                continue
            sh, sm = (int(x) for x in str(w["start"]).split(":"))
            eh, em = (int(x) for x in str(w["end"]).split(":"))
            start, end = sh * 60 + sm, eh * 60 + em
        except Exception:
            continue
        if start == end:
            continue
        inside = (start <= cur < end) if start < end else (cur >= start or cur < end)
        if inside:
            return True
    return False


def _ips_for_scope(scope: DiscoveryScope) -> Set[str]:
    """Expand one scope to a set of IP strings. Unsupported kinds (ad_ou) return
    empty — AD enumeration needs a stored credential and lands with that work."""
    if scope.kind == "cidr":
        net = ipaddress.ip_network(scope.value, strict=False)
        hosts = list(net.hosts()) if net.num_addresses > 2 else list(net)
        return {str(h) for h in hosts}
    if scope.kind == "ip_range":
        start_s, _, end_s = scope.value.partition("-")
        start = ipaddress.ip_address(start_s.strip())
        end = ipaddress.ip_address(end_s.strip())
        if int(end) < int(start):
            start, end = end, start
        return {str(ipaddress.ip_address(i)) for i in range(int(start), int(end) + 1)}
    return set()


def _targets_for_job(job_scope: DiscoveryScope, exclusions: Set[str]) -> List[str]:
    """The include scope's IPs minus every excluded IP. Sorted for deterministic
    ordering (tests, and stable observation order)."""
    return sorted(_ips_for_scope(job_scope) - exclusions,
                  key=lambda ip: int(ipaddress.ip_address(ip)))


def _sweep_host(
    ip: str, probe: ProbeFn, timeout_s: float,
    fingerprinter: FingerprintFn = noop_fingerprint,
    mac: Optional[str] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    ai_probe: bool = True,
) -> Optional[Dict[str, Any]]:
    """Probe one host: TCP presence across NETWORK_SWEEP_PORTS, then a
    protocol-aware fingerprint (SNMP/DNS over UDP, SSH/HTTP banners). Returns a
    compact evidence dict if the host answered on ANY TCP port OR any UDP
    service, else None. Never raises — a probe failure is just 'not reachable'.

    ``fingerprinter`` is injectable and defaults to a no-op so unit tests do no
    real network I/O; production passes ``fingerprint.fingerprint_host``."""
    if cancelled is not None and cancelled():
        return None
    open_ports: List[int] = []
    meta: Dict[str, Any] = {}   # first hostname / rtt seen, across both phases
    alive: List[bool] = []      # a port answered RST (closed) -> the host itself is up

    def _scan(ports) -> bool:
        """Probe each port, recording opens. Returns True if cancelled mid-scan."""
        for port in ports:
            if cancelled is not None and cancelled():
                return True
            try:
                res = probe(ip, port, timeout_s)
            except Exception:  # noqa: BLE001 — a probe error is a non-answer
                continue
            if res.get("alive"):
                alive.append(True)
            if res.get("status") == "reachable":
                open_ports.append(port)
                if res.get("hostname") and not meta.get("hostname"):
                    meta["hostname"] = res.get("hostname")
                if res.get("rtt_ms") is not None and meta.get("rtt_ms") is None:
                    meta["rtt_ms"] = res.get("rtt_ms")
        return False

    # Phase 1 — presence + identity ports (everything except the raw DB ports).
    if _scan(_PRESENCE_PORTS):
        return None
    # Phase 2 — raw DB/service ports ONLY if a REAL presence port answered. A lone
    # 5060 (the firewall SIP echo) does not count, so ghost addresses skip these
    # 10 extra timeouts — the bulk of the speedup on a mostly-empty /24.
    # Also when no presence port is OPEN but the host answered RST on one: it is up, just exposes only
    # a service port (a locked-down DB / K8s API / app server) — the gap the old heuristic left open.
    if (any(p != 5060 for p in open_ports) or alive) and _scan(_SERVICE_PORTS_ORDERED):
        return None
    hostname = meta.get("hostname")
    rtt = meta.get("rtt_ms")
    # Protocol-aware fingerprint. Runs even when NO TCP port answered, because an
    # SNMP-only router or a DNS box has no open TCP port yet must still be found.
    try:
        fp = fingerprinter(ip, open_ports, timeout_s)
    except Exception:  # noqa: BLE001 — never let a fingerprint error sink a sweep
        fp = {"udp_services": []}
    # Present if it answered on TCP, on a UDP service (SNMP/DNS), OR has an ARP
    # neighbor entry (mac) — the last catches hosts that answer no port but are
    # unmistakably alive on the LAN (firewalled, client-isolated, sleeping,
    # UDP-only, or simply exposing nothing we probed).
    if not open_ports and not fp.get("udp_services") and not mac:
        return None
    # Credential-free ("surface") enrichment — pull the identity + service detail
    # the host exposes before login (SMB negotiate / banners / TLS cert / SNMP
    # host-resources). Best-effort: a failure must never sink the sweep.
    try:
        from .surface_enrich import enrich_surface
        se = enrich_surface(ip, open_ports, timeout_s, ai_probe=ai_probe)
        if se:
            fp["surface_scan"] = se
    except Exception:  # noqa: BLE001
        pass
    return {"ip": ip, "hostname": hostname, "open_ports": open_ports,
            "rtt_ms": rtt, "fingerprint": fp, "mac": mac}


def _sweep_targets(
    targets: List[str], *, probe: ProbeFn, timeout_s: float, max_workers: int,
    rate_limit_per_min: Optional[int] = None,
    fingerprinter: FingerprintFn = noop_fingerprint,
    cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    ai_probe: bool = True,
) -> List[Dict[str, Any]]:
    """Probe a list of hosts concurrently and return the reachable ones.

    When rate_limit_per_min is set the hosts are processed in per-minute batches
    of that size — never more than N hosts touched in any rolling minute. In a
    bank's network an unthrottled sweep is a career-limiting incident, so this
    is a hard cap, not a hint. Unlimited (None/<=0) keeps the fast path.

    on_progress(found, scanned) is called as each host completes so a running
    sweep can report a LIVE count; it must be cheap and never raise."""
    findings: List[Dict[str, Any]] = []
    if not targets:
        return findings
    scanned = [0]

    def _tick() -> None:
        if on_progress is not None:
            try:
                on_progress(len(findings), scanned[0])
            except Exception:  # noqa: BLE001 — progress is best-effort, never sink a sweep
                pass

    def _probe_batch(batch: List[str]) -> None:
        if cancelled is not None and cancelled():
            return
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = {pool.submit(_sweep_host, ip, probe, timeout_s, fingerprinter, cancelled=cancelled,
                                ai_probe=ai_probe): ip for ip in batch}
            for fut in as_completed(futs):
                res = fut.result()
                scanned[0] += 1
                if res:
                    findings.append(res)
                _tick()

    if not rate_limit_per_min or rate_limit_per_min <= 0:
        _probe_batch(targets)
        return findings

    import time
    for i in range(0, len(targets), rate_limit_per_min):
        batch = targets[i:i + rate_limit_per_min]
        started = time.monotonic()
        _probe_batch(batch)
        # Hold the minute open if this batch finished early and more remain, so
        # the throughput never exceeds rate_limit_per_min hosts/minute.
        if i + rate_limit_per_min < len(targets):
            elapsed = time.monotonic() - started
            if elapsed < 60.0:
                time.sleep(60.0 - elapsed)
    return findings


# ── Firewall / SBC SYN-proxy artifact filter ────────────────────────────────
# A SIP ALG, IPS, or load-balancer that COMPLETES the TCP handshake on a port
# for the whole subnet (SIP 5060 is the classic case) makes every address in a
# routed range look "open" on that port — a scan artifact, not a real host. The
# per-host probe can't tell the difference (the connect genuinely succeeds), so
# we detect it at the RANGE level: any port answered by a large majority of a
# big scope is discounted, and a host left with no genuine evidence is relabelled
# a "firewall echo" — kept and visible, never hidden, so the operator still decides.
_ARTIFACT_MIN_HOSTS = 24       # only engage on a big scope (a /24-ish sweep)
_ARTIFACT_FRACTION = 0.5       # "open on > half the range" == a proxy, not a host

# Per-port probe timeout. 1s is fine on a LAN but too tight over a VPN/IPsec
# tunnel (real hosts sit behind extra hops), so real services get missed while
# the firewall's local SYN-proxy still answers fast. Default 2.5s; override with
# DISCOVERY_PROBE_TIMEOUT for very high-latency links.
_PROBE_TIMEOUT = float(os.getenv("DISCOVERY_PROBE_TIMEOUT", "2.5"))
# Sweep concurrency. 32 parallel probes saturate a thin VPN/IPsec tunnel — the
# flood inflates latency so even OPEN ports time out (real hosts then mis-read as
# dead / firewall echoes) and the tunnel goes unusable mid-scan. Lower it (e.g. 8)
# for a high-latency tunnel so probes stay reliable. Override DISCOVERY_MAX_WORKERS.
_MAX_WORKERS = int(os.getenv("DISCOVERY_MAX_WORKERS", "32"))

# In-process cancel signals, keyed by run_id. Deleting the campaign/run row alone
# never stopped a scan — the background sweep thread kept probing. A Stop button
# now sets this event; the sweep polls it and short-circuits its remaining probes,
# so the scan actually halts within a probe-timeout or two. The cancel endpoint
# runs in the SAME process as the sweep, so a plain dict + threading.Event suffices.
_CANCEL_EVENTS: "Dict[int, _thr.Event]" = {}


def request_cancel(run_id: int) -> bool:
    """Signal a running sweep to stop ASAP. True if a live run was signalled."""
    ev = _CANCEL_EVENTS.get(run_id)
    if ev is not None:
        ev.set()
        return True
    return False


# In-process LIVE sweep progress, keyed by run_id — so the campaign card can show
# "N hosts found · M/total scanned" WHILE the sweep runs, instead of a bare
# "Scanning…" that sits at 0 for minutes. Same single-process assumption as the
# cancel events above: the /discovery/runs reader and the sweep share the process.
_LIVE_PROGRESS: "Dict[int, Dict[str, int]]" = {}


def live_progress(run_id: int) -> "Optional[Dict[str, int]]":
    """The current {found, scanned, total} for a running sweep, or None."""
    return _LIVE_PROGRESS.get(run_id)


def _flag_firewall_artifacts(
    findings: List[Dict[str, Any]], hosts_swept: int
) -> List[Dict[str, Any]]:
    """Neutralise firewall SYN-proxy ghosts WITHOUT hiding anything. Strip the
    range-wide artifact port, re-classify each host by its REAL ports, and tag a
    host left with no genuine evidence as a firewall echo (device_type
    'firewall_echo', firewall_only=True) so the UI can categorise / filter it.
    Every address stays visible — the operator still chooses what to adopt. A
    small/targeted scope is returned untouched (a high hit-rate is legit there)."""
    if hosts_swept < _ARTIFACT_MIN_HOSTS:
        return findings
    from collections import Counter
    port_hosts: "Counter[int]" = Counter()
    for f in findings:
        for p in (f.get("open_ports") or []):
            port_hosts[p] += 1
    artifact = {
        p for p, n in port_hosts.items()
        if n > hosts_swept * _ARTIFACT_FRACTION and n >= _ARTIFACT_MIN_HOSTS
    }
    if not artifact:
        return findings
    for f in findings:
        orig = f.get("open_ports") or []
        real = [p for p in orig if p not in artifact]
        if real == orig:
            continue                               # not touched by the artifact port
        fp = f.get("fingerprint") or {}
        f["open_ports"] = real
        fp.update(_classify_fp(real, fp))          # re-derive type from REAL ports
        name = f.get("hostname")
        # Nothing a firewall can't fake for the whole subnet remains -> it was
        # only the echo. Label it plainly so it is never mistaken for a real
        # VoIP phone, and never auto-adopted — but keep it visible.
        if not (real or fp.get("udp_services") or f.get("mac") or (name and name != f.get("ip"))):
            fp["device_type"] = "firewall_echo"
            fp["confidence"] = 0.0
            f["firewall_only"] = True
        f["fingerprint"] = fp
    return findings


def _run_job(
    db: Session, run: DiscoveryRun, job: DiscoveryJob, scope: DiscoveryScope,
    exclusions: Set[str], *, probe: ProbeFn, timeout_s: float, max_workers: int,
    rate_limit_per_min: Optional[int] = None,
    fingerprinter: FingerprintFn = noop_fingerprint,
    cancelled: Optional[Callable[[], bool]] = None,
    ai_probe: bool = True,
) -> int:
    """Probe one job's targets and write an observation per reachable host.
    Returns the number of hosts seen. Raises on a target set that's too large so
    the caller can mark the job failed with a real cause."""
    job.status = "running"
    job.started_at = datetime.utcnow()
    job.attempts = (job.attempts or 0) + 1
    db.flush()

    targets = _targets_for_job(scope, exclusions)
    if len(targets) > MAX_HOSTS:
        raise ValueError(
            f"scope {scope.value!r} expands to {len(targets)} hosts; "
            f"max {MAX_HOSTS} per job"
        )

    # Publish a LIVE "found · scanned/total" that the campaign card polls while
    # the sweep runs (so it shows real progress instead of a 0-stuck bar). The
    # counters ACCUMULATE across a run's jobs; the /discovery/runs reader clears
    # the entry once the run is no longer 'running'.
    _lp = _LIVE_PROGRESS.setdefault(run.id, {"found": 0, "scanned": 0, "total": 0})
    _base_found, _base_scanned = _lp["found"], _lp["scanned"]
    _lp["total"] += len(targets)

    def _on_progress(found: int, scanned: int) -> None:
        _lp["found"] = _base_found + found
        _lp["scanned"] = _base_scanned + scanned

    findings = _sweep_targets(
        targets, probe=probe, timeout_s=timeout_s, max_workers=max_workers,
        rate_limit_per_min=rate_limit_per_min, fingerprinter=fingerprinter,
        cancelled=cancelled, on_progress=_on_progress, ai_probe=ai_probe,
    )
    # A SIP/IPS/LB that SYN-proxies a port for the whole subnet ghosts every
    # address; discount range-wide artifact ports and relabel the echoes (kept,
    # not dropped) so the UI can categorise/filter them.
    findings = _flag_firewall_artifacts(findings, len(targets))

    # ── ARP-based liveness enrichment ───────────────────────────────────────
    # The TCP sweep above resolved ARP for the hosts it touched. Reading the
    # neighbor table now surfaces reachable hosts on the local L2 segment that
    # answered NO probe — comprehensive coverage of the local network, not a
    # literal census of every device (see read_neighbor_table for
    # what ARP can miss). Off-LAN / cross-router targets never appear, so this is
    # a no-op for a remote scan. Only enrich targets actually in scope.
    try:
        neighbors = read_neighbor_table()
    except Exception:
        neighbors = {}
    if neighbors:
        found_ips = {f["ip"] for f in findings}
        for f in findings:
            if not f.get("mac"):
                f["mac"] = neighbors.get(f["ip"])
        for ip in targets:
            if ip in neighbors and ip not in found_ips:
                # Alive per ARP but silent on every port/UDP probe. This is an
                # honest "discovered, identity unknown" asset — evidence is ARP +
                # MAC only. Do NOT infer WHY it is silent (firewall, isolation,
                # sleep, UDP-only…). Record it so it is visible in discovery.
                # ponytail: the OS ARP cache can hold STALE entries for minutes
                # after a host goes offline, so an arp_only finding can be a false
                # positive (a down host still cached). It lands as weak `pending`
                # evidence (never an auto-created asset) and ages out on the next
                # run that no longer sees it. Upgrade path: gate on a fresh ARP
                # reachability flag / active liveness touch before recording.
                fp = {"udp_services": []}
                fp.update(_classify_fp([], fp))  # device_type='unknown'
                findings.append({"ip": ip, "hostname": None, "open_ports": [],
                                 "rtt_ms": None, "fingerprint": fp,
                                 "mac": neighbors[ip], "arp_only": True})

    # Name resolution for live hosts still lacking a hostname — NetBIOS asks the
    # host its Windows name directly, reverse DNS asks the resolver. This is what
    # puts a name on a host that answers no TCP/UDP service.
    _unnamed = [f for f in findings if not f.get("hostname")]
    if _unnamed:
        def _resolve_name(f):
            try:
                ip = f["ip"]
                fpd = f.setdefault("fingerprint", {})
                unknown = fpd.get("device_type") in (None, "unknown")

                def _ev(tag):
                    ev = fpd.setdefault("evidence", [])
                    if tag not in ev:
                        ev.append(tag)

                # 1) NetBIOS — a Windows/macOS/Samba SMB host (name).
                nb = netbios_name(ip, timeout_s)
                if nb:
                    f["hostname"] = nb
                    if unknown:
                        fpd["device_type"] = "host"
                        fpd["confidence"] = max(fpd.get("confidence") or 0, 0.5)
                        _ev("netbios")
                else:
                    # 2) No SMB: consumer/IoT multicast — mDNS (Bonjour: Apple /
                    #    printer / IoT) for the name, SSDP (UPnP: TV / media / NAS
                    #    / router) for the device kind.
                    md = mdns_name(ip, timeout_s)
                    ss = ssdp_info(ip, timeout_s)
                    f["hostname"] = md or reverse_dns(ip, timeout_s)
                    if unknown and ss:
                        fpd["device_type"] = "appliance"  # UPnP device
                        if not fpd.get("product"):
                            fpd["product"] = ss
                        fpd["confidence"] = max(fpd.get("confidence") or 0, 0.6)
                        _ev("ssdp")
                    elif unknown and md:
                        fpd["device_type"] = "host"  # Bonjour host (Apple/etc.)
                        fpd["confidence"] = max(fpd.get("confidence") or 0, 0.5)
                        _ev("mdns")

                # 2b) Windows box with NetBIOS/SMB firewalled off but WinRM open —
                #     its NTLM challenge still leaks the computer name.
                if not f.get("hostname") and set(f.get("open_ports") or []) & {5985, 5986}:
                    wn = winrm_ntlm_name(ip, timeout_s)
                    if wn:
                        f["hostname"] = wn
                        if fpd.get("device_type") in (None, "unknown"):
                            fpd["device_type"] = "host"
                        fpd["confidence"] = max(fpd.get("confidence") or 0, 0.5)
                        _ev("winrm")

                # 3) OS from the resolved name — DESKTOP-* -> Windows, MacBook* ->
                #    macOS, Android-* -> Android. Never overrides a probe-proven OS.
                if not fpd.get("os_guess"):
                    osg = _os_from_hostname(f.get("hostname"))
                    if osg:
                        fpd["os_guess"] = osg
                        _ev("hostname:" + osg)
                        if fpd.get("device_type") in (None, "unknown"):
                            fpd["device_type"] = "host"
                        fpd["confidence"] = max(fpd.get("confidence") or 0, 0.6)
            except Exception:  # noqa: BLE001 — naming is best-effort
                pass
            return f
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            list(pool.map(_resolve_name, _unnamed))

    # OS from hostname for EVERY named device — not just the ones the naming step
    # above touched. A DESKTOP-* that answered SMB got its name during the sweep
    # (so it skipped the naming step) and would otherwise stay a bare "Host"; this
    # pass makes classification consistent regardless of HOW the name was found.
    for f in findings:
        fpd = f.setdefault("fingerprint", {})
        if fpd.get("os_guess"):
            continue
        osg = _os_from_hostname(f.get("hostname"))
        if osg:
            fpd["os_guess"] = osg
            ev = fpd.setdefault("evidence", [])
            if ("hostname:" + osg) not in ev:
                ev.append("hostname:" + osg)
            if fpd.get("device_type") in (None, "unknown"):
                fpd["device_type"] = "host"
            fpd["confidence"] = max(fpd.get("confidence") or 0, 0.6)

    # MAC-derived hints (no network): OUI vendor for globally-administered MACs,
    # and a randomized/private-MAC flag. Best-effort — a randomized MAC yields no
    # vendor rather than a misleading guess.
    for f in findings:
        mac = f.get("mac")
        if not mac:
            continue
        fpd = f.setdefault("fingerprint", {})
        fpd["mac_randomized"] = _is_randomized_mac(mac.lower().replace("-", ":"))
        ov = _oui_vendor(mac)
        if ov:
            # An OUI identifies the NIC MANUFACTURER, not the device kind. It is
            # vendor EVIDENCE only: it must never set or raise device_type /
            # confidence. Device type still requires independent proof (SNMP /
            # HTTP / mDNS / service behaviour). Recorded with its source so the
            # classification stays explainable.
            fpd.setdefault("oui_vendor", ov)
            if not fpd.get("vendor"):
                fpd["vendor"] = ov
                fpd["vendor_source"] = "ieee_oui"
            ev = fpd.setdefault("evidence", [])
            if "mac_oui" not in ev:
                ev.append("mac_oui")

    findings.sort(key=lambda f: int(ipaddress.ip_address(f["ip"])))
    now = datetime.utcnow()
    for f in findings:
        fp = f.get("fingerprint") or {}
        db.add(DiscoveryObservation(
            tenant_id=run.tenant_id, run_id=run.id, job_id=job.id,
            source="cidr", observed_at=now,
            # NetBIOS / reverse-DNS name from the fingerprint is the fallback when
            # the raw TCP probe learned no name — this is what fills a Windows
            # host's computer name for the credential-free (adopt) path.
            host_name=f.get("hostname") or fp.get("hostname"), ip_address=f["ip"], mac_address=f.get("mac"),
            # probed_ports records what this sweep actually checked, so a later
            # step can tell "WinRM was closed" from "we never looked". Without
            # it, observations written by an older build would be wrongly read
            # as proof that WinRM is disabled.
            #
            # device_type/os_guess/vendor are the protocol-aware classification
            # (SNMP sysDescr / SSH / HTTP), surfaced at the top of raw for easy
            # reading; the full evidence lives under 'fingerprint'. This is what
            # turns "only Windows/Linux" into routers/switches/firewalls/DNS too.
            raw={"open_ports": f["open_ports"], "rtt_ms": f.get("rtt_ms"),
                 "scope": scope.value, "probed_ports": list(NETWORK_SWEEP_PORTS),
                 "arp_only": f.get("arp_only", False),
                 "device_type": fp.get("device_type"),
                 "os_guess": fp.get("os_guess"),
                 "vendor": fp.get("vendor"),
                 "vendor_source": fp.get("vendor_source"),
                 "product": fp.get("product"),
                 "confidence": fp.get("confidence"),
                 "evidence": fp.get("evidence"),
                 "fingerprint": fp},
            resolution="pending",
        ))

    job.hosts_seen = len(findings)
    job.status = "succeeded"
    job.finished_at = datetime.utcnow()
    db.flush()
    return len(findings)


def load_easm_source_creds(db: Session, tenant_id: int) -> Dict[str, Dict[str, str]]:
    """Decrypted creds for every active EASM passive-source connector in this
    tenant, keyed by provider (shodan / censys / securitytrails) — the shape
    collect_domain's `sources=` expects. Empty dict when none are configured, so
    the external collector then runs crt.sh-only, unchanged.

    Best-effort and never fatal: any failure loading or decrypting (a broken
    connector, a rotated master key, a DB hiccup) is logged and yields {}, so a
    misconfigured connector can't block the whole external sweep — you still get
    the keyless crt.sh surface. This mirrors the per-source error isolation in
    external_collect."""
    out: Dict[str, Dict[str, str]] = {}
    try:
        rows = (
            db.query(IntegrationConnection)
            .filter(
                IntegrationConnection.tenant_id == tenant_id,
                IntegrationConnection.category == "easm_source",
                IntegrationConnection.is_active.is_(True),
            )
            .all()
        )
    except Exception:
        logger.warning("external_collect: failed to load EASM source connectors for "
                       "tenant %s; falling back to keyless crt.sh", tenant_id, exc_info=True)
        return out
    for conn in rows:
        creds = decrypt_credentials(conn.encrypted_credentials)
        if creds:
            out[conn.integration_type] = creds
    return out


def load_easm_cursors(db: Session, tenant_id: int) -> Dict[str, Dict[str, Any]]:
    """Where each active EASM source's per-name reads stopped (its newest sync-history row), by provider, so
    this run continues there. Never fatal: {} starts every source from its first name."""
    from grc.modules.connectors.sync_runner import last_cursors
    try:
        rows = db.query(IntegrationConnection.integration_type, IntegrationConnection.id).filter(
            IntegrationConnection.tenant_id == tenant_id, IntegrationConnection.category == "easm_source",
            IntegrationConnection.is_active.is_(True)).all()
        return {provider: last_cursors(db, cid) for provider, cid in rows}
    except Exception:  # noqa: BLE001
        logger.warning("external_collect: EASM read cursors not loaded for tenant %s", tenant_id, exc_info=True)
        return {}


def _collect_external(
    db: Session, run: DiscoveryRun, job: DiscoveryJob, scope: DiscoveryScope,
    easm_notes: Optional[Dict[str, List[str]]] = None,
    easm_cursors: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """The network half of an EASM job: marks the job running, reads the source creds, COMMITS, then runs
    collect_domain with no transaction open. The vendor reads can take hours; an open transaction would sit
    idle holding its locks that long (a queued ALTER TABLE behind it once froze the inventory)."""
    from .external_collect import _norm_domain, collect_domain
    domain = scope.value
    seen = _seen_names(db, run.tenant_id, _norm_domain(domain))  # first: a failed read rolls back, job untouched
    job.status = "running"
    job.started_at = datetime.utcnow()
    job.attempts = (job.attempts or 0) + 1
    sources = load_easm_source_creds(db, run.tenant_id)
    db.commit()  # nothing below touches the session until the observations are written
    return collect_domain(domain, sources=sources, notes=easm_notes, cursors=easm_cursors, seen=seen)


def _seen_names(db: Session, tenant_id: int, domain: str) -> Optional[Set[str]]:
    """Names of this domain earlier EASM runs wrote, so a domain over its per-run name limit reads new names
    first. None (never fatal) when they cannot be read: every name then rotates."""
    from sqlalchemy import or_
    try:
        rows = db.query(DiscoveryObservation.fqdn).filter(
            DiscoveryObservation.tenant_id == tenant_id, DiscoveryObservation.source == "external",
            or_(DiscoveryObservation.fqdn == domain, DiscoveryObservation.fqdn.like(f"%.{domain}"))).distinct()
        return {f for (f,) in rows}
    except Exception:  # noqa: BLE001
        logger.warning("external_collect: earlier EASM names not read for tenant %s", tenant_id, exc_info=True)
        db.rollback()
        return None


def _run_external_job(
    db: Session, run: DiscoveryRun, job: DiscoveryJob, scope: DiscoveryScope,
    easm_notes: Optional[Dict[str, List[str]]] = None,
    observations: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """EASM counterpart to _run_job: enumerate one domain's external attack
    surface (outside-in, no credentials) and write an observation per name found.

    Mirrors _run_job's job lifecycle exactly so execute_run's counters, status
    finalisation and per-job savepoint all keep working unchanged. The only
    differences from the network sweep: source is 'external', fqdn IS populated
    (the sweep leaves it NULL), and ip_address may be None for a name that no
    longer resolves — still recorded, because a name in a public cert is itself
    evidence of the surface.

    `observations` = what _collect_external already read (execute_run's path, outside any transaction);
    None collects here (lifecycle + collect_domain in the caller's transaction)."""
    if observations is None:
        job.status = "running"
        job.started_at = datetime.utcnow()
        job.attempts = (job.attempts or 0) + 1
        db.flush()

        from .external_collect import collect_domain
        # Keyed passive sources (Shodan/Censys/SecurityTrails) are pulled from this
        # tenant's active easm_source connectors; empty → crt.sh-only, unchanged.
        sources = load_easm_source_creds(db, run.tenant_id)
        # ponytail: one call per source, no retry. A single source failing is isolated
        # inside collect_domain and just drops that source; only if EVERY source fails
        # does collect_domain raise, and the per-job except in execute_run then marks
        # the job failed (an honest failure, not a silent empty result). Add retry/
        # backoff here if flakiness bites in production.
        observations = collect_domain(scope.value, sources=sources, notes=easm_notes)

    # The connector each source's asset card came from (raw['connectors'], written by the resolver).
    if any((d.get("raw") or {}).get("connectors") for d in observations):
        conn_ids = dict(db.query(IntegrationConnection.integration_type, IntegrationConnection.id).filter(
            IntegrationConnection.tenant_id == run.tenant_id,
            IntegrationConnection.category == "easm_source",
            IntegrationConnection.is_active.is_(True)).all())
        for d in observations:
            for provider, sec in ((d.get("raw") or {}).get("connectors") or {}).items():
                sec["connection_id"] = conn_ids.get(provider)

    now = datetime.utcnow()
    for d in observations:
        db.add(DiscoveryObservation(
            tenant_id=run.tenant_id, run_id=run.id, job_id=job.id,
            source=d["source"], observed_at=now,
            host_name=d.get("host_name"), ip_address=d.get("ip_address"),
            fqdn=d.get("fqdn"),                 # populated here; the sweep omits it
            mac_address=d.get("mac_address"),
            raw=d.get("raw"),
            resolution="pending",
        ))

    job.hosts_seen = len(observations)
    job.status = "succeeded"
    job.finished_at = datetime.utcnow()
    db.flush()
    return len(observations)


def create_run(
    db: Session, campaign: DiscoveryCampaign, *, trigger: str = "manual", user=None,
) -> DiscoveryRun:
    """Create and commit a run in 'queued' status, so the caller has an id to
    poll before any scanning starts. The request handler calls this, then hands
    the run id to a background worker which calls execute_run."""
    run = DiscoveryRun(
        tenant_id=campaign.tenant_id, campaign_id=campaign.id,
        trigger=trigger, status="queued",
        created_by_id=getattr(user, "id", None),
        created_by_name=(getattr(user, "display_name", None)
                         or getattr(user, "username", None)) if user else None,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


@change_source("discovery")   # every asset field a run writes is journalled as network discovery
def execute_run(
    db: Session,
    run_id: int,
    *,
    probe: Optional[ProbeFn] = None,
    timeout_s: float = _PROBE_TIMEOUT,
    max_workers: int = _MAX_WORKERS,
    fingerprinter: Optional[FingerprintFn] = None,
) -> DiscoveryRun:
    """Execute a previously-created run: a job per include scope, probe each,
    record observations, transition status. Safe to call from a background
    thread or a scheduled task — it takes a run_id and owns its own session's
    transaction. `probe` is injectable (resolved at call time) so tests drive it
    without touching a real network.

    Returns the finished DiscoveryRun (committed). Never writes to grc_it_assets.
    """
    if probe is None:
        probe = _probe_one

    run = db.get(DiscoveryRun, run_id)
    if run is None:
        raise ValueError(f"discovery run {run_id} not found")
    campaign = db.get(DiscoveryCampaign, run.campaign_id)
    if campaign is None:
        raise ValueError(f"campaign {run.campaign_id} for run {run_id} not found")

    # Fingerprinter: real protocol-aware fingerprinting by default. SNMP read
    # communities come from the CAMPAIGN (a per-scan discovery credential) when
    # configured, else fingerprint_host falls back to the env default — so
    # 'public' is never hard-coded as the production credential. Injectable so a
    # test can pass noop_fingerprint for a pure-TCP, no-UDP run.
    if fingerprinter is not None:
        fp_fn = fingerprinter
    else:
        _comms = _parse_snmp_communities(campaign.snmp_communities)
        if _comms:
            def fp_fn(ip, ports, t, _c=_comms):
                return fingerprint_host(ip, ports, t, communities=_c)
        else:
            fp_fn = fingerprint_host

    # Tenant switch: when AI discovery is off the sweep never sends an AI probe.
    from .ai_probe import ai_discovery_on
    ai_probe = ai_discovery_on(db, run.tenant_id)

    run.status = "running"
    run.started_at = datetime.utcnow()
    db.commit()
    cancel_ev = _thr.Event()
    _CANCEL_EVENTS[run_id] = cancel_ev

    include_scopes = [s for s in campaign.scopes if not s.exclude]
    rate_limit = campaign.rate_limit_hosts_per_min
    exclusions: Set[str] = set()
    for s in campaign.scopes:
        if s.exclude:
            try:
                exclusions |= _ips_for_scope(s)
            except ValueError:
                logger.warning("discovery: skipping unparseable exclusion %r", s.value)

    total_hosts = 0
    total_obs = 0
    errors: List[str] = []
    easm_notes: Dict[str, List[str]] = {}  # per EASM source: what it could not read (its sync history)
    # per EASM source: where its per-name reads stopped last run; updated by this run, stored on its sync history
    easm_cursors = load_easm_cursors(db, run.tenant_id) if any(s.kind == "domain" for s in include_scopes) else {}
    ran_external = False

    for scope in include_scopes:
        if cancel_ev.is_set():
            break
        # ad_ou scopes are accepted by config but have no network executor yet.
        # domain scopes are EASM seeds — they run the outside-in collector, not
        # the network sweep (which would expand a domain to zero IPs).
        if scope.kind == "domain":
            kind = "external_collect"
            ran_external = True
        elif scope.kind == "ad_ou":
            kind = "ad_enum"
        else:
            kind = "cidr_sweep"
        job = DiscoveryJob(
            tenant_id=run.tenant_id, run_id=run.id, kind=kind,
            target=scope.value, status="queued",
        )
        # Commit the job row BEFORE running it, so a failure inside the job's
        # savepoint can roll back that job's observations without also erasing
        # the job row itself (or any earlier job's committed findings).
        db.add(job)
        db.commit()

        if kind == "ad_enum":
            job.status = "failed"
            job.error = "AD enumeration needs a stored credential (not built yet)."
            job.finished_at = datetime.utcnow()
            db.commit()
            errors.append(f"{scope.value}: AD not supported yet")
            continue

        try:
            # Savepoint per job: a failure here rolls back ONLY this job's
            # half-written observations, never a sibling job's. Before this the
            # whole-session rollback wiped every earlier job in the run.
            # EASM: the vendor reads run first, outside any transaction; only the writes go in the savepoint.
            pre = _collect_external(db, run, job, scope, easm_notes, easm_cursors) \
                if kind == "external_collect" else None
            with db.begin_nested():
                if kind == "external_collect":
                    seen = _run_external_job(db, run, job, scope, easm_notes, observations=pre)
                else:
                    seen = _run_job(db, run, job, scope, exclusions,
                                    probe=probe, timeout_s=timeout_s, max_workers=max_workers,
                                    rate_limit_per_min=rate_limit, fingerprinter=fp_fn,
                                    cancelled=cancel_ev.is_set, ai_probe=ai_probe)
            db.commit()  # release the savepoint's work to the run
            total_hosts += seen
            # observations for this job = its findings (host_seen == obs written)
            total_obs += seen
        except Exception as exc:  # noqa: BLE001
            db.rollback()  # unwind the failed savepoint; the job row survives
            job = db.get(DiscoveryJob, job.id)
            if job:
                job.status = "failed"
                job.error = str(exc)
                job.finished_at = datetime.utcnow()
                db.commit()
            errors.append(f"{scope.value}: {exc}")
            logger.exception("discovery job failed: campaign=%s scope=%s",
                             campaign.id, scope.value)

    # Re-load counters that a mid-loop rollback may have expired.
    run = db.get(DiscoveryRun, run.id)
    run.hosts_seen = total_hosts
    run.observations = total_obs
    run.finished_at = datetime.utcnow()
    # Honest status: failed only if NOTHING succeeded; otherwise succeeded with
    # per-job errors recorded on the job rows and summarised here.
    any_ok = any(j.status == "succeeded" for j in run.jobs)
    if cancel_ev.is_set():
        run.status = "cancelled"
    elif errors and not any_ok:
        run.status = "failed"
    else:
        run.status = "succeeded"
    if errors:
        run.error = "; ".join(errors)[:2000]

    # Keep the campaign's last-run marker current so the scheduler can compute
    # the next due time.
    campaign = db.get(DiscoveryCampaign, campaign.id)
    campaign.last_run_at = run.finished_at

    db.commit()
    _CANCEL_EVENTS.pop(run_id, None)

    # Resolve this run's observations into assets: confident matches auto-merge,
    # unknown hosts auto-create as 'discovered', ambiguous go to the review
    # queue. This is the deliberate, separate step that is allowed to write
    # grc_it_assets — the sweep above never does. Kept inside execute_run so a
    # scan produces inventory in one pass; a resolver failure must not fail the
    # run (the observations survive and can be resolved later from the inbox).
    try:
        from .resolver import resolve_run
        resolve_run(db, run.id)
    except Exception:
        logger.exception("discovery: auto-resolve failed for run %s", run.id)
        # A DB-layer error inside the resolver can leave the session pending-rollback;
        # clear it so the db.refresh(run) below can't raise PendingRollbackError.
        # Committed resolve work is durable — rollback only unwinds the failed unit.
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after auto-resolve failure failed for run %s", run.id)

    # Each EASM source's CVEs -> the vulnerability register (linked to the asset each name resolved to) and
    # a sync-history row on its connector: what it read, what it could not, how many names did not match.
    if ran_external:
        try:
            from .easm_sync import record_easm_run
            record_easm_run(db, run.id, run.tenant_id, easm_notes, easm_cursors)
        except Exception:
            logger.exception("discovery: EASM source follow-up failed for run %s", run.id)
            try:
                db.rollback()
            except Exception:
                logger.exception("discovery: rollback after EASM follow-up failed for run %s", run.id)

    # Domain hierarchy: link each subdomain asset this run resolved (ftp/www/
    # mail…) to its apex (liztek.ca) with a `subdomain_of` edge. Purely additive
    # — touches no asset field or vuln link. Best-effort; a failure never fails
    # the run.
    try:
        from .domain_hierarchy import link_domain_hierarchy
        link_domain_hierarchy(db, run.tenant_id)
        db.commit()
    except Exception:
        logger.exception("discovery: domain-hierarchy linking failed for run %s", run.id)
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after domain-hierarchy failure failed for run %s", run.id)

    # Network topology: walk the discovered network gear over SNMP (LLDP/CDP/FDB)
    # and store the neighbour tables on each device's observation, so the Network
    # map (built on read from discovered devices) can draw the measured switch
    # tree. Best-effort — a silent switch just keeps the inferred gateway star, and
    # a failure never fails the run.
    try:
        from .network_topology import collect_snmp_topology
        collect_snmp_topology(db, run.tenant_id)
        db.commit()
    except Exception:
        logger.exception("discovery: SNMP topology collection failed for run %s", run.id)
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after SNMP topology failure failed for run %s", run.id)

    # Host-centric collapse: when several EASM DNS names resolve to ONE machine
    # (same IP + same apex domain), fold them into a single host asset with the
    # other names as dns_aliases, so findings live once per machine. Guarded —
    # only infrastructure rows born from EASM ever fold; hosts with logins,
    # agents, children, or non-EASM origin are untouched. Best-effort.
    try:
        from .host_collapse import collapse_hosts
        _hc = collapse_hosts(db, run.tenant_id)
        db.commit()
        if _hc.get("folded"):
            logger.info("discovery: host collapse folded %s row(s) for run %s", _hc["folded"], run.id)
    except Exception:
        logger.exception("discovery: host collapse failed for run %s", run.id)
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after host-collapse failure failed for run %s", run.id)

    # Deep-collect: for each host we just resolved, if a stored credential covers
    # it, authenticate and pull OS / software / antivirus so a network-discovered
    # box is fully profiled, not just "seen". No-op when no credentials exist, so
    # this adds nothing for tenants that haven't opted in. Best-effort — a failed
    # login must never fail the run.
    try:
        from .deep_collect import deep_collect_run
        deep_collect_run(db, run.id)
    except Exception:
        logger.exception("discovery: deep-collect failed for run %s", run.id)
        # A DB-layer error inside deep-collect can leave the session pending-rollback;
        # clear it so the db.refresh(run) below can't raise PendingRollbackError.
        # Committed deep-collect work is durable — rollback only unwinds the failed unit.
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after deep-collect failure failed for run %s", run.id)

    # External probe (EASM): for the internet-facing assets this run just adopted,
    # reach back out and record what's actually listening (HTTP status / title /
    # Server header, TLS cert) and relink already-known CVEs. The outside-in
    # analogue of deep-collect; a no-op for a run with no external assets.
    # Best-effort — a probe failure must never fail the run.
    try:
        from .external_probe import probe_external_run
        probe_external_run(db, run.id)
    except Exception:
        logger.exception("discovery: external probe failed for run %s", run.id)
        # A DB-layer error inside the probe can leave the session pending-rollback;
        # clear it so the db.refresh(run) below can't raise PendingRollbackError.
        # Committed probe work is durable — rollback only unwinds the failed unit.
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after probe failure failed for run %s", run.id)

    # Reachability: compute attack-path snapshots for the (vuln x asset) pairs this
    # run just linked, so a newly-adopted internet-facing asset enters the CTEM
    # choke-point ranking instead of reading "path not calculated yet". only_missing
    # fills just the gaps (idempotent). Best-effort — a compute failure never fails
    # the run.
    try:
        from grc.services.reachability_batch import compute_paths
        compute_paths(db, run.tenant_id, only_missing=True)
    except Exception:
        logger.exception("discovery: reachability compute failed for run %s", run.id)
        try:
            db.rollback()
        except Exception:
            logger.exception("discovery: rollback after reachability failure failed for run %s", run.id)

    db.refresh(run)
    return run


def start_run(
    db: Session,
    campaign: DiscoveryCampaign,
    *,
    trigger: str = "manual",
    user=None,
    probe: Optional[ProbeFn] = None,
    timeout_s: float = _PROBE_TIMEOUT,
    max_workers: int = _MAX_WORKERS,
) -> DiscoveryRun:
    """Synchronous create-then-execute. Used by scheduled tasks (which are
    already off the request path) and by tests that want a deterministic,
    fully-finished run in one call. The interactive endpoint does NOT use this —
    it calls create_run then runs execute_run on a background thread."""
    run = create_run(db, campaign, trigger=trigger, user=user)
    return execute_run(db, run.id, probe=probe, timeout_s=timeout_s, max_workers=max_workers)


def reconcile_inflight_discovery_runs(slug: str) -> int:
    """Fail any DiscoveryRun left 'queued'/'running' when the backend last stopped - called on
    startup, mirroring pentest.service.resume_inflight_scans. A run executes in an in-process thread
    (manual) or a worker task (scheduled); neither survives a process restart, so without this the
    run stays stuck 'running' forever and the campaign in-flight guard then blocks every new run. A
    freshly-booted backend holds no live run, so any in-flight row is definitively orphaned: flip it
    to 'failed'. Best-effort + non-fatal; returns how many runs were reconciled."""
    from grc.db import open_tenant_session
    try:
        db = open_tenant_session(slug)
    except Exception:  # noqa: BLE001
        logger.debug("reconcile_inflight_discovery_runs: no tenant session for %r", slug, exc_info=True)
        return 0
    handled = 0
    try:
        runs = db.query(DiscoveryRun).filter(
            DiscoveryRun.status.in_(("queued", "running")),
        ).all()
        for run in runs:
            run.status = "failed"
            run.finished_at = datetime.utcnow()
            run.error = ("Interrupted by a backend restart - this discovery run could not resume. "
                         "Re-run the discovery.")[:2000]
            handled += 1
        if handled:
            db.commit()
            logger.info("reconcile_inflight_discovery_runs(%s): failed %d orphaned run(s)", slug, handled)
    except Exception:  # noqa: BLE001 - the reconciler must never break startup
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0
    finally:
        db.close()
    return handled


if __name__ == "__main__":  # pragma: no cover — quick self-check for the ghost filter
    # SIP-proxy ghost: 5060 "open" on the whole /24; only two hosts have real ports.
    _n = 254
    _fs = [{"ip": f"10.0.0.{i}", "hostname": None, "open_ports": [5060],
            "fingerprint": {"udp_services": []}, "mac": None} for i in range(1, _n + 1)]
    _fs[0]["open_ports"] = [5060, 22, 80]   # a real server
    _fs[1]["open_ports"] = [5060, 445]      # a real box
    _out = _flag_firewall_artifacts(
        [dict(f, fingerprint=dict(f["fingerprint"])) for f in _fs], _n)
    assert len(_out) == _n, "nothing should be dropped — everything stays visible"
    _real = [f for f in _out if not f.get("firewall_only")]
    _echo = [f for f in _out if f.get("firewall_only")]
    assert len(_real) == 2 and len(_echo) == _n - 2, f"got {len(_real)} real / {len(_echo)} echo"
    assert all(5060 not in f["open_ports"] for f in _out), "artifact 5060 not stripped"
    assert all(f["fingerprint"].get("device_type") == "firewall_echo" for f in _echo), "echo unlabelled"
    # A small scope with a high hit-rate is legitimate — untouched.
    _small = [{"ip": f"10.0.0.{i}", "hostname": None, "open_ports": [445],
               "fingerprint": {}, "mac": None} for i in range(3)]
    assert len(_flag_firewall_artifacts(_small, 3)) == 3, "small scope must not be filtered"
    print("executor firewall-artifact self-check OK")

    # ── Two-phase sweep gate: DB ports only after a REAL presence port ────────
    def _mk_probe(open_set):
        dialed: List[int] = []
        def _p(ip, port, t):
            dialed.append(port)
            return {"status": "reachable"} if port in open_set else {"status": "closed"}
        return _p, dialed
    _pe, _de = _mk_probe({5060})            # firewall echo ONLY
    _re = _sweep_host("10.0.0.9", _pe, 0.0)
    assert _re and _re["open_ports"] == [5060], f"echo host must stay visible: {_re}"
    assert not any(p in _SERVICE_ONLY_PORTS for p in _de), "DB ports must be skipped for a 5060-only ghost"
    _pr, _dr = _mk_probe({22, 5060})        # real Linux box (+ the echo)
    _rr = _sweep_host("10.0.0.10", _pr, 0.0)
    assert _rr and 22 in _rr["open_ports"], "real host lost its SSH port"
    assert set(_SERVICE_ONLY_PORTS).issubset(set(_dr)), "DB ports must be probed once a presence port answered"
    print("executor two-phase sweep self-check OK")
