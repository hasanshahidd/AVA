"""Interface poller: every 5 minutes, read each SNMP device's port counters (read-only GETNEXT walks), turn the
change since the last poll into traffic / utilization / error rates, and raise or clear alarms:

- device does not answer           -> "unreachable" (critical)
- enabled port goes down           -> "link_down" (major) when it was up before, or it is an uplink on the map
- port busy over the warn / crit % -> "utilization" (warning / major) after N consecutive polls
- errors over err_pct of packets   -> "errors" (minor)

Devices = the SNMP logins of DB & Device Health (same credentials, nothing new to configure).
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import alarms

logger = logging.getLogger(__name__)

IF = "1.3.6.1.2.1.2.2.1"        # ifTable entry
IFX = "1.3.6.1.2.1.31.1.1.1"    # ifXTable entry (64-bit counters, names, Mbps speed)
COLS = {
    "name": IFX + ".1", "alias": IFX + ".18", "descr": IF + ".2", "admin": IF + ".7", "oper": IF + ".8",
    "high_speed": IFX + ".15", "speed": IF + ".5",
    "hc_in": IFX + ".6", "hc_out": IFX + ".10", "hc_in_pkts": IFX + ".7", "hc_out_pkts": IFX + ".11",
    "in": IF + ".10", "out": IF + ".16", "in_pkts": IF + ".11", "out_pkts": IF + ".17",
    "in_err": IF + ".14", "out_err": IF + ".20",
}
SNMP_TYPES = ("snmp_v2c",)       # the integration type DB & Device Health uses for v2c and v3 devices
WRAP32 = 2 ** 32


# ─── pure maths (tested) ─────────────────────────────────────────────────────

def _delta(cur: Optional[float], prev: Optional[float], hc: bool) -> Optional[float]:
    if cur is None or prev is None:
        return None
    d = cur - prev
    if d < 0:
        return None if hc else d + WRAP32      # 64-bit going backwards = counter reset, not a wrap
    return d


def rates(prev: Optional[Dict[str, Any]], cur: Dict[str, Any], seconds: float) -> Dict[str, Optional[float]]:
    """bps / utilization % / error % between two samples. Nones when there is no valid previous sample
    (first poll, device rebooted, counters reset, clock went backwards)."""
    out: Dict[str, Optional[float]] = {"in_bps": None, "out_bps": None, "in_util": None, "out_util": None, "err_pct": None}
    if not prev or seconds <= 0 or seconds > 3600:
        return out
    if prev.get("uptime") is not None and cur.get("uptime") is not None and cur["uptime"] < prev["uptime"]:
        return out                                  # rebooted: counters started again from zero
    hc = bool(cur.get("hc"))
    din = _delta(cur.get("in_octets"), prev.get("in_octets"), hc)
    dout = _delta(cur.get("out_octets"), prev.get("out_octets"), hc)
    if din is not None:
        out["in_bps"] = din * 8 / seconds
    if dout is not None:
        out["out_bps"] = dout * 8 / seconds
    speed = cur.get("speed_bps") or 0
    if speed > 0:
        for d in ("in", "out"):
            if out[f"{d}_bps"] is not None:
                out[f"{d}_util"] = round(min(100.0, out[f"{d}_bps"] * 100 / speed), 2)
    dpk = [_delta(cur.get(k), prev.get(k), hc) for k in ("in_pkts", "out_pkts")]
    der = [_delta(cur.get(k), prev.get(k), False) for k in ("in_errors", "out_errors")]   # error counters are 32-bit
    if all(x is not None for x in dpk + der):
        total = sum(dpk) + sum(der)
        out["err_pct"] = round(sum(der) * 100 / total, 3) if total > 0 else 0.0
    return out


def read_interfaces(client) -> Tuple[Optional[float], List[Dict[str, Any]]]:
    """Walk the interface columns -> (uptime seconds, one dict per interface with raw counters)."""
    from grc.modules.db_health.snmp_checks import ENGINE_TIME, UPTIME
    t = client.get(ENGINE_TIME)
    uptime = float(t) if isinstance(t, int) else None
    if uptime is None:
        ticks = client.get(UPTIME)
        uptime = ticks / 100.0 if isinstance(ticks, int) else None
    cols = {k: client.walk(oid) for k, oid in COLS.items()}
    if not cols["descr"]:
        raise RuntimeError("the device answered but its interface table came back empty (SNMP view restriction?)")
    out = []
    for idx, descr in cols["descr"].items():
        if not str(idx).isdigit():
            continue
        hc = idx in cols["hc_in"] and idx in cols["hc_out"]

        def num(k: str) -> Optional[float]:
            v = cols[k].get(idx)
            return float(v) if isinstance(v, int) else None
        hs = num("high_speed")
        speed = hs * 1_000_000 if hs else num("speed")
        out.append({
            "if_index": int(idx), "if_name": (cols["name"].get(idx) or descr or str(idx))[:120],
            "if_alias": (cols["alias"].get(idx) or None) and str(cols["alias"][idx])[:200],
            "admin_up": cols["admin"].get(idx) == 1 if idx in cols["admin"] else None,
            "oper_up": cols["oper"].get(idx) == 1 if idx in cols["oper"] else None,
            "speed_bps": speed, "hc": hc, "uptime": uptime,
            "in_octets": num("hc_in") if hc else num("in"), "out_octets": num("hc_out") if hc else num("out"),
            "in_pkts": (num("hc_in_pkts") if hc and idx in cols["hc_in_pkts"] else num("in_pkts")),
            "out_pkts": (num("hc_out_pkts") if hc and idx in cols["hc_out_pkts"] else num("out_pkts")),
            "in_errors": num("in_err"), "out_errors": num("out_err"),
        })
    return uptime, out


# ─── one device ──────────────────────────────────────────────────────────────

def _latest(db: Session, conn_id: int) -> Dict[int, Any]:
    from grc.models import NetIfSample
    sub = (db.query(NetIfSample.if_index, func.max(NetIfSample.id).label("mid"))
           .filter(NetIfSample.connection_id == conn_id).group_by(NetIfSample.if_index).subquery())
    rows = db.query(NetIfSample).join(sub, NetIfSample.id == sub.c.mid).all()
    return {r.if_index: r for r in rows}


def _recent_util(db: Session, conn_id: int, if_index: int, n: int) -> List[float]:
    from grc.models import NetIfSample
    rows = (db.query(NetIfSample.in_util, NetIfSample.out_util).filter(NetIfSample.connection_id == conn_id,
                                                                       NetIfSample.if_index == if_index)
            .order_by(NetIfSample.id.desc()).limit(n).all())
    return [max(a or 0, b or 0) for a, b in rows if a is not None or b is not None]


def _uplinks(net: Optional[Dict[str, Any]], asset_id: Optional[int]) -> str:
    """Port names of this device that the map shows as links to other devices (measured / declared)."""
    if not net or not asset_id:
        return ""
    me = f"a{asset_id}"
    return " ".join(p for e in net.get("edges", []) if me in (e["source"], e["target"]) and e.get("kind") != "inferred"
                    for p in (e.get("ports") or []))


def _fmt_bps(v: Optional[float]) -> str:
    if v is None:
        return "—"
    for unit, div in (("Gbps", 1e9), ("Mbps", 1e6), ("kbps", 1e3)):
        if v >= div:
            return f"{v / div:.1f} {unit}"
    return f"{v:.0f} bps"


def poll_connection(db: Session, conn, cfg: Dict[str, Any], net: Optional[Dict[str, Any]] = None,
                    now: Optional[datetime] = None, client=None) -> Dict[str, Any]:
    """Poll one SNMP login, store samples, raise / clear its alarms. Never raises for device-side failures."""
    from grc.models import NetIfSample
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from grc.modules.db_health.service import _asset_for, guard, target_host
    now = now or datetime.utcnow()
    tid = conn.tenant_id
    creds = resolve_credentials_for_connection(conn) if client is None else {}
    host = target_host(conn, creds) if client is None else conn.console_url
    asset = _asset_for(db, tid, host)
    asset_id = asset.id if asset else None
    dev = (asset.name if asset else None) or conn.connection_name or host or f"device {conn.id}"
    down_key = f"down:a{asset_id}" if asset_id else f"down:c{conn.id}"
    try:
        if client is None:
            from grc.modules.db_health.snmp_checks import connect
            guard(conn, creds)
            client = connect(creds)
        uptime, ifaces = read_interfaces(client)
    except Exception as exc:  # noqa: BLE001 - unreachable / auth / timeout: that IS the finding
        msg = str(exc)[:300]
        alarms.raise_alarm(db, tid, down_key, kind="unreachable", source="poll", severity="critical",
                           title=f"{dev} is not answering SNMP", asset_id=asset_id, connection_id=conn.id,
                           detail={"error": msg, "host": host}, now=now,
                           notify=False)   # notified after correlation, so symptoms of an upstream outage stay quiet
        db.commit()
        return {"connection_id": conn.id, "ok": False, "error": msg}
    alarms.clear_alarm(db, tid, down_key, reason="device answers again", now=now)

    prev = _latest(db, conn.id)
    uplinks = _uplinks(net, asset_id)
    warn, crit, need = float(cfg["util_warn"]), float(cfg["util_crit"]), int(cfg["util_samples"])
    raised = 0
    for f in ifaces:
        p = prev.get(f["if_index"])
        pdict = None if p is None else {k: getattr(p, k) for k in ("uptime", "in_octets", "out_octets", "in_pkts",
                                                                   "out_pkts", "in_errors", "out_errors")}
        secs = (now - p.ts).total_seconds() if p is not None else 0
        r = rates(pdict, f, secs)
        db.add(NetIfSample(tenant_id=tid, connection_id=conn.id, asset_id=asset_id, ts=now, **f, **r))
        name = f["if_name"]
        base = f"{asset_id or 'c' + str(conn.id)}:{alarms.if_key(name)}"
        label = f"{dev} {name}" + (f" ({f['if_alias']})" if f.get("if_alias") else "")
        common = dict(source="poll", asset_id=asset_id, connection_id=conn.id, if_name=name, now=now)

        # link state: only enabled ports; an unused access port that was never up is not a problem
        if f["admin_up"] and f["oper_up"] is False and ((p is not None and p.oper_up) or name in uplinks):
            alarms.raise_alarm(db, tid, f"link:{base}", kind="link_down", severity="major",
                               title=f"Link down: {label}", detail={"uplink": name in uplinks}, **common)
            raised += 1
        elif f["oper_up"] or f["admin_up"] is False:
            alarms.clear_alarm(db, tid, f"link:{base}", reason="link is up" if f["oper_up"] else "port disabled by an operator", now=now)

        util = max(r["in_util"] or 0, r["out_util"] or 0) if r["in_util"] is not None or r["out_util"] is not None else None
        if util is not None:
            hist = [util] + _recent_util(db, conn.id, f["if_index"], need - 1) if need > 1 else [util]
            over = lambda t: len(hist) >= need and all(u >= t for u in hist[:need])   # noqa: E731
            if over(crit) or over(warn):
                sev = "major" if over(crit) else "warning"
                alarms.raise_alarm(db, tid, f"util:{base}", kind="utilization", severity=sev,
                                   title=f"{'Saturated' if sev == 'major' else 'Busy'} link: {label} at {util:.0f}%",
                                   detail={"util_pct": util, "in_bps": r["in_bps"], "out_bps": r["out_bps"],
                                           "in": _fmt_bps(r["in_bps"]), "out": _fmt_bps(r["out_bps"]), "speed_bps": f["speed_bps"]},
                                   **common)
                raised += 1
            elif util < warn:
                alarms.clear_alarm(db, tid, f"util:{base}", reason=f"utilization back to {util:.0f}%", now=now)

        if r["err_pct"] is not None:
            if r["err_pct"] >= float(cfg["err_pct"]):
                alarms.raise_alarm(db, tid, f"err:{base}", kind="errors", severity="minor",
                                   title=f"Interface errors: {label} at {r['err_pct']:.2f}% of packets",
                                   detail={"err_pct": r["err_pct"]}, **common)
                raised += 1
            else:
                alarms.clear_alarm(db, tid, f"err:{base}", reason="error rate back to normal", now=now)
    try:   # vendor driver: CPU / memory, wireless, VLAN / STP / routes (netmon/devstate.py)
        from .devstate import update
        update(db, conn, asset, client, cfg, {f["if_index"]: f["if_name"] for f in ifaces}, dev, now)
    except Exception:  # noqa: BLE001 - extras never fail the interface poll
        logger.exception("netmon device state failed for connection %s", conn.id)
    db.commit()
    return {"connection_id": conn.id, "ok": True, "interfaces": len(ifaces), "alarms": raised, "uptime": uptime}


def poll_tenant(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Poll every active SNMP login of one tenant, then link symptoms to their root cause."""
    from grc.models import IntegrationConnection
    cfg = alarms.settings(db, tid)
    if not cfg.get("enabled", True):
        return {"skipped": "network monitoring is off"}
    conns = db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id == tid,
                                                   IntegrationConnection.integration_type.in_(SNMP_TYPES),
                                                   IntegrationConnection.is_active.is_(True)).all()
    from grc.modules.netsvc.sites import remote_connection_ids
    remote = remote_connection_ids(db, tid, conns)       # polled by their site's branch collector instead
    conns = [c for c in conns if c.id not in remote]
    if not conns:
        return {"devices": 0, "remote": len(remote)}
    net = None
    try:
        from grc.modules.network_map.service import build
        net = build(db, [tid])
    except Exception:  # noqa: BLE001 - the map only sharpens uplink detection and root cause
        logger.exception("network map unavailable for netmon tenant %s", tid)
    out = [poll_connection(db, c, cfg, net, now) for c in conns]
    try:
        alarms.correlate(db, tid, net)
        alarms.notify_pending(db, tid, now)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("netmon root-cause correlation failed for tenant %s", tid)
    return {"devices": len(out), "unreachable": sum(not r["ok"] for r in out)}
