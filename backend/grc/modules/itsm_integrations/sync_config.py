"""Two-way ITSM sync: per-connection settings, mapping screens and read views
(the engine itself is sync_engine.py)."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import (
    HDItsmSyncConfig, HDItsmSyncLog, HDItsmTicketLink, HDTicketPriority, HDTicketStatus, Team,
)

from . import sync_engine as E

MAP_ROWS_MAX = 200
VALUE_MAX = 140
_LEVEL_SEVERITY = {"urgent": "critical", "critical": "critical", "high": "high", "medium": "medium", "low": "low"}
_BY_ORDER = ("critical", "high", "medium", "low")
# Help Desk status category -> the normalised external state it maps to by default
_CATEGORY_STATE = {"Open": "in_progress", "Paused": "on_hold", "Resolved": "resolved"}
WEBHOOK_HELP = {
    "token": "Send a POST with the header X-CAIVA-Token set to the secret (or X-CAIVA-Signature: sha256=<HMAC-SHA256 of the body>) and a JSON body naming the record, e.g. {\"ticket_id\": \"<id>\"}.",
    "hub_sha256": "In Jira (System, WebHooks) add this URL, paste the secret into Secret, and pick the Issue updated and Comment created events. Jira signs each call (X-Hub-Signature).",
    "zendesk": "In Zendesk Admin Center (Apps and integrations, Webhooks) create a webhook to this URL with the secret as its signing secret, then call it from a trigger with the body {\"ticket_id\": \"{{ticket.id}}\"}.",
}
SETUP_HINT = {
    "servicenow": "Add a Business Rule (after update) on the ticket table whose script sends a REST message to this URL with the header X-CAIVA-Token and body {\"number\": current.number}.",
    "bmc_remedy": "Add an AR System filter (on Modify) that runs a Webhook / REST call to this URL with the header X-CAIVA-Token and body {\"incident_number\": \"$Incident Number$\"}.",
    "halo_itsm": "In Halo (Configuration, Integrations, Webhooks) add this URL with a custom header X-CAIVA-Token, for the ticket updated and action added events.",
    "freshservice": "Add a Workflow Automator rule (ticket updated) with a Trigger Webhook action: POST to this URL, header X-CAIVA-Token, body {\"ticket_id\": \"{{ticket.id_numeric}}\"}.",
    "manageengine_sdp": "Add a custom trigger (request updated) with a webhook action: POST to this URL, header X-CAIVA-Token, body {\"request_id\": \"${id}\"}.",
    "topdesk": "Add an automated action (incident changed) that runs an action sequence with an HTTP request step: POST to this URL, header X-CAIVA-Token, body {\"id\": \"<the incident's id>\"} (insert the id from the variable list).",
}


# ── suggestions (the mapping screen's starting rows) ────────────────────────

def _statuses(db: Session, tid: int) -> List[HDTicketStatus]:
    rows = (db.query(HDTicketStatus).filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.enabled == True)  # noqa: E712
            .all())
    return sorted(rows, key=lambda s: (s.order if s.order is not None else 9999, s.id))


def _priorities(db: Session, tid: int) -> List[HDTicketPriority]:
    rows = db.query(HDTicketPriority).filter(HDTicketPriority.tenant_id == tid, HDTicketPriority.disabled.isnot(True)).all()
    return sorted(rows, key=lambda p: (p.rank if p.rank is not None else 99, p.id))


def _teams(db: Session, tid: int) -> List[str]:
    return [t.name for t in db.query(Team).filter(Team.tenant_id == tid, Team.is_active.isnot(False)).order_by(Team.name)]


def suggested_maps(db: Session, tid: int, cls) -> Tuple[List[dict], List[dict]]:
    """Status rows: one canonical Help Desk status per external state first (the row an
    inbound value lands on), then every other status by its category. Priority rows: by
    the priority's level (Urgent/High/Medium/Low), else by its rank order."""
    sd, pd = getattr(cls, "status_defaults", {}) or {}, getattr(cls, "priority_defaults", {}) or {}
    st = _statuses(db, tid)
    opens = [s for s in st if s.category == "Open"]
    initial = next((s for s in opens if s.is_initial), opens[0] if opens else None)
    canon = {"new": initial, "in_progress": next((s for s in opens if s is not initial), initial),
             "on_hold": next((s for s in st if s.category == "Paused"), None),
             "resolved": next((s for s in st if s.category == "Resolved"), None)}
    rows, used = [], set()
    for state, s in canon.items():
        if s and sd.get(state) and s.label_agent not in used:
            rows.append({"hd": s.label_agent, "ext": sd[state]})
            used.add(s.label_agent)
    for s in st:
        ext = sd.get(_CATEGORY_STATE.get(s.category, ""))
        if ext and s.label_agent not in used:
            rows.append({"hd": s.label_agent, "ext": ext})
            used.add(s.label_agent)
    prows = []
    for i, p in enumerate(_priorities(db, tid)):
        sev = _LEVEL_SEVERITY.get((p.level or "").strip().lower()) or _BY_ORDER[min(i, 3)]
        if pd.get(sev) and (p.name or p.level):
            prows.append({"hd": p.name or p.level, "ext": pd[sev]})
    return rows, prows


