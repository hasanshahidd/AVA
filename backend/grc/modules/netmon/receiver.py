"""SNMP trap + syslog receiver: a small separate process (one per CAIVA install).

    python -m grc.modules.netmon.receiver

Listens on UDP NETMON_TRAP_PORT (default 162) and NETMON_SYSLOG_PORT (default 514); ports below 1024 need
root / CAP_NET_BIND_SERVICE on Linux, so a dev box can use 1162 / 1514. Each datagram is matched by its sender
IP to an inventory device; messages from unknown senders are dropped (counted). One "link down" alarm key is
shared with the poller, so a linkDown trap, a %LINK-3-UPDOWN syslog line and the next poll all speak about the
same alarm.

A device flagged as a web-proxy log source (netmon setting proxy_sources) sends its access log here: each line
is reduced to (user, AI service, day) aggregates when the destination is a cloud AI service and dropped
otherwise; access lines are never stored as events (grc/modules/netflow/proxy_parse.py).

SNMPv3 traps and informs are verified (HMAC) and decrypted (AES) with the device's v3 login (netmon/snmpv3.py);
v2c and v3 INFORMs are acknowledged with a Response so the device stops resending.
ponytail: SNMPv1/v2c traps are not authenticated (UDP, community string in clear) - a device's configured
community is checked when CAIVA knows it.
ponytail: one worker thread writes to the database; add workers if a site sends thousands of messages/s.
"""
from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import alarms
from .parse import inform_ack, parse_syslog, parse_trap, trap_from_pdu
from .snmpv3 import V3, users_from_creds
from grc.modules.asset_discovery.services.platform_collectors.snmp import _read_tlv
from grc.modules.netflow.proxy_parse import ProxyAggregator, ai_hit
from grc.modules.netflow.proxy_parse import flush as flush_proxy_usage

logger = logging.getLogger("grc.netmon.receiver")

MAX_PER_SOURCE_PER_SEC = 50
PROXY_MAX_PER_SOURCE_PER_SEC = 5000    # a busy proxy logs thousands of requests a second
PROXY_FLUSH_SECONDS = 60
REFRESH_SECONDS = 300
_EVENT_SEV = {0: "critical", 1: "critical", 2: "major", 3: "minor", 4: "warning"}


class Target:
    __slots__ = ("slug", "tenant_id", "asset_id", "name", "communities", "v3_users", "proxy")

    def __init__(self, slug: str, tenant_id: int, asset_id: int, name: str):
        self.slug, self.tenant_id, self.asset_id, self.name = slug, tenant_id, asset_id, name
        self.proxy = False                             # flagged as a web-proxy log source
        self.communities: List[str] = []
        self.v3_users: List[Dict[str, Any]] = []      # in memory only, never logged


def build_directory(slugs: List[str], open_session) -> Tuple[Dict[str, List[Target]], int]:
    """Sender IP -> devices across every tenant (inventory addresses + SNMP logins). Returns (map, ambiguous IPs)."""
    from grc.models import IntegrationConnection, ITAsset, NetMonSettings
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from grc.modules.db_health.service import _asset_for, target_host
    out: Dict[str, List[Target]] = {}
    for slug in slugs:
        db = open_session(slug)
        try:
            by_asset: Dict[Tuple[int, int], Target] = {}
            for a in db.query(ITAsset.id, ITAsset.tenant_id, ITAsset.name, ITAsset.ip_address, ITAsset.known_ips).all():
                t = by_asset.setdefault((a.tenant_id, a.id), Target(slug, a.tenant_id, a.id, a.name))
                for ip in {a.ip_address, *(a.known_ips or [])}:
                    if ip:
                        out.setdefault(str(ip).split("/")[0].strip(), []).append(t)
            for row in db.query(NetMonSettings).all():
                for aid in (row.data or {}).get("proxy_sources") or []:
                    t = by_asset.get((row.tenant_id, aid))
                    if t is not None:
                        t.proxy = True
            for c in db.query(IntegrationConnection).filter(IntegrationConnection.integration_type == "snmp_v2c",
                                                            IntegrationConnection.is_active.is_(True)).all():
                try:
                    creds = resolve_credentials_for_connection(c)
                except Exception:  # noqa: BLE001 - a broken login must not stop the receiver
                    continue
                host = target_host(c, creds)
                asset = _asset_for(db, c.tenant_id, host)
                if asset is None:
                    continue
                t = by_asset.get((c.tenant_id, asset.id))
                if t is not None and creds.get("snmp_community") and (creds.get("snmp_version") or "v2c") != "v3":
                    t.communities.append(str(creds["snmp_community"]))
                u = users_from_creds(creds) if t is not None else None
                if u is not None:
                    t.v3_users.append(u)
        except Exception:  # noqa: BLE001
            logger.exception("netmon receiver: could not read tenant %s", slug)
        finally:
            db.close()
    for ip, ts in out.items():   # one device listed twice (ip_address and known_ips) is not ambiguity
        uniq = {(t.slug, t.tenant_id, t.asset_id): t for t in ts}
        out[ip] = list(uniq.values())
    ambiguous = sum(len({(t.slug, t.tenant_id) for t in ts}) > 1 for ts in out.values())
    return out, ambiguous


