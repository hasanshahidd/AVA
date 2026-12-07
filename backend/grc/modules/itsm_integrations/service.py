"""Help Desk integrations (P5): API keys, machine ticket intake, alert-to-incident.

API keys: "itsm_" + 43 random chars, shown once; only a sha256 is stored.
Intake: a whitelisted subset of the Help Desk create payload, created through
helpdesk_native.tickets.create_ticket so routing, SLA and notifications all apply.
Alerts: normalised from generic / Wazuh / Splunk shapes and the NMS shapes
(SolarWinds Orion, PRTG, Zabbix, Nagios/Icinga, ManageEngine OpManager; body "tool").
One open ticket per (source, fingerprint): a repeat firing adds an internal note to
that ticket instead of a new ticket; a "resolved" (up/recovery) alert adds a note, or
resolves the ticket when the key also has the alerts:auto_resolve scope.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from grc.models import ITAsset
from grc.models._60_helpdesk_native_models import HDTicket
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem

from .models import ItsmAlertLink, ItsmApiKey

AUTO_RESOLVE = "alerts:auto_resolve"  # per-key: an up/recovery alert resolves its open ticket
REPORTING = "reporting:read"         # the read-only Power BI / OData feed (odata.py); never combined
REPORTING_TEXT = "reporting:free_text"  # with REPORTING only: the feed also carries worklog notes / CSAT comments

# r18-api: REST API (public_api.py) scopes are "<object>:<read|write>". Each maps to the RBAC permission the
# key's service user must ALSO hold, so a key never does more than its user may. Another module adds its
# objects here (API_OBJECTS["risks"] = {...}) and gets key storage, scope checks and the admin UI for free.
# KB reads need no scope: any live key reads published articles (kb:write adds drafts and editing).
API_OBJECTS: Dict[str, Dict[str, str]] = {
    "tickets": {"read": "helpdesk:tickets:view", "write": "helpdesk:tickets:edit"},
    "comments": {"read": "helpdesk:tickets:view", "write": "helpdesk:tickets:edit"},
    "changes": {"read": "helpdesk:processes:view", "write": "helpdesk:processes:manage"},
    "problems": {"read": "helpdesk:processes:view", "write": "helpdesk:processes:manage"},
    "kb": {"write": "helpdesk:kb:author"},
    "cmdb": {"read": "helpdesk:settings:view", "write": "helpdesk:settings:manage"},
    "catalogue": {"read": "helpdesk:tickets:view"},
    "users": {"read": "helpdesk:tickets:view"},
    # LLM evaluations CI gate (ai_evaluations/router.py: POST /ai/evaluations/run, GET /ai/evaluations/run/{id})
    "ai_evaluations": {"read": "assets:ai_governance:view", "write": "admin:settings:edit"},
}


def api_scopes() -> Tuple[str, ...]:
    return tuple(f"{o}:{m}" for o, ms in API_OBJECTS.items() for m in ms)


def scope_permission(scope: str) -> Optional[str]:
    obj, _, method = scope.partition(":")
    return API_OBJECTS.get(obj, {}).get(method)


SCOPES = ("tickets:create", "alerts:ingest", AUTO_RESOLVE, REPORTING, REPORTING_TEXT, *api_scopes())
IP_ALLOW_MAX = 50
PROCESSES = ("incident", "service_request", "problem", "change", "question")
KEY_PREFIX = "itsm_"

# alert severity -> (impact, urgency); the tenant's priority matrix turns it into a priority
SEVERITY = {
    "critical": ("high", "high"), "high": ("high", "medium"), "medium": ("medium", "medium"),
    "low": ("low", "medium"), "info": ("low", "low"),
}
_TEXT_MAX = {"subject": 140, "description": 20000, "contact": 255}


def _now() -> datetime:
    return datetime.utcnow()


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── API keys ────────────────────────────────────────────────────────────────

def check_routing(db: Session, tid: int, department_id: Optional[int], team_id: Optional[int]) -> None:
    """A key's default department / team must exist in this tenant."""
    from grc.models import HDDepartment, Team
    if department_id and not db.query(HDDepartment.id).filter(HDDepartment.tenant_id == tid,
                                                              HDDepartment.id == department_id).first():
        raise ValueError("That department no longer exists. Pick another.")
    if team_id and not db.query(Team.id).filter(Team.tenant_id == tid, Team.id == team_id).first():
        raise ValueError("That team no longer exists. Pick another.")


