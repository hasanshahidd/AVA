"""Help Desk integrations (P5): API keys, machine ticket intake, alert-to-incident.

API keys: "itsm_" + 43 random chars, shown once; only a sha256 is stored.
Intake: a whitelisted subset of the Help Desk create payload, created through
helpdesk_native.tickets.create_ticket so routing, SLA and notifications all apply.
Alerts: normalised from generic / Wazuh / Splunk shapes. One open ticket per
(source, fingerprint): a repeat firing adds an internal note to that ticket instead
of a new ticket; a "resolved" alert adds a note (the agent closes the ticket).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from grc.models import ITAsset
from grc.models._60_helpdesk_native_models import HDTicket
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem

from .models import ItsmAlertLink, ItsmApiKey

SCOPES = ("tickets:create", "alerts:ingest")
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

def create_key(db: Session, tid: int, name: str, scopes: List[str], user: Optional[str]) -> Tuple[ItsmApiKey, str]:
    name = (name or "").strip()
    if not name:
        raise ValueError("A key name is required.")
    scopes = sorted({str(s) for s in (scopes or [])})
    bad = [s for s in scopes if s not in SCOPES]
    if bad or not scopes:
        raise ValueError(f"scopes must be one or more of {', '.join(SCOPES)}.")
    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    row = ItsmApiKey(tenant_id=tid, name=name[:120], key_prefix=raw[:12], key_hash=_hash(raw),
                     scopes=scopes, created_by=user)
    db.add(row)
    db.commit()
    return row, raw


def list_keys(db: Session, tid: int) -> List[dict]:
    rows = db.query(ItsmApiKey).filter(ItsmApiKey.tenant_id == tid).order_by(ItsmApiKey.id.desc()).all()
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return [{"id": r.id, "name": r.name, "key_prefix": r.key_prefix, "scopes": r.scopes or [],
             "created_by": r.created_by, "created_at": iso(r.created_at), "last_used_at": iso(r.last_used_at),
             "revoked": r.revoked_at is not None} for r in rows]


def revoke_key(db: Session, tid: int, key_id: int) -> None:
    r = db.query(ItsmApiKey).filter(ItsmApiKey.id == key_id, ItsmApiKey.tenant_id == tid).first()
    if not r:
        raise LookupError("API key not found.")
    if not r.revoked_at:
        r.revoked_at = _now()
        db.commit()


def authenticate(db: Session, raw: Optional[str], scope: str) -> Optional[ItsmApiKey]:
    """The live key with this scope, or None. Lookup is by hash, so the raw key is never compared."""
    if not raw or not raw.startswith(KEY_PREFIX):
        return None
    r = db.query(ItsmApiKey).filter(ItsmApiKey.key_hash == _hash(raw.strip())).first()
    if not r or r.revoked_at or scope not in (r.scopes or []):
        return None
    r.last_used_at = _now()
    db.commit()
    return r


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
    return {k: v for k, v in p.items() if v is not None}


def create_ticket(db: Session, tid: int, key: ItsmApiKey, body: Dict[str, Any]) -> dict:
    from grc.modules.helpdesk_native import tickets
    payload = ticket_payload(db, tid, key, body)
    res = tickets.create_ticket(db, tid, payload, raised_by=payload["raised_by"])
    return {"ticket_id": int(res["name"]), "ci_linked": "ci_id" in payload}


# ── alerts ──────────────────────────────────────────────────────────────────

def _sev_from_level(level: Any) -> str:
    """Wazuh rule.level 0-15 -> severity."""
    try:
        n = int(level)
    except (TypeError, ValueError):
        return "medium"
    return "critical" if n >= 13 else "high" if n >= 10 else "medium" if n >= 7 else "low" if n >= 4 else "info"


def normalize_alert(body: Dict[str, Any]) -> Dict[str, Any]:
    """Generic {source, fingerprint, title, severity, host, ip, description, status},
    a Wazuh alert ({rule:{...}, agent:{...}}) or a Splunk alert action ({search_name, result})."""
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
        # internal note without a bell: repeat alerts must not page anyone again
        replies._add_comment(db, tid, live, note, sender)
        return {"action": "updated", "ticket_id": live.id, "occurrences": link.occurrences}

    if a["status"] == "resolved":
        return {"action": "ignored", "reason": "resolved alert with no open ticket"}

    impact, urgency = SEVERITY[a["severity"]]
    payload = {"subject": f"[{a['source']}] {a['title']}"[:140], "process": "incident",
               "description": a.get("description") or a["title"], "impact": impact, "urgency": urgency,
               "raised_by": sender}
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
    return {"action": "created", "ticket_id": ticket_id, "ci_linked": bool(ci)}