# ── views ───────────────────────────────────────────────────────────────────

def _caps(adapter) -> dict:
    return {"readable": sorted(adapter.readable), "writable": sorted(adapter.writable),
            "attachments": bool(adapter.supports_attachments), "webhook": adapter.webhook_mode}


def connections_view(db: Session, tid: int) -> List[dict]:
    since = datetime.utcnow() - timedelta(hours=24)
    out = []
    for conn in E.ticketing_connections(db, tid):
        cfg = (db.query(HDItsmSyncConfig)
               .filter(HDItsmSyncConfig.tenant_id == tid, HDItsmSyncConfig.connection_id == conn.id).first())
        links = db.query(func.count(HDItsmTicketLink.id)).filter(
            HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.connection_id == conn.id).scalar() or 0
        errors = db.query(func.count(HDItsmSyncLog.id)).filter(
            HDItsmSyncLog.tenant_id == tid, HDItsmSyncLog.connection_id == conn.id,
            HDItsmSyncLog.result == "error", HDItsmSyncLog.created_at >= since).scalar() or 0
        out.append({"id": conn.id, "name": conn.connection_name, "provider": conn.integration_type,
                    "label": E.label(conn), "active": conn.is_active is not False,
                    "enabled": bool(cfg and cfg.enabled), "auto_create": bool(cfg and cfg.auto_create),
                    "linked_tickets": links, "errors_24h": errors,
                    "last_poll_at": _iso(cfg.last_poll_at) if cfg else None})
    return out


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() if d else None


def config_view(db: Session, tid: int, conn, slug: Optional[str]) -> dict:
    cfg = E.config_row(db, tid, conn)
    cls = E.adapter_class(conn)
    sm, pm = suggested_maps(db, tid, cls)
    # capabilities only: no credentials needed (CA SDM's readable fields depend on its config)
    adapter = cls(console_url=conn.console_url, credentials={}, config=conn.provider_config or {})
    return {
        "connection": {"id": conn.id, "name": conn.connection_name, "provider": conn.integration_type,
                       "label": E.label(conn), "active": conn.is_active is not False},
        "enabled": bool(cfg.enabled), "auto_create": bool(cfg.auto_create), "conflict_rule": cfg.conflict_rule,
        "status_map": cfg.status_map or [], "priority_map": cfg.priority_map or [], "group_map": cfg.group_map or [],
        "directions": {**E.DEFAULT_DIRECTIONS, **(cfg.directions or {})},
        "suggested": {"status_map": sm, "priority_map": pm},
        "capabilities": _caps(adapter),
        "options": {"statuses": [{"label": s.label_agent, "category": s.category} for s in _statuses(db, tid)],
                    "priorities": [p.name or p.level for p in _priorities(db, tid)],
                    "teams": _teams(db, tid)},
        "webhook": {"mode": cls.webhook_mode, "has_secret": bool(cfg.webhook_secret_enc),
                    "path": f"/itsm-integrations/sync/inbound/{slug}/{conn.id}" if slug and cls.webhook_mode else None,
                    "help": WEBHOOK_HELP.get(cls.webhook_mode or ""),
                    "setup": SETUP_HINT.get(conn.integration_type)},
        "last_poll_at": _iso(cfg.last_poll_at),
    }


def _clean_map(rows: Any, name: str, allowed_hd: Optional[List[str]] = None) -> List[dict]:
    if not isinstance(rows, list) or len(rows) > MAP_ROWS_MAX:
        raise ValueError(f"{name} must be a list of at most {MAP_ROWS_MAX} rows.")
    out = []
    for r in rows:
        hd = str((r or {}).get("hd") or "").strip()[:VALUE_MAX] if isinstance(r, dict) else ""
        ext = str((r or {}).get("ext") or "").strip()[:VALUE_MAX] if isinstance(r, dict) else ""
        if not hd or not ext:
            raise ValueError(f"Every {name} row needs a Help Desk value and an external value.")
        if allowed_hd is not None and hd not in allowed_hd:
            raise ValueError(f"'{hd}' is not a Help Desk value for {name}.")
        out.append({"hd": hd, "ext": ext})
    return out