def route(directory: Dict[str, List[Target]], ip: str, pinned: Optional[str] = None) -> Optional[Target]:
    """The one device this sender is. Overlapping private ranges across tenants are ambiguous: dropped unless
    NETMON_TENANT_SLUG pins the receiver to one tenant."""
    ts = directory.get(ip) or []
    if pinned:
        ts = [t for t in ts if t.slug == pinned]
    tenants = {(t.slug, t.tenant_id) for t in ts}
    return ts[0] if len(tenants) == 1 else None


# ─── what each message does (tested) ─────────────────────────────────────────

def _is_v3(data: bytes) -> bool:
    try:
        tag, msg, _ = _read_tlv(data, 0)
    except (ValueError, IndexError):
        return False
    return tag == 0x30 and msg[:3] == b"\x02\x01\x03"


def decode_trap(data: bytes, t: Optional[Target], v3: V3) -> Tuple[Optional[Dict[str, Any]], str, Optional[bytes]]:
    """One trap datagram from a known sender -> (parsed trap | None, outcome, reply to send | None).
    Outcome is "ok" or the stats counter to bump (bad, bad_community, v3_unknown_user, v3_bad_auth,
    v3_time_window, v3_decrypt, discovery). Informs get their acknowledgement as the reply."""
    if t is None:
        return None, "unknown_sender", None
    if _is_v3(data):
        got, outcome, reply = v3.handle(data, t.v3_users)
        if got is None:
            return None, outcome, reply
        parsed = trap_from_pdu(got[0], got[1], "v3")
        return (parsed, "ok", reply) if parsed else (None, "bad", None)
    parsed = parse_trap(data)
    if parsed is None:
        return None, "bad", None
    if t.communities and parsed["community"] not in t.communities:
        return None, "bad_community", None
    return parsed, "ok", inform_ack(data) if parsed.get("inform") else None


def _if_name(db, tid: int, asset_id: int, if_index: Optional[int], fallback: Optional[str]) -> Optional[str]:
    if fallback:
        return fallback
    if if_index is None:
        return None
    from grc.models import NetIfSample
    r = (db.query(NetIfSample.if_name).filter(NetIfSample.tenant_id == tid, NetIfSample.asset_id == asset_id,
                                              NetIfSample.if_index == if_index).order_by(NetIfSample.id.desc()).first())
    return r[0] if r else f"ifIndex {if_index}"