def active_user(db: Session, email: Optional[str]):
    """The active CAIVA sign-in with this email, or None."""
    from grc.models import GRCUser
    if not email:
        return None
    return (db.query(GRCUser).filter(func.lower(GRCUser.email) == email.strip().lower(),
                                     GRCUser.is_active.is_(True)).first())


def user_may(db: Session, user, perm: str) -> bool:
    from grc.modules.helpdesk_native.attachments import _has_perm  # admin / primary-contact bypass + roles
    return user is not None and _has_perm(db, user, perm)


def _check_api_access(db: Session, scopes: List[str], acting_as: Optional[str], creator: Optional[str]) -> Optional[str]:
    """REST scopes need a service user who holds each scope's permission, and the admin creating the key
    must hold them too (no one hands out more than they have). Returns the acting user's email."""
    api = [s for s in scopes if scope_permission(s)]
    if not api:
        return None
    acting = active_user(db, acting_as)
    if acting is None:
        raise ValueError("Pick the service user this key acts as (an active CAIVA sign-in).")
    maker = active_user(db, creator)
    for s in api:
        perm = scope_permission(s)
        if not user_may(db, acting, perm):
            raise ValueError(f"{acting.email} can't {s.replace(':', ' ')} ({perm}). Give the user that "
                             "permission or untick it.")
        if creator and not user_may(db, maker, perm):
            raise ValueError(f"You can't give a key {s} because you don't have {perm} yourself.")
    return acting.email


def _check_ip_allow(values: Any) -> Optional[List[str]]:
    nets = [str(v).strip() for v in (values or []) if str(v).strip()]
    if len(nets) > IP_ALLOW_MAX:
        raise ValueError(f"At most {IP_ALLOW_MAX} addresses or ranges.")
    out = []
    for v in nets:
        try:
            out.append(str(ipaddress.ip_network(v, strict=False)))
        except ValueError:
            raise ValueError(f"“{v}” is not an IP address or range (e.g. 10.0.0.0/24).")
    return out or None


def create_key(db: Session, tid: int, name: str, scopes: List[str], user: Optional[str],
               department_id: Optional[int] = None, team_id: Optional[int] = None,
               acting_as: Optional[str] = None, ip_allow: Optional[List[str]] = None,
               expires_at: Optional[datetime] = None) -> Tuple[ItsmApiKey, str]:
    name = (name or "").strip()
    if not name:
        raise ValueError("A key name is required.")
    scopes = sorted({str(s) for s in (scopes or [])})
    bad = [s for s in scopes if s not in SCOPES]
    if bad or not scopes:
        raise ValueError(f"scopes must be one or more of {', '.join(SCOPES)}.")
    if REPORTING_TEXT in scopes and REPORTING not in scopes:
        raise ValueError("Free-text access is an option of a reporting (read-only) key.")
    if REPORTING in scopes and set(scopes) - {REPORTING, REPORTING_TEXT}:
        raise ValueError("A reporting (read-only) key cannot also create tickets or alerts. Make two keys.")
    if REPORTING in scopes:
        department_id = team_id = None  # a read-only key never creates tickets
    if expires_at is not None and expires_at <= _now():
        raise ValueError("The expiry date must be in the future.")
    check_routing(db, tid, department_id, team_id)
    acting = _check_api_access(db, scopes, acting_as, user)
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    row = ItsmApiKey(tenant_id=tid, name=name[:120], key_prefix=raw[:12], key_hash=_hash(raw),
                     scopes=scopes, created_by=user, default_department_id=department_id or None,
                     default_team_id=team_id or None, acting_as=acting, ip_allow=_check_ip_allow(ip_allow),
                     expires_at=expires_at)
    db.add(row)
    db.commit()
    return row, raw


