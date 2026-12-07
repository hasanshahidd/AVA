"""Alarm lifecycle for network monitoring.

raise_alarm / clear_alarm are the only writers used by the poller and the trap / syslog receiver:
- one alarm per `key` while it is not resolved (a repeat bumps count + last_seen, never a second row);
- an alarm that clears and comes back within FLAP_WINDOW reopens the same row (count shows the flapping);
- inside a maintenance window it is recorded but nobody is notified;
- `correlate` marks "device unreachable" alarms whose upstream device is itself down as symptoms of that
  root cause (root_cause_id): one notification for the cause, not one per device behind it.
Humans: acknowledge, assign, comment, open a Help Desk ticket, resolve.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SEVERITIES = ["critical", "major", "minor", "warning", "info"]
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
ACTIVE = ("open", "acknowledged")
FLAP_WINDOW = timedelta(minutes=15)
RENOTIFY_AFTER = timedelta(minutes=30)   # a flapping alarm notifies at most this often

DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "util_warn": 80.0,          # % of link speed, in or out
    "util_crit": 95.0,
    "util_samples": 2,          # consecutive polls over the line before it alarms (one burst is not a problem)
    "err_pct": 1.0,             # interface errors as % of packets
    "cpu_pct": 90.0,            # device CPU / memory % (vendor driver), two polls in a row
    "mem_pct": 90.0,
    "notify": {"emails": [], "slack": None, "teams": None, "webhook": None, "in_app_user_ids": [],
               "min_severity": "major", "on_resolve": True,
               # SMS / Telegram / WhatsApp: grc/modules/netmon/channels.py (secrets masked like the webhook URLs)
               "sms": None, "telegram": None, "whatsapp_to": []},
    "event_retention_days": 14,
    "sample_retention_days": 7,
    "flow_retention_days": 7,   # NetFlow / IPFIX / sFlow buckets (grc/modules/netflow)
    "hourly_retention_days": 90,    # hourly rollups of samples + flows (grc/modules/netmon/rollup.py)
    "daily_retention_days": 730,    # daily rollups
    # web proxies whose syslog is an access log: only AI-service lines are kept, as per-user daily aggregates
    # (AI Discovery, grc/modules/netflow/proxy_parse.py); every other access line is dropped, never stored
    "proxy_sources": [],
}
MAX_PROXY_SOURCES = 50


def _proxy_sources(db: Session, tid: int, v: Any) -> List[int]:
    """Validated list of this tenant's asset ids flagged as proxy log sources."""
    from grc.models import ITAsset
    if not isinstance(v, list) or len(v) > MAX_PROXY_SOURCES:
        raise ValueError(f"Proxy log sources must be a list of at most {MAX_PROXY_SOURCES} devices")
    if any(isinstance(x, bool) or not str(x).strip().isdigit() for x in v):
        raise ValueError("Proxy log sources must be device ids")
    ids = sorted({int(x) for x in v})
    found = {i for (i,) in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(ids or [-1])).all()}
    if set(ids) - found:
        raise ValueError("A proxy log source is not a device in this workspace")
    return ids


_IF_PREFIX = [("tengigabitethernet", "te"), ("twentyfivegige", "twe"), ("fortygigabitethernet", "fo"),
              ("hundredgige", "hu"), ("gigabitethernet", "gi"), ("fastethernet", "fa"), ("port-channel", "po"),
              ("ethernet", "eth"), ("vlan", "vl")]


def if_key(name: Optional[str]) -> str:
    """One spelling per port for alarm keys: SNMP ifName says Gi1/0/3, syslog says GigabitEthernet1/0/3."""
    n = (name or "").strip().lower().replace(" ", "")
    for long, short in _IF_PREFIX:
        if n.startswith(long):
            return short + n[len(long):]
    return n


# ─── settings ────────────────────────────────────────────────────────────────

def settings(db: Session, tid: int) -> Dict[str, Any]:
    from grc.models import NetMonSettings
    row = db.query(NetMonSettings).filter(NetMonSettings.tenant_id == tid).first()
    data = dict(row.data or {}) if row else {}
    out = {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}
    from .channels import with_defaults
    out["notify"] = with_defaults({**DEFAULTS["notify"], **(data.get("notify") or {})})
    return out