def apply_trap(db, t: Target, ip: str, trap: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Store the trap and raise / clear the alarm it means. Caller commits."""
    from grc.models import NetEvent
    now = now or datetime.utcnow()
    tid, name = t.tenant_id, trap["name"]
    sev, alarm = "info", None
    common = dict(source="trap", asset_id=t.asset_id, now=now)
    if name in ("linkDown", "linkUp"):
        ifn = _if_name(db, tid, t.asset_id, trap.get("if_index"), trap.get("if_name"))
        key = f"link:{t.asset_id}:{alarms.if_key(ifn)}"
        if name == "linkDown":
            sev = "major"
            alarm = alarms.raise_alarm(db, tid, key, kind="link_down", severity="major", title=f"Link down: {t.name} {ifn}",
                                       if_name=ifn, detail={"via": "SNMP trap"}, **common)
        else:
            alarm = alarms.clear_alarm(db, tid, key, reason="linkUp trap received", now=now)
    elif name in ("coldStart", "warmStart"):
        sev = "warning"
        alarm = alarms.raise_alarm(db, tid, f"restart:a{t.asset_id}", kind="restart", severity="warning",
                                   title=f"{t.name} restarted ({'power cycle' if name == 'coldStart' else 'reload'})",
                                   detail={"via": "SNMP trap"}, **common)
    elif name == "authenticationFailure":
        sev = "minor"
        alarm = alarms.raise_alarm(db, tid, f"snmpauth:a{t.asset_id}", kind="trap", severity="minor",
                                   title=f"SNMP authentication failure on {t.name} (wrong community / credentials used)",
                                   **common)
    db.add(NetEvent(tenant_id=tid, ts=now, kind="trap", source_ip=ip, asset_id=t.asset_id, severity=sev, name=name[:200],
                    message=f"{name}" + (f" on {trap.get('if_name') or trap.get('if_index')}" if trap.get("if_index") or trap.get("if_name") else ""),
                    raw={k: trap.get(k) for k in ("version", "trap_oid", "varbinds", "agent_addr")},
                    alarm_id=getattr(alarm, "id", None)))
    return {"severity": sev, "alarm": getattr(alarm, "id", None)}


def apply_syslog(db, t: Target, ip: str, msg: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Store the syslog line; severity 0-2 (emergency / alert / critical) and link up/down lines become alarms."""
    from grc.models import NetEvent
    now = now or datetime.utcnow()
    tid = t.tenant_id
    sev = _EVENT_SEV.get(msg["severity"], "info")
    alarm = None
    link = msg.get("link")
    common = dict(source="syslog", asset_id=t.asset_id, now=now)
    if link:
        key = f"link:{t.asset_id}:{alarms.if_key(link['if_name'])}"
        if link["up"]:
            alarm = alarms.clear_alarm(db, tid, key, reason="syslog: link up", now=now)
        else:
            alarm = alarms.raise_alarm(db, tid, key, kind="link_down", severity="major", title=f"Link down: {t.name} {link['if_name']}",
                                       if_name=link["if_name"], detail={"via": "syslog"}, **common)
            sev = "major"
    elif msg["severity"] <= 2:
        tag = (msg.get("tag") or "message")[:80]
        alarm = alarms.raise_alarm(db, tid, f"syslog:a{t.asset_id}:{tag}", kind="syslog",
                                   severity="critical" if msg["severity"] <= 1 else "major",
                                   title=f"{t.name}: {msg['message'][:200]}", detail={"tag": tag, "level": msg["level"]}, **common)
    db.add(NetEvent(tenant_id=tid, ts=now, kind="syslog", source_ip=ip, asset_id=t.asset_id, severity=sev,
                    name=(msg.get("tag") or msg["level"])[:200], message=msg["message"],
                    raw={k: msg.get(k) for k in ("facility", "severity", "level", "host")}, alarm_id=getattr(alarm, "id", None)))
    return {"severity": sev, "alarm": getattr(alarm, "id", None)}


# ─── the process ─────────────────────────────────────────────────────────────

class Receiver:
    def __init__(self):
        from grc.db import open_tenant_session
        self.open_session = open_tenant_session
        self.pinned = os.environ.get("NETMON_TENANT_SLUG") or None
        self.directory: Dict[str, List[Target]] = {}
        self.refreshed = 0.0
        self.q: "queue.Queue[Tuple[str, bytes, str, int]]" = queue.Queue(maxsize=20000)
        self.buckets: Dict[str, List[float]] = {}
        self.v3 = V3()
        self.send = lambda data, addr: None          # set by _serve: reply on the trap socket (inform acks, v3 reports)
        self.proxy = ProxyAggregator()
        self.proxy_flushed = time.time()
        self.stats = {"proxy_ai": 0, "proxy_dropped": 0, "received": 0, "unknown_sender": 0, "ambiguous": 0, "bad": 0, "rate_limited": 0, "bad_community": 0, "stored": 0,
                      "v3_unknown_user": 0, "v3_bad_auth": 0, "v3_time_window": 0, "v3_decrypt": 0, "discovery": 0, "acked": 0}

    def slugs(self) -> List[str]:
        from grc.db import MasterSession
        from grc.models import Tenant as MasterTenant
        if self.pinned:
            return [self.pinned]
        m = MasterSession()
        try:
            return [s for (s,) in m.query(MasterTenant.slug).filter(MasterTenant.is_active.is_(True)).all()]
        finally:
            m.close()

    def refresh(self) -> None:
        self.directory, amb = build_directory(self.slugs(), self.open_session)
        self.stats["ambiguous"] = amb
        self.refreshed = time.time()
        logger.info("netmon receiver: %d sender addresses known (%d ambiguous across tenants)", len(self.directory), amb)

    def allowed(self, ip: str, limit: int = MAX_PER_SOURCE_PER_SEC) -> bool:
        now = time.time()
        b = [x for x in self.buckets.get(ip, []) if x > now - 1]
        if len(b) >= limit:
            self.buckets[ip] = b
            return False
        b.append(now)
        self.buckets[ip] = b
        return True

    def offer(self, kind: str, data: bytes, ip: str, port: int = 0) -> None:
        self.stats["received"] += 1
        t = route(self.directory, ip, self.pinned) if kind == "syslog" else None
        if not self.allowed(ip, PROXY_MAX_PER_SOURCE_PER_SEC if t is not None and t.proxy else MAX_PER_SOURCE_PER_SEC):
            self.stats["rate_limited"] += 1
            return
        try:
            self.q.put_nowait((kind, data, ip, port))
        except queue.Full:
            self.stats["rate_limited"] += 1

    def work(self) -> None:
        while True:
            try:
                kind, data, ip, port = self.q.get(timeout=5)
            except queue.Empty:
                kind, data, ip, port = None, b"", "", 0     # idle: still flush the proxy sums on time
            try:
                if time.time() - self.refreshed > REFRESH_SECONDS:
                    self.refresh()
                if kind is not None:
                    self.handle(kind, data, ip, port)
                if time.time() - self.proxy_flushed > PROXY_FLUSH_SECONDS:
                    self.flush_proxy()
            except Exception:  # noqa: BLE001
                logger.exception("netmon receiver: failed to process a %s from %s", kind, ip)

    def flush_proxy(self) -> None:
        self.proxy_flushed = time.time()
        flush_proxy_usage(self.proxy, self.open_session)

    def take_proxy_line(self, t: Target, text: str) -> bool:
        """A proxy source's access-log line: AI -> summed for the next flush, anything else -> dropped. False when
        the line is not an access-log line (then it is an ordinary device message)."""
        rec, key = ai_hit(text)
        if rec is None:
            return False
        if key is None:
            self.stats["proxy_dropped"] += 1
            return True
        client = route(self.directory, rec["src"], self.pinned) if rec.get("src") else None
        same = client is not None and (client.slug, client.tenant_id) == (t.slug, t.tenant_id)
        self.proxy.add(t.slug, t.tenant_id, rec, key, client.asset_id if same else None)
        self.stats["proxy_ai"] += 1
        return True

    def handle(self, kind: str, data: bytes, ip: str, port: int = 0) -> None:
        t = route(self.directory, ip, self.pinned)
        if kind == "trap":
            parsed, outcome, reply = decode_trap(data, t, self.v3)
            if reply is not None and port:
                self.send(reply, (ip, port))
                self.stats["acked"] += parsed is not None
            if parsed is None:
                self.stats[outcome] = self.stats.get(outcome, 0) + 1
                return
        else:
            parsed = parse_syslog(data)
            if parsed is None:
                self.stats["bad"] += 1
                return
            if t is None:
                self.stats["unknown_sender"] += 1
                return
            # CEF lines are read whole (the event message is cut at 4000 characters); a Squid line is the message
            if t.proxy and self.take_proxy_line(t, data.decode("utf-8", "replace") if b"CEF:" in data else parsed["message"]):
                return
        db = self.open_session(t.slug)
        try:
            (apply_trap if kind == "trap" else apply_syslog)(db, t, ip, parsed)
            db.commit()
            self.stats["stored"] += 1
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, rx: Receiver, kind: str):
        self.rx, self.kind = rx, kind

    def connection_made(self, transport) -> None:
        if self.kind == "trap":
            loop = asyncio.get_running_loop()
            self.rx.send = lambda data, addr: loop.call_soon_threadsafe(transport.sendto, data, addr)

    def datagram_received(self, data: bytes, addr) -> None:
        self.rx.offer(self.kind, data, addr[0], addr[1])


async def _serve(rx: Receiver) -> None:
    loop = asyncio.get_running_loop()
    bind = os.environ.get("NETMON_BIND", "0.0.0.0")
    ports = {"trap": int(os.environ.get("NETMON_TRAP_PORT", "162")), "syslog": int(os.environ.get("NETMON_SYSLOG_PORT", "514"))}
    for kind, port in ports.items():
        await loop.create_datagram_endpoint(lambda k=kind: _Proto(rx, k), local_addr=(bind, port))
        logger.info("netmon receiver: listening for %s on udp %s:%d", kind, bind, port)
    while True:
        await asyncio.sleep(60)
        logger.info("netmon receiver stats: %s", rx.stats)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rx = Receiver()
    rx.refresh()
    logger.info("netmon receiver: SNMPv3 engine ID for informs %s (set NETMON_ENGINE_ID to fix it)", rx.v3.engine.hex())
    threading.Thread(target=rx.work, name="netmon-writer", daemon=True).start()
    asyncio.run(_serve(rx))


if __name__ == "__main__":
    main()
