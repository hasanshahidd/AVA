"""Sites and branch collectors (like NetXMS zones).

A site lists subnets and / or devices. When it has a collector agent (an enrolled CAIVA agent at the branch), that
agent receives the site's SNMP traps, syslog and flow exports locally and forwards them, plus the interface walks
of the site's SNMP devices, in batches to POST /netsvc/collector/ingest. The agent authenticates with its own
api_token (the enrollment mechanism of grc/routers/agents_router.py). The server runs the same code as for central
devices: trap / syslog parsing and alarms (netmon.receiver), flow decoding and buckets (netflow), interface rates
and alarms (netmon.poller with a replayed SNMP client). The central poller skips devices of collector sites.

Tenant isolation: the agent's tenant is the only tenant touched, and only devices that belong to the agent's
site(s) are accepted; anything else in a batch is dropped and counted.

ponytail: v9 / IPFIX templates forwarded by a collector are cached in this API process only; with several API
workers a template may land on another worker and its data waits for the exporter's next template refresh.
ponytail: forwarded SNMPv3 traps are checked against the device clock learnt in this API process (same caveat); a
buffered trap more than 150 s older than a newer one is refused. INFORMs sent to a branch collector are not acked.
"""
from __future__ import annotations

import base64
import ipaddress
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

MAX_DATAGRAMS = 5000
MAX_POLLS = 500
MAX_DATAGRAM_BYTES = 65535
_TEMPLATES: Dict[Any, Any] = {}
_V3: Any = None     # netmon.snmpv3.V3 on first use: v3 keys + learnt device clocks for forwarded v3 traps


def networks(values: Iterable[str]) -> List[ipaddress._BaseNetwork]:
    out = []
    for v in values or []:
        try:
            out.append(ipaddress.ip_network(str(v).strip(), strict=False))
        except ValueError:
            continue
    return out


def members(db: Session, tid: int, sites: List[Any]) -> Dict[int, Set[int]]:
    """site id -> asset ids in it (assigned explicitly, or with an address inside one of its subnets)."""
    from grc.models import ITAsset
    from grc.modules.network_map.service import _ip
    nets = {s.id: networks(s.subnets) for s in sites}
    out = {s.id: {int(i) for i in (s.asset_ids or [])} for s in sites}
    if any(nets.values()):
        for a in db.query(ITAsset.id, ITAsset.ip_address, ITAsset.known_ips).filter(ITAsset.tenant_id == tid).all():
            ips = [_ip(x) for x in [a.ip_address, *(a.known_ips if isinstance(a.known_ips, list) else [])] if x]
            for sid, ns in nets.items():
                if any(ip is not None and ip.version == n.version and ip in n for ip in ips for n in ns):
                    out[sid].add(a.id)
    return out


def remote_asset_ids(db: Session, tid: int) -> Set[int]:
    from grc.models import NetSite
    sites = db.query(NetSite).filter(NetSite.tenant_id == tid, NetSite.collector_agent_id.isnot(None)).all()
    return set().union(*members(db, tid, sites).values()) if sites else set()


def remote_connection_ids(db: Session, tid: int, conns: List[Any]) -> Set[int]:
    """SNMP logins whose device sits at a site with its own collector: the central poller leaves them alone."""
    remote = remote_asset_ids(db, tid)
    if not remote:
        return set()
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from grc.modules.db_health.service import _asset_for, target_host
    out = set()
    for c in conns:
        try:
            host = target_host(c, resolve_credentials_for_connection(c))
        except Exception:  # noqa: BLE001 - unreadable login: the central poller reports it as it always did
            continue
        a = _asset_for(db, tid, host)
        if a is not None and a.id in remote:
            out.add(c.id)
    return out


class Replay:
    """An SNMP client that answers from what the branch collector already read (get + column walks, raw walks
    base64). `topology` False = the collector did not walk VLAN / STP / route tables this time (devstate keeps the old)."""

    def __init__(self, poll: Dict[str, Any]):
        self.p = poll
        self.topology = bool(poll.get("topology"))

    def walk_raw(self, base: str) -> Dict[str, bytes]:
        out = {}
        for k, v in ((self.p.get("raw") or {}).get(base) or {}).items():
            try:
                out[k] = base64.b64decode(str(v), validate=True)
            except (ValueError, TypeError):
                continue
        return out

    def get(self, oid: str) -> Any:
        if self.p.get("error"):
            raise RuntimeError(str(self.p["error"])[:300])
        return (self.p.get("get") or {}).get(oid)

    def walk(self, base: str) -> Dict[str, Any]:
        return (self.p.get("walk") or {}).get(base) or {}


# ─── what a branch collector polls (GET /netsvc/collector/devices) ──────────