def list_keys(db: Session, tid: int) -> List[dict]:
    from grc.models import HDDepartment, Team
    rows = db.query(ItsmApiKey).filter(ItsmApiKey.tenant_id == tid).order_by(ItsmApiKey.id.desc()).all()
    d_ids = {r.default_department_id for r in rows if r.default_department_id}
    t_ids = {r.default_team_id for r in rows if r.default_team_id}
    depts = dict(db.query(HDDepartment.id, HDDepartment.name).filter(
        HDDepartment.tenant_id == tid, HDDepartment.id.in_(d_ids)).all()) if d_ids else {}
    teams = dict(db.query(Team.id, Team.name).filter(Team.tenant_id == tid, Team.id.in_(t_ids)).all()) if t_ids else {}
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return [{"id": r.id, "name": r.name, "key_prefix": r.key_prefix, "scopes": r.scopes or [],
             "created_by": r.created_by, "created_at": iso(r.created_at), "last_used_at": iso(r.last_used_at),
             "revoked": r.revoked_at is not None, "last_used_ip": r.last_used_ip,
             "acting_as": r.acting_as, "ip_allow": r.ip_allow or [], "expires_at": iso(r.expires_at),
             "expired": bool(r.expires_at and r.expires_at <= _now()),
             "default_department_id": r.default_department_id, "default_department": depts.get(r.default_department_id),
             "default_team_id": r.default_team_id, "default_team": teams.get(r.default_team_id)} for r in rows]


def set_key_routing(db: Session, tid: int, key_id: int, department_id: Optional[int],
                    team_id: Optional[int]) -> ItsmApiKey:
    r = db.query(ItsmApiKey).filter(ItsmApiKey.id == key_id, ItsmApiKey.tenant_id == tid).first()
    if not r:
        raise LookupError("API key not found.")
    if REPORTING in (r.scopes or []):
        raise ValueError("A reporting (read-only) key never creates tickets, so it has no routing.")
    check_routing(db, tid, department_id, team_id)
    r.default_department_id, r.default_team_id = department_id or None, team_id or None
    return r


def routing(db: Session, tid: int, key: ItsmApiKey) -> Dict[str, Any]:
    """The key's default department and team for a new ticket: the team wins, else the
    department's default team; create_ticket then auto-assigns within that team."""
    from grc.modules.helpdesk_native import department
    out: Dict[str, Any] = {}
    dept_id, team_id = getattr(key, "default_department_id", None), getattr(key, "default_team_id", None)
    if dept_id:
        out["department_id"] = dept_id
    team = team_id or department.resolve_department_team(db, tid, dept_id)
    if team:
        out["agent_group_id"] = team
    return out


def revoke_key(db: Session, tid: int, key_id: int) -> None:
    r = db.query(ItsmApiKey).filter(ItsmApiKey.id == key_id, ItsmApiKey.tenant_id == tid).first()
    if not r:
        raise LookupError("API key not found.")
    if not r.revoked_at:
        r.revoked_at = _now()
        db.commit()


def _ip_allowed(key: ItsmApiKey, ip: Optional[str]) -> bool:
    if not key.ip_allow:
        return True
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(n, strict=False) for n in key.ip_allow)


def lookup(db: Session, raw: Optional[str], ip: Optional[str] = None) -> Tuple[Optional[ItsmApiKey], str]:
    """(key, "") for a live key used from an allowed address, else (None, reason): invalid_key | expired |
    ip_not_allowed. Lookup is by hash; the stored hash is then compared in constant time."""
    raw = (raw or "").strip()
    if not raw.startswith(KEY_PREFIX):
        return None, "invalid_key"
    h = _hash(raw)
    r = db.query(ItsmApiKey).filter(ItsmApiKey.key_hash == h).first()
    if not r or not hmac.compare_digest(r.key_hash, h) or r.revoked_at:
        return None, "invalid_key"
    if r.expires_at and r.expires_at <= _now():
        return None, "expired"
    if not _ip_allowed(r, ip):
        return None, "ip_not_allowed"
    r.last_used_at, r.last_used_ip = _now(), (ip or None) and ip[:64]
    db.commit()
    return r, ""


def authenticate(db: Session, raw: Optional[str], scope: str, ip: Optional[str] = None) -> Optional[ItsmApiKey]:
    """The live key with this scope, used from an allowed address, or None."""
    r, _ = lookup(db, raw, ip)
    return r if r is not None and scope in (r.scopes or []) else None


# Proxies whose X-Forwarded-For is believed (the Next.js /api proxy and a local reverse proxy by default).
_TRUSTED_PROXIES = {"127.0.0.1", "::1"} | {
    p.strip() for p in (os.environ.get("HELPDESK_API_TRUSTED_PROXIES") or "").split(",") if p.strip()}