def save_settings(db: Session, tid: int, new: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
    from grc.models import NetMonSettings
    from grc.modules.db_health.alerts import unmask
    from . import channels
    cur = settings(db, tid)
    merged = dict(cur)
    for k in ("enabled", "util_warn", "util_crit", "util_samples", "err_pct", "cpu_pct", "mem_pct", "event_retention_days",
              "sample_retention_days", "flow_retention_days", "hourly_retention_days", "daily_retention_days"):
        if k in new and new[k] is not None:
            merged[k] = new[k]
    if new.get("proxy_sources") is not None:
        merged["proxy_sources"] = _proxy_sources(db, tid, new["proxy_sources"])
    if "notify" in new and isinstance(new["notify"], dict):
        # masked webhook URLs sent back unchanged keep the stored secret
        merged["notify"] = {**cur["notify"], **channels.unmask(unmask(new["notify"], cur["notify"]), cur["notify"])}
    merged["notify"] = channels.validate(merged["notify"])
    if not 0 < float(merged["util_warn"]) <= float(merged["util_crit"]) <= 100:
        raise ValueError("Utilization thresholds must be 0 < warning <= critical <= 100")
    if not (0 < float(merged["cpu_pct"]) <= 100 and 0 < float(merged["mem_pct"]) <= 100):
        raise ValueError("CPU and memory thresholds must be between 1 and 100 %")
    if not 1 <= int(merged["util_samples"]) <= 12:
        raise ValueError("Consecutive polls must be between 1 and 12")
    if not 1 <= int(merged["flow_retention_days"]) <= 90:
        raise ValueError("Traffic history must be kept between 1 and 90 days")
    if not 7 <= int(merged["hourly_retention_days"]) <= 400:
        raise ValueError("Hourly history must be kept between 7 and 400 days")
    if not 30 <= int(merged["daily_retention_days"]) <= 1830:
        raise ValueError("Daily history must be kept between 30 days and 5 years")
    if merged["notify"].get("min_severity") not in SEVERITIES:
        raise ValueError("Unknown severity")
    for k in ("slack", "teams", "webhook"):
        url = merged["notify"].get(k)
        if url and not str(url).startswith("https://"):
            raise ValueError(f"The {k} URL must start with https://")
    row = db.query(NetMonSettings).filter(NetMonSettings.tenant_id == tid).first()
    if row is None:
        row = NetMonSettings(tenant_id=tid, data={})
        db.add(row)
    row.data, row.updated_at, row.updated_by = merged, datetime.utcnow(), by
    db.commit()
    return public_settings(merged)


def public_settings(s: Dict[str, Any]) -> Dict[str, Any]:
    from grc.modules.db_health.alerts import mask_url
    from .channels import mask
    n = mask(s["notify"])
    for k in ("slack", "teams", "webhook"):
        n[k] = mask_url(n.get(k))
    return {**s, "notify": n}


# ─── maintenance ─────────────────────────────────────────────────────────────

def active_windows(db: Session, tid: int, now: Optional[datetime] = None) -> List[Any]:
    from grc.models import NetMaintenance
    now = now or datetime.utcnow()
    return [w for w in db.query(NetMaintenance).filter(NetMaintenance.tenant_id == tid, NetMaintenance.starts_at <= now,
                                                         NetMaintenance.ends_at > now).all()
            if not w.ended_early_at]


def in_maintenance(db: Session, tid: int, asset_id: Optional[int], now: Optional[datetime] = None) -> bool:
    return any(not w.asset_ids or (asset_id is not None and asset_id in (w.asset_ids or []))
               for w in active_windows(db, tid, now))


# ─── raise / clear ───────────────────────────────────────────────────────────

def _active(db: Session, tid: int, key: str):
    from grc.models import NetAlarm
    return (db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.key == key, NetAlarm.state.in_(ACTIVE))
            .order_by(NetAlarm.id.desc()).first())