def _site_connections(db: Session, agent) -> List[Tuple[Any, Dict[str, Any], str]]:
    """(SNMP login, decrypted credentials, host) of every active SNMP device at the agent's site(s).
    Raises PermissionError when the agent collects for no site. Same tenant only; SSRF guard applied."""
    from grc.models import IntegrationConnection, NetSite
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from grc.modules.db_health.service import _asset_for, guard, target_host
    from grc.modules.netmon import poller
    tid = agent.tenant_id
    sites = db.query(NetSite).filter(NetSite.tenant_id == tid, NetSite.collector_agent_id == agent.id).all()
    if not sites:
        raise PermissionError("This agent is not the collector of any site")
    allowed = set().union(*members(db, tid, sites).values())
    out = []
    for c in db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid,
                                                    IntegrationConnection.integration_type.in_(poller.SNMP_TYPES),
                                                    IntegrationConnection.is_active.is_(True)).order_by(IntegrationConnection.id).all():
        try:
            creds = resolve_credentials_for_connection(c)
            host = target_host(c, creds)
            asset = _asset_for(db, tid, host)
            if not host or asset is None or asset.id not in allowed:
                continue
            guard(c, creds)
        except Exception:  # noqa: BLE001 - unreadable login or a forbidden address: not sent to the branch
            continue
        out.append((c, creds, str(host)))
    return out


def poll_plan(db: Session, conn_id: int, now: datetime) -> Dict[str, Any]:
    """The OIDs the collector reads so the server can replay its poller on them: GETs, column walks, raw
    (binary) walks, the vendor CPU / memory columns per sysObjectID enterprise, and the hourly topology tables."""
    from grc.models import NetDeviceState
    from grc.modules.db_health.snmp_checks import ENGINE_TIME, UPTIME
    from grc.modules.netmon import devstate as ds, drivers, poller
    walk = [*poller.COLS.values(), drivers.HR_CPU, *(drivers.HR_STORAGE + c for c in (".2", ".5", ".6")),
            *(ds.BSN_AP + c for c in (".3", ".6", ".19")), ds.BSN_AP_USERS,
            *(ds.ARUBA_AP + c for c in (".3", ".19", ".2")), ds.ARUBA_RADIO_CLIENTS, ds.UNIFI_VAP_STATIONS]
    raw: List[str] = []
    st = db.query(NetDeviceState.topology_at).filter(NetDeviceState.connection_id == conn_id).first()
    topology = st is None or st[0] is None or st[0] < now - ds.TOPOLOGY_EVERY + timedelta(minutes=10)
    if topology:   # due within the next 10 minutes: walked now so the replay is never missing them
        walk += [ds.BASE_PORT_IF, ds.Q_VLAN_NAME, ds.Q_PVID, ds.VTP_NAME, ds.VM_VLAN, ds.TRUNK_STATUS, ds.CIDR_ROUTE_IF,
                 ds.INET_ROUTE_IF, ds.ROUTE_NEXT_HOP, ds.ROUTE_IF, ds.STP_ROOT_PORT, ds.STP_PORT_STATE]
        raw += [ds.Q_VLAN_EGRESS, ds.TRUNK_VLANS, ds.BRIDGE_ADDR, ds.STP_ROOT, ds.STP_PORT_DBRIDGE]
    return {"get": [ENGINE_TIME, UPTIME, ds.SYS_DESCR, ds.SYS_OID], "walk": walk, "raw": raw,
            "by_enterprise": drivers.columns_by_enterprise(), "topology": topology}