def client_ip(request) -> Optional[str]:
    """The caller's address: the peer, or, when the peer is a trusted proxy, the right-most
    X-Forwarded-For entry that isn't one (a caller can't spoof past our own proxies)."""
    peer = getattr(getattr(request, "client", None), "host", None)
    if peer not in _TRUSTED_PROXIES:
        return peer
    hops = [h.strip() for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    for h in reversed(hops):
        if h not in _TRUSTED_PROXIES:
            return h
    return peer


# ── asset / CI resolution ───────────────────────────────────────────────────

def ci_for(db: Session, tid: int, host: Optional[str] = None, ip: Optional[str] = None) -> Optional[int]:
    """The CMDB item for an asset matched by IP, else by host name (case-insensitive)."""
    q = None
    if ip:
        q = db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.ip_address == ip.strip())
    asset = q.first() if q is not None else None
    if not asset and host:
        asset = db.query(ITAsset.id).filter(ITAsset.tenant_id == tid,
                                            func.lower(ITAsset.name) == host.strip().lower()).first()
    if not asset:
        return None
    ci = db.query(HDConfigurationItem.id).filter(HDConfigurationItem.tenant_id == tid,
                                                 HDConfigurationItem.ava_asset_id == asset[0]).first()
    return ci[0] if ci else None


# ── ticket intake ───────────────────────────────────────────────────────────

def _clip(k: str, v: Any) -> Optional[str]:
    if v in (None, ""):
        return None
    return str(v)[: _TEXT_MAX.get(k, 255)]


def ticket_payload(db: Session, tid: int, key: ItsmApiKey, body: Dict[str, Any]) -> Dict[str, Any]:
    subject = _clip("subject", (body.get("subject") or "").strip())
    if not subject:
        raise ValueError("subject is required.")
    process = str(body.get("process") or "incident").strip().lower()
    if process not in PROCESSES:
        raise ValueError(f"process must be one of {', '.join(PROCESSES)}.")
    p: Dict[str, Any] = {"subject": subject, "process": process,
                         "description": _clip("description", body.get("description")),
                         "raised_by": _clip("raised_by", body.get("reporter_email")) or f"api:{key.name}",
                         "contact": _clip("contact", body.get("contact"))}
    for k in ("impact", "urgency"):
        v = str(body.get(k) or "").strip().lower()
        if v:
            if v not in ("high", "medium", "low"):
                raise ValueError(f"{k} must be high, medium or low.")
            p[k] = v
    ci = ci_for(db, tid, body.get("host"), body.get("ip"))
    if ci:
        p["ci_id"] = ci
    p.update(routing(db, tid, key))
    return {k: v for k, v in p.items() if v is not None}


def create_ticket(db: Session, tid: int, key: ItsmApiKey, body: Dict[str, Any]) -> dict:
    from grc.modules.helpdesk_native import tickets
    payload = ticket_payload(db, tid, key, body)
    res = tickets.create_ticket(db, tid, payload, raised_by=payload["raised_by"])
    from grc.modules.helpdesk_native.ai_assist import suggest_in_background  # AI category (never raises)
    suggest_in_background(db, tid, res.get("name"))
    return {"ticket_id": int(res["name"]), "ci_linked": "ci_id" in payload}


# ── alerts ──────────────────────────────────────────────────────────────────

def _sev_from_level(level: Any) -> str:
    """Wazuh rule.level 0-15 -> severity."""
    try:
        n = int(level)
    except (TypeError, ValueError):
        return "medium"
    return "critical" if n >= 13 else "high" if n >= 10 else "medium" if n >= 7 else "low" if n >= 4 else "info"


# ── NMS shapes: the body templates the Integrations page hands out, one per tool ──

_UP_WORDS = {"up", "ok", "clear", "cleared", "recovery", "resolved", "reset"}


def _s(v: Any) -> str:
    return str(v if v is not None else "").strip()


def _is_up(*vals: Any) -> bool:
    """A recovery/up state in the tool's own words (PRTG "Up", Nagios "RECOVERY"/"OK", OpManager "Clear")."""
    return any(_s(v).lower().split(" ")[0] in _UP_WORDS for v in vals if _s(v))


def _nms_sev(*vals: Any) -> str:
    text = " ".join(_s(v).lower() for v in vals)
    for sev, words in (("critical", ("disaster", "critical", "down", "unreachable")),
                       ("high", ("high", "major", "trouble")),
                       ("medium", ("warning", "average", "minor", "attention")),
                       ("low", ("info", "not classified"))):
        if any(w in text for w in words):
            return sev
    return "high"  # an NMS alert with no usable severity is still a connectivity event