def save_config(db: Session, tid: int, conn, data: Dict[str, Any], actor: Optional[str]) -> Tuple[dict, dict]:
    """Validate + store. Returns (before, after) summaries for the audit row."""
    cfg = E.config_row(db, tid, conn)
    before = {"enabled": cfg.enabled, "auto_create": cfg.auto_create, "conflict_rule": cfg.conflict_rule}
    if "conflict_rule" in data and data["conflict_rule"] is not None:
        if data["conflict_rule"] not in E.RULES:
            raise ValueError(f"conflict_rule must be one of {', '.join(E.RULES)}.")
        cfg.conflict_rule = data["conflict_rule"]
    if data.get("directions") is not None:
        d = data["directions"]
        if not isinstance(d, dict) or any(k not in E.DEFAULT_DIRECTIONS or v not in E.DIRECTIONS for k, v in d.items()):
            raise ValueError("directions maps status, priority, assignee, group, resolution, comments, attachments "
                             "to out, in, both or off.")
        cfg.directions = {**E.DEFAULT_DIRECTIONS, **(cfg.directions or {}), **d}
    if data.get("status_map") is not None:
        cfg.status_map = _clean_map(data["status_map"], "status map", [s.label_agent for s in _statuses(db, tid)])
    if data.get("priority_map") is not None:
        cfg.priority_map = _clean_map(data["priority_map"], "priority map",
                                      [p.name or p.level for p in _priorities(db, tid)])
    if data.get("group_map") is not None:
        cfg.group_map = _clean_map(data["group_map"], "group map", _teams(db, tid))
    for k in ("enabled", "auto_create"):
        if data.get(k) is not None:
            setattr(cfg, k, bool(data[k]))
    cfg.updated_by = actor
    db.commit()
    after = {"enabled": cfg.enabled, "auto_create": cfg.auto_create, "conflict_rule": cfg.conflict_rule,
             "maps": [k for k in ("status_map", "priority_map", "group_map", "directions") if data.get(k) is not None]}
    return before, after


def rotate_secret(db: Session, tid: int, conn) -> str:
    """A new webhook secret, stored with the connector credential encryption; shown once."""
    from grc.services.connector_credentials import encrypt_credentials
    if not E.adapter_class(conn).webhook_mode:
        raise ValueError(f"{E.label(conn)} has no webhooks; it is synced by the scheduled poll.")
    cfg = E.config_row(db, tid, conn)
    raw = secrets.token_urlsafe(32)
    cfg.webhook_secret_enc = encrypt_credentials({"secret": raw})
    db.commit()
    return raw


def log_view(db: Session, tid: int, cid: int, result: Optional[str], limit: int) -> List[dict]:
    q = db.query(HDItsmSyncLog).filter(HDItsmSyncLog.tenant_id == tid, HDItsmSyncLog.connection_id == cid)
    if result:
        q = q.filter(HDItsmSyncLog.result == result)
    return [{"id": r.id, "at": _iso(r.created_at), "ticket_id": r.ticket_id, "direction": r.direction,
             "action": r.action, "result": r.result, "detail": r.detail, "error": r.error,
             "retried_at": _iso(r.retried_at), "can_retry": r.result == "error" and bool(r.ticket_id) and not r.retried_at}
            for r in q.order_by(HDItsmSyncLog.id.desc()).limit(max(1, min(limit, 500)))]


def ticket_view(db: Session, tid: int, ticket_id: int) -> dict:
    conns = {c.id: c for c in E.ticketing_connections(db, tid)}
    enabled = {c.connection_id for c in db.query(HDItsmSyncConfig)
               .filter(HDItsmSyncConfig.tenant_id == tid, HDItsmSyncConfig.enabled.is_(True))}
    links = (db.query(HDItsmTicketLink)
             .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.ticket_id == ticket_id).all())
    linked = {l.connection_id for l in links}
    return {
        "links": [{"connection_id": l.connection_id, "label": E.label(conns[l.connection_id]),
                   "external_id": l.external_id, "external_url": l.external_url,
                   "last_synced_at": _iso(l.last_synced_at), "last_error": l.last_error}
                  for l in links if l.connection_id in conns],
        "available": [{"connection_id": cid, "label": E.label(c), "name": c.connection_name}
                      for cid, c in conns.items() if cid in enabled and cid not in linked],
    }