def raise_alarm(db: Session, tid: int, key: str, *, kind: str, source: str, severity: str, title: str,
                asset_id: Optional[int] = None, connection_id: Optional[int] = None, if_name: Optional[str] = None,
                detail: Optional[Dict[str, Any]] = None, now: Optional[datetime] = None, notify: bool = True):
    """Open (or refresh) the alarm for `key`. Returns the row. Caller commits."""
    from grc.models import NetAlarm
    now = now or datetime.utcnow()
    a = _active(db, tid, key)
    fresh = False
    if a is None:
        recent = (db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.key == key, NetAlarm.state == "resolved",
                                            NetAlarm.resolved_at >= now - FLAP_WINDOW)
                  .order_by(NetAlarm.id.desc()).first())
        if recent is not None:                      # flapping: reopen the same alarm
            a = recent
            a.state, a.resolved_at, a.resolved_by = "open", None, None
            a.acked_at = a.acked_by = None
            a.count = (a.count or 1) + 1
            a.detail = {**(a.detail or {}), "flapping": True}
        else:
            a = NetAlarm(tenant_id=tid, key=key, kind=kind, source=source, severity=severity, title=title[:300],
                         detail=detail or {}, asset_id=asset_id, connection_id=connection_id, if_name=if_name,
                         first_seen=now, last_seen=now, count=1, comments=[])
            db.add(a)
            fresh = True
    else:
        a.count = (a.count or 1) + (0 if source == "poll" else 1)   # a poll re-seeing it is the same occurrence
    escalated = not fresh and SEV_RANK.get(severity, 9) < SEV_RANK.get(a.severity, 9)
    a.severity = severity if (fresh or escalated or source == "poll") else a.severity
    a.title, a.last_seen = title[:300], now
    if detail:
        a.detail = {**(a.detail or {}), **detail}
    a.in_maintenance = in_maintenance(db, tid, asset_id, now)
    db.flush()
    if notify and (fresh or escalated or a.notified_at is None or a.notified_at < now - RENOTIFY_AFTER):
        _notify(db, tid, a, "raised" if not escalated else "escalated", now)
    return a


def clear_alarm(db: Session, tid: int, key: str, *, reason: str = "condition cleared", now: Optional[datetime] = None):
    """Auto-resolve the active alarm for `key` (if any) and its symptoms. Caller commits."""
    a = _active(db, tid, key)
    if a is None:
        return None
    _resolve(db, tid, a, "auto", reason, now or datetime.utcnow())
    return a


def _resolve(db: Session, tid: int, a, by: str, note: Optional[str], now: datetime) -> None:
    from grc.models import NetAlarm
    a.state, a.resolved_at, a.resolved_by = "resolved", now, by
    if note:
        a.comments = [*(a.comments or []), {"at": now.isoformat() + "Z", "by": by, "text": note}]
    for child in db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.root_cause_id == a.id,
                                           NetAlarm.state.in_(ACTIVE)).all():
        child.root_cause_id = None                  # re-judged on the next poll: still down -> its own alarm
    db.flush()
    if a.notified_at is not None:
        _notify(db, tid, a, "resolved", now)


# ─── human actions ───────────────────────────────────────────────────────────

def acknowledge(db: Session, a, by: str, note: Optional[str] = None) -> None:
    if a.state == "resolved":
        raise ValueError("This alarm is already resolved")
    now = datetime.utcnow()
    a.state, a.acked_by, a.acked_at = "acknowledged", by, now
    if note:
        a.comments = [*(a.comments or []), {"at": now.isoformat() + "Z", "by": by, "text": note}]
    db.commit()


def resolve(db: Session, a, by: str, note: Optional[str] = None) -> None:
    if a.state == "resolved":
        raise ValueError("This alarm is already resolved")
    _resolve(db, a.tenant_id, a, by, note, datetime.utcnow())
    db.commit()


def comment(db: Session, a, by: str, text: str) -> None:
    text = (text or "").strip()
    if not text:
        raise ValueError("Comment is empty")
    a.comments = [*(a.comments or []), {"at": datetime.utcnow().isoformat() + "Z", "by": by, "text": text[:2000]}]
    db.commit()


def assign(db: Session, a, user_id: Optional[int], by: str) -> None:
    from grc.models import GRCUser
    from grc.routers.auth_router import get_user_tenants
    if user_id is None:
        a.assignee_id = a.assignee_name = None
    else:
        u = db.get(GRCUser, user_id)
        if u is None or a.tenant_id not in get_user_tenants(u, db):
            raise ValueError("That user is not a member of this workspace")
        a.assignee_id, a.assignee_name = u.id, (u.display_name or u.username or u.email)
    a.comments = [*(a.comments or []), {"at": datetime.utcnow().isoformat() + "Z", "by": by,
                                        "text": f"Assigned to {a.assignee_name}" if a.assignee_name else "Unassigned"}]
    db.commit()