def _nms(source: str, fp: Any, title: str, sev: str, host: Any, ip: Any, desc: Any, up: bool) -> Dict[str, Any]:
    return {"source": source, "fingerprint": _s(fp) or None, "title": title.strip(" :"), "severity": sev,
            "host": _s(host) or None, "ip": _s(ip) or None, "description": _s(desc)[:4000] or title,
            "status": "resolved" if up else "firing"}


def _solarwinds(b: Dict[str, Any]) -> Dict[str, Any]:
    node, alert = _s(b.get("node")), _s(b.get("alert")) or "Node down"
    return _nms("solarwinds", b.get("alert_id") or f"{alert}:{node}", f"{alert}: {node}",
                _nms_sev(b.get("severity"), b.get("status")), node, b.get("ip"), b.get("message"),
                _s(b.get("event")).lower() == "reset" or _is_up(b.get("status")))


def _prtg(b: Dict[str, Any]) -> Dict[str, Any]:
    device, sensor, status = _s(b.get("device")), _s(b.get("sensor")), _s(b.get("status"))
    return _nms("prtg", b.get("sensorid") or f"{device}:{sensor}", f"{device}: {sensor} {status}",
                _nms_sev(status), device, b.get("host"), b.get("message"), _is_up(status))


def _zabbix(b: Dict[str, Any]) -> Dict[str, Any]:
    host, trigger = _s(b.get("host")), _s(b.get("trigger")) or "Zabbix problem"
    return _nms("zabbix", b.get("event_id") or f"{trigger}:{host}", f"{trigger} on {host}",
                _nms_sev(b.get("severity")), host, b.get("ip"), b.get("message"),
                _s(b.get("value")) == "0" or _is_up(b.get("status")))


def _nagios(b: Dict[str, Any]) -> Dict[str, Any]:
    host, service, state = _s(b.get("host")), _s(b.get("service")), _s(b.get("state")).upper()
    tool = "icinga" if _s(b.get("tool")).lower() == "icinga" else "nagios"
    return _nms(tool, f"{host}:{service or 'host'}", f"{service or 'Host'} {state} on {host}",
                _nms_sev(state), host, b.get("address"), b.get("output"), _is_up(b.get("type"), state))


def _opmanager(b: Dict[str, Any]) -> Dict[str, Any]:
    device, sev = _s(b.get("device")), _s(b.get("severity"))
    return _nms("opmanager", b.get("alarm_id") or f"{device}:{_s(b.get('category'))}",
                f"{device}: {_s(b.get('message'))[:100] or 'alarm'}", _nms_sev(sev), device, b.get("ip"),
                b.get("message"), _is_up(sev))


NMS_SHAPES = {"solarwinds": _solarwinds, "prtg": _prtg, "zabbix": _zabbix,
              "nagios": _nagios, "icinga": _nagios, "opmanager": _opmanager}


def normalize_alert(body: Dict[str, Any]) -> Dict[str, Any]:
    """Generic {source, fingerprint, title, severity, host, ip, description, status},
    a Wazuh alert ({rule:{...}, agent:{...}}), a Splunk alert action ({search_name, result})
    or an NMS template ({tool: solarwinds|prtg|zabbix|nagios|icinga|opmanager, ...})."""
    nms = NMS_SHAPES.get(_s(body.get("tool")).lower())
    if nms:
        return nms(body)
    if isinstance(body.get("rule"), dict) and isinstance(body.get("agent"), dict):      # Wazuh
        rule, agent = body["rule"], body["agent"]
        return {"source": "wazuh", "fingerprint": f"{rule.get('id')}:{agent.get('id') or agent.get('name')}",
                "title": rule.get("description") or f"Wazuh rule {rule.get('id')}",
                "severity": _sev_from_level(rule.get("level")), "host": agent.get("name"), "ip": agent.get("ip"),
                "description": body.get("full_log") or rule.get("description"), "status": "firing"}
    if "search_name" in body and isinstance(body.get("result"), dict):                  # Splunk
        res = body["result"]
        host = res.get("host") or res.get("dest") or res.get("src")
        return {"source": "splunk", "fingerprint": f"{body['search_name']}:{host or ''}",
                "title": body["search_name"], "severity": str(res.get("severity") or "medium").lower(),
                "host": host, "ip": res.get("dest_ip") or res.get("src_ip"),
                "description": res.get("_raw") or str(res)[:4000], "status": "firing"}
    return {"source": str(body.get("source") or "generic").lower()[:60],
            "fingerprint": body.get("fingerprint") or body.get("alert_id"),
            "title": body.get("title") or body.get("subject"), "severity": str(body.get("severity") or "medium").lower(),
            "host": body.get("host"), "ip": body.get("ip"), "description": body.get("description"),
            "status": str(body.get("status") or "firing").lower()}