def collector_devices(db: Session, agent, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The agent's own site devices with their SNMP logins (decrypted here, sent over TLS to this agent only)."""
    now = now or datetime.utcnow()
    items = []
    for c, creds, host in _site_connections(db, agent):
        v3 = str(creds.get("snmp_version") or "v2c").lower() in ("v3", "3")
        snmp = ({"version": "v3", **{k: creds.get(f"snmp_{k}") or "" for k in ("user", "auth_proto", "auth_pass", "priv_proto",
                                                                                 "priv_pass", "context")}}
                if v3 else {"version": "v2c", "community": creds.get("snmp_community") or "public"})
        items.append({"connection_id": c.id, "name": c.connection_name, "host": host,
                      "port": int(creds.get("snmp_port") or 161), "timeout": float(creds.get("snmp_timeout") or 2.0),
                      "snmp": snmp, "plan": poll_plan(db, c.id, now)})
    return {"devices": items, "poll_seconds": 300}


def _poll_time(v: Any, now: datetime) -> datetime:
    """When the collector read the device (buffered polls replay later); clamped to the last 24 h."""
    try:
        t = datetime.utcfromtimestamp(float(v))
    except (TypeError, ValueError, OverflowError, OSError):
        return now
    return t if now - timedelta(hours=24) <= t <= now else now


class _Borrowed:
    """Lends the request's session to build_directory, which closes what it opens."""

    def __init__(self, db: Session):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def close(self) -> None:
        pass


def ingest(db: Session, agent, body: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Apply one collector batch for the agent's site(s). Commits."""
    from grc.models import IntegrationConnection, NetSite
    from grc.modules.netflow import store
    from grc.modules.netflow.decode import decode
    from grc.modules.netmon import alarms, poller
    from grc.modules.netmon.parse import parse_syslog
    from grc.modules.netmon.receiver import apply_syslog, apply_trap, build_directory, decode_trap, route
    from grc.modules.netmon.snmpv3 import V3
    global _V3
    _V3 = _V3 or V3()
    now = now or datetime.utcnow()
    tid = agent.tenant_id
    sites = db.query(NetSite).filter(NetSite.tenant_id == tid, NetSite.collector_agent_id == agent.id).all()
    if not sites:
        raise PermissionError("This agent is not the collector of any site")
    allowed = set().union(*members(db, tid, sites).values())
    datagrams, polls = body.get("datagrams") or [], [p for p in body.get("polls") or [] if isinstance(p, dict)]
    if len(datagrams) > MAX_DATAGRAMS or len(polls) > MAX_POLLS:
        raise ValueError(f"A batch holds at most {MAX_DATAGRAMS} messages and {MAX_POLLS} device polls")
    stats = {"traps": 0, "syslog": 0, "flows": 0, "polls": 0, "dropped": 0, "bad": 0}

    full, _ = build_directory(["_"], lambda _slug: _Borrowed(db))
    directory = {ip: [t for t in ts if t.tenant_id == tid and t.asset_id in allowed] for ip, ts in full.items()}
    acc: Dict[Any, List[float]] = {}
    for d in datagrams:
        kind, ip = d.get("kind"), str(d.get("ip") or "")
        t = route(directory, ip)
        try:
            data = base64.b64decode(str(d.get("data") or ""), validate=True)
        except (ValueError, TypeError):
            data = b""
        if t is None or kind not in ("trap", "syslog", "flow"):
            stats["dropped"] += 1
            continue
        if not data or len(data) > MAX_DATAGRAM_BYTES:
            stats["bad"] += 1
            continue
        if kind == "flow":
            try:
                _f, flows, _s = decode(data, f"{agent.id}|{ip}", _TEMPLATES)
            except ValueError:
                stats["bad"] += 1
                continue
            for f in flows:
                store.add(acc, f, t.asset_id, ip)
            stats["flows"] += len(flows)
            continue
        # v1 / v2c / v3 (verified + decrypted with the device's v3 login); informs cannot be acknowledged from here
        parsed = decode_trap(data, t, _V3)[0] if kind == "trap" else parse_syslog(data)
        if parsed is None:
            stats["bad"] += 1
            continue
        (apply_trap if kind == "trap" else apply_syslog)(db, t, ip, parsed, now)
        stats["traps" if kind == "trap" else "syslog"] += 1
    if acc:
        store.write(db, tid, store.bucket_start(now), store.top_rows(acc), now)

    if polls:
        cfg = alarms.settings(db, tid)
        mine = {c.id: c for c, _creds, _h in _site_connections(db, agent)}
        polled: Set[int] = set()
        failed: Dict[int, str] = {}
        for p in sorted(polls, key=lambda p: _poll_time(p.get("ts"), now)):
            try:
                conn = mine.get(int(p.get("connection_id") or 0))
            except (TypeError, ValueError):
                conn = None
            if conn is None:
                stats["dropped"] += 1
                continue
            poller.poll_connection(db, conn, cfg, None, _poll_time(p.get("ts"), now), client=Replay(p))
            stats["polls"] += 1
            polled.add(conn.id)
            if p.get("error"):
                failed[conn.id] = f"{conn.connection_name or 'device'}: {str(p['error'])[:200]}"
            else:
                failed.pop(conn.id, None)
        poll_info = {"devices_polled": len(polled), "devices_failed": len(failed), "last_poll_at": now.isoformat() + "Z",
                     "last_error": next(reversed(list(failed.values())), None)}
        alarms.correlate(db, tid)
        alarms.notify_pending(db, tid, now)
    for s in sites:   # a batch without polls keeps the last poll summary
        prev = {k: v for k, v in (s.last_ingest or {}).items() if k in ("devices_polled", "devices_failed", "last_poll_at", "last_error")}
        s.last_ingest_at, s.last_ingest = now, {**stats, **(poll_info if polls else prev)}
    db.commit()
    return stats