_TICKET_PRIORITY = {"critical": "Urgent", "major": "High", "minor": "Medium", "warning": "Low", "info": "Low"}


def open_ticket(db: Session, a, by: str) -> str:
    """Create a Help Desk incident for this alarm (once) and link it. Returns the ticket name."""
    if a.ticket:
        return a.ticket
    from grc.models import ITAsset
    from grc.modules.helpdesk_native import tickets
    asset = db.get(ITAsset, a.asset_id) if a.asset_id else None
    lines = [a.title, "", f"Severity: {a.severity}", f"First seen: {a.first_seen:%Y-%m-%d %H:%M} UTC",
             f"Occurrences: {a.count}"]
    if asset is not None:
        lines.append(f"Device: {asset.name} ({asset.ip_address or 'no IP'})")
    if a.if_name:
        lines.append(f"Interface: {a.if_name}")
    lines.append("Raised by CAIVA network monitoring (IT Asset Inventory → Network map → Alarms).")
    payload: Dict[str, Any] = {"subject": f"[Network] {a.title}"[:140], "description": "\n".join(lines), "process": "incident"}
    pr = _priority_id(db, a.tenant_id, _TICKET_PRIORITY.get(a.severity, "Medium"))
    if pr:
        payload["priority_id"] = pr
    res = tickets.create_ticket(db, a.tenant_id, payload, raised_by=by)
    name = res.get("name") or str(res.get("id") or "")
    a.ticket = name
    a.comments = [*(a.comments or []), {"at": datetime.utcnow().isoformat() + "Z", "by": by, "text": f"Help Desk ticket {name} opened"}]
    db.commit()
    return name


def _priority_id(db: Session, tid: int, label: str) -> Optional[int]:
    try:
        from grc.models import HDTicketPriority
    except ImportError:
        return None
    p = (db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.level == label,
                                           HDTicketPriority.disabled.isnot(True)).order_by(HDTicketPriority.id).first())
    return p.id if p else None


# ─── root cause ──────────────────────────────────────────────────────────────

def upstream_parents(net: Dict[str, Any]) -> Dict[str, str]:
    """node id -> the next node towards the Internet / core, from the inventory network map (BFS from the top)."""
    adj: Dict[str, List[str]] = {}
    for e in net.get("edges", []):
        adj.setdefault(e["source"], []).append(e["target"])
        adj.setdefault(e["target"], []).append(e["source"])
    kinds = {n["id"]: n.get("kind") for n in net.get("nodes", [])}
    rank = {"internet": 0, "firewall": 1, "router": 2, "switch": 3, "subnet": 4}
    starts = sorted((n for n in adj if kinds.get(n) in rank), key=lambda n: (rank[kinds[n]], n))[:1] or sorted(adj)[:1]
    parent: Dict[str, str] = {}
    seen = set(starts)
    queue = list(starts)
    while queue:
        cur = queue.pop(0)
        for nxt in sorted(adj.get(cur, []), key=lambda n: (rank.get(kinds.get(n), 9), n)):
            if nxt not in seen:
                seen.add(nxt)
                parent[nxt] = cur
                queue.append(nxt)
    return parent


def correlate(db: Session, tid: int, net: Optional[Dict[str, Any]] = None) -> int:
    """Mark unreachable-device alarms caused by an unreachable device upstream. Returns how many are symptoms."""
    from grc.models import NetAlarm
    down = {a.asset_id: a for a in db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.kind == "unreachable",
                                                             NetAlarm.state.in_(ACTIVE)).all() if a.asset_id}
    if not down:
        return 0
    links = {}
    for a in db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.kind == "link_down", NetAlarm.state.in_(ACTIVE)).all():
        links.setdefault(a.asset_id, []).append(a)
    if net is None:
        from grc.modules.network_map.service import build
        net = build(db, [tid])
    parent = upstream_parents(net)
    ports = {frozenset((e["source"], e["target"])): e.get("ports") or [] for e in net.get("edges", [])}
    n = 0
    for asset_id, alarm in down.items():
        node, cause = f"a{asset_id}", None
        hops = 0
        while node in parent and hops < 64 and cause is None:
            up = parent[node]
            up_asset = int(up[1:]) if up.startswith("a") and up[1:].isdigit() else None
            if up_asset in down:
                cause = down[up_asset]
            else:   # the uplink port on the upstream device is down
                edge_ports = {if_key(p) for pair in ports.get(frozenset((node, up)), []) for p in pair.split(" - ")}
                cause = next((l for l in links.get(up_asset, []) if l.if_name and if_key(l.if_name) in edge_ports), None)
            node, hops = up, hops + 1
        new = cause.id if cause is not None and cause.id != alarm.id else None
        if alarm.root_cause_id != new:
            alarm.root_cause_id = new
        n += new is not None
    db.flush()
    return n