def _open_ticket(db: Session, tid: int, ticket_id: int) -> Optional[HDTicket]:
    return (db.query(HDTicket)
            .filter(HDTicket.id == ticket_id, HDTicket.tenant_id == tid,
                    or_(HDTicket.status_category.is_(None), HDTicket.status_category != "Resolved"))
            .first())


def ingest_alert(db: Session, tid: int, key: ItsmApiKey, body: Dict[str, Any]) -> dict:
    from grc.modules.helpdesk_native import replies, tickets
    a = normalize_alert(body)
    if not a.get("fingerprint") or not a.get("title"):
        raise ValueError("An alert needs a fingerprint (or alert_id) and a title.")
    if a["severity"] not in SEVERITY:
        a["severity"] = "medium"
    if a["status"] not in ("firing", "resolved"):
        a["status"] = "firing"
    fp = str(a["fingerprint"])[:255]
    sender = f"alert:{a['source']}"
    link = (db.query(ItsmAlertLink)
            .filter(ItsmAlertLink.tenant_id == tid, ItsmAlertLink.source == a["source"],
                    ItsmAlertLink.fingerprint == fp).first())
    live = _open_ticket(db, tid, link.ticket_id) if link else None

    if live:
        link.occurrences = (link.occurrences or 1) + 1
        link.last_seen, link.last_status = _now(), a["status"]
        db.commit()
        note = ("Alert cleared by the source. Close the ticket once confirmed." if a["status"] == "resolved"
                else f"Alert fired again ({link.occurrences} times in total).")
        if a["status"] == "resolved" and AUTO_RESOLVE in (key.scopes or []):
            # A recovery is a system resolution: the state machine lets an integration resolve its own
            # ticket from any status (New included), audited as ticket.system_resolve. resolve() still
            # runs set_status: SLA stamps, timeline, audit, outbound events.
            r = tickets.resolve(db, tid, str(live.id), "Solved (permanently)",
                                f"Auto-resolved: {a['source']} reported the alert cleared (recovery).",
                                actor_email=sender, system=True)
            if r.get("ok"):
                replies._add_comment(db, tid, live, f"Recovery received from {a['source']}: the alert cleared, "
                                     f"so the ticket was resolved automatically ({link.occurrences} alerts in total).",
                                     sender)
                return {"action": "resolved", "ticket_id": live.id, "occurrences": link.occurrences}
            note = ("Alert cleared by the source, but the ticket could not be resolved automatically "
                    f"({r.get('error')}). Close it once confirmed.")
        # internal note without a bell: repeat alerts must not page anyone again
        replies._add_comment(db, tid, live, note, sender)
        return {"action": "updated", "ticket_id": live.id, "occurrences": link.occurrences}

    if a["status"] == "resolved":
        return {"action": "ignored", "reason": "resolved alert with no open ticket"}

    impact, urgency = SEVERITY[a["severity"]]
    payload = {"subject": f"[{a['source']}] {a['title']}"[:140], "process": "incident",
               "description": a.get("description") or a["title"], "impact": impact, "urgency": urgency,
               "raised_by": sender, **routing(db, tid, key)}
    ci = ci_for(db, tid, a.get("host"), a.get("ip"))
    if ci:
        payload["ci_id"] = ci
    res = tickets.create_ticket(db, tid, payload, raised_by=sender)
    ticket_id = int(res["name"])
    if link:
        link.ticket_id, link.occurrences, link.last_seen, link.last_status = ticket_id, 1, _now(), "firing"
    else:
        db.add(ItsmAlertLink(tenant_id=tid, source=a["source"], fingerprint=fp, ticket_id=ticket_id,
                             last_status="firing"))
    db.commit()
    from grc.modules.helpdesk_native.ai_assist import suggest_in_background  # AI category (never raises)
    suggest_in_background(db, tid, ticket_id)
    return {"action": "created", "ticket_id": ticket_id, "ci_linked": bool(ci)}