# ─── notifications ───────────────────────────────────────────────────────────

def notify_pending(db: Session, tid: int, now: Optional[datetime] = None) -> int:
    """Notify active alarms raised quietly (unreachable, before correlation) that turned out to be root causes."""
    from grc.models import NetAlarm
    from .channels import flush_sms_summary
    now = now or datetime.utcnow()
    try:
        flush_sms_summary(db, tid, settings(db, tid)["notify"], now)
    except Exception:  # noqa: BLE001 - the summary text must never stop the poller
        logger.exception("network alarm SMS summary failed")
    n = 0
    for a in db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.state == "open", NetAlarm.notified_at.is_(None),
                                       NetAlarm.root_cause_id.is_(None), NetAlarm.in_maintenance.is_(False)).all():
        _notify(db, tid, a, "raised", now)
        n += a.notified_at is not None
    db.flush()
    return n


def _notify(db: Session, tid: int, a, what: str, now: datetime) -> None:
    """Send on the tenant's channels unless the alarm is a symptom, in maintenance or below the bar. Never raises."""
    try:
        if what != "resolved" and (a.root_cause_id or a.in_maintenance):
            return
        cfg = settings(db, tid)["notify"]
        if what == "resolved" and not cfg.get("on_resolve", True):
            return
        if SEV_RANK.get(a.severity, 9) > SEV_RANK.get(cfg.get("min_severity") or "major", 1):
            return
        from .channels import configured
        if not (any(cfg.get(k) for k in ("emails", "slack", "teams", "webhook", "in_app_user_ids")) or configured(cfg)):
            a.notified_at = a.notified_at or now     # "would have notified": resolve messages still pair up
            return
        verb = {"raised": "ALARM", "escalated": "ESCALATED", "resolved": "RESOLVED"}[what]
        subject = f"[CAIVA network] {verb} {a.severity.upper()}: {a.title}"[:250]
        body = "\n".join(x for x in [
            a.title, f"Severity: {a.severity}", f"State: {a.state}",
            f"Interface: {a.if_name}" if a.if_name else None,
            f"First seen: {a.first_seen:%Y-%m-%d %H:%M} UTC · occurrences: {a.count}",
            "Flapping: it cleared and came back within 15 minutes." if (a.detail or {}).get("flapping") else None,
            "Open IT Asset Inventory → Network map → Alarms in CAIVA.",
        ] if x)
        from .channels import sms_text
        _deliver(db, tid, cfg, {"subject": subject, "body": body, "severity": a.severity, "alarm_id": a.id,
                                "state": a.state, "kind": a.kind, "asset_id": a.asset_id,
                                "sms": sms_text(verb, a.severity, a.title, a.id), "at": now}, what)
        a.notified_at = now
    except Exception:  # noqa: BLE001 - a broken channel must never stop the poller
        logger.exception("network alarm notification failed (alarm %s)", getattr(a, "id", None))


def _deliver(db: Session, tid: int, cfg: Dict[str, Any], msg: Dict[str, Any], what: str, only: Optional[str] = None,
             test: bool = False) -> Dict[str, str]:
    """Send on every configured channel (or `only` one). Returns {channel: safe error} for the ones that failed."""
    from grc.modules.db_health.alerts import _post, _slack, _teams
    from . import channels
    errors: Dict[str, str] = {}
    want = lambda ch: only is None or only == ch  # noqa: E731
    if cfg.get("emails") and want("emails"):
        import html
        from grc.modules.report_scheduler import mailer
        smtp = mailer.resolve_smtp(db, tid)
        if smtp is not None:
            try:
                mailer.send_with_attachment(smtp, list(cfg["emails"]), msg["subject"], msg["body"],
                                            "<p>" + html.escape(msg["body"]).replace("\n", "<br>") + "</p>")
            except Exception as exc:  # noqa: BLE001
                logger.exception("network alarm email failed")
                errors["emails"] = f"The mail server refused the message ({type(exc).__name__})."
        else:
            logger.warning("network alarm email skipped: SMTP not configured for tenant %s", tid)
            errors["emails"] = "No mail server is set up for this workspace (Administration → Email)."
    hooks = {"webhook": {k: v for k, v in msg.items() if k != "at"}, "slack": _slack({"event": "recovered" if what == "resolved" else "alert", **msg}),
             "teams": _teams({"event": "recovered" if what == "resolved" else "alert", **msg})}
    for key, payload in hooks.items():
        if cfg.get(key) and want(key):
            try:
                _post(cfg[key], payload)
            except Exception as exc:  # noqa: BLE001
                logger.exception("network alarm %s webhook failed", key)
                errors[key] = f"The {key} webhook did not accept the message ({type(exc).__name__})."
    if channels.configured(cfg) and (only is None or only in ("sms", "telegram", "whatsapp")):
        errors.update(channels.send(db, tid, cfg, text=f"{msg['subject']}\n{msg['body']}", sms=msg.get("sms") or msg["subject"],
                                    alarm_id=msg.get("alarm_id"), only=only, test=test, now=msg.get("at")))
    if cfg.get("in_app_user_ids") and want("in_app_user_ids"):
        from grc.models import GRCUser
        from grc.modules.workflows.actions import bell
        from grc.routers.auth_router import get_user_tenants
        for u in db.query(GRCUser).filter(GRCUser.id.in_(list(cfg["in_app_user_ids"]))).all():
            if tid in get_user_tenants(u, db):
                bell(db, tid, u.id, msg["subject"][:300], msg["body"][:2000], "success" if what == "resolved" else "error",
                     "/assets?tab=network&nv=alarms" + (f"&alarm={msg['alarm_id']}" if msg.get("alarm_id") else ""))
    return errors


def send_test(db: Session, tid: int, cfg: Dict[str, Any], channel: str) -> Dict[str, Any]:
    """One harmless test message on one channel. {ok, error}."""
    from .channels import configured, sms_text
    if not (channel in configured(cfg) if channel in ("sms", "telegram", "whatsapp") else cfg.get(channel)):
        return {"ok": False, "error": "This channel is not filled in yet: complete it first."}
    msg = {"subject": "[CAIVA network] Test message", "body": "This is a test from CAIVA network monitoring. "
           "If you can read it, alarms will reach you here.", "severity": "info", "alarm_id": None, "state": "test",
           "kind": "test", "asset_id": None, "sms": sms_text("TEST", "info", "network alarms will reach you here")}
    errors = _deliver(db, tid, cfg, msg, "raised", only=channel, test=True)
    db.commit()
    return {"ok": channel not in errors, "error": errors.get(channel)}


def serialise(a) -> Dict[str, Any]:
    return {k: getattr(a, k) for k in ("id", "key", "kind", "source", "severity", "state", "title", "detail", "asset_id",
                                        "connection_id", "if_name", "count", "root_cause_id", "in_maintenance",
                                        "acked_by", "assignee_id", "assignee_name", "resolved_by", "ticket", "comments")} | {
        k: (getattr(a, k).isoformat() + "Z" if getattr(a, k) else None)
        for k in ("first_seen", "last_seen", "acked_at", "resolved_at", "notified_at")}


def purge(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Drop old samples / events and resolved alarms older than 90 days."""
    from grc.models import NetAlarm, NetEvent, NetIfSample
    now = now or datetime.utcnow()
    s = settings(db, tid)
    out = {
        "samples": db.query(NetIfSample).filter(NetIfSample.tenant_id == tid,
                                                NetIfSample.ts < now - timedelta(days=int(s["sample_retention_days"])))
        .delete(synchronize_session=False),
        "events": db.query(NetEvent).filter(NetEvent.tenant_id == tid,
                                            NetEvent.ts < now - timedelta(days=int(s["event_retention_days"])))
        .delete(synchronize_session=False),
        "alarms": db.query(NetAlarm).filter(NetAlarm.tenant_id == tid, NetAlarm.state == "resolved",
                                            NetAlarm.resolved_at < now - timedelta(days=90)).delete(synchronize_session=False),
    }
    db.commit()
    return out
