"""Two-way Help Desk <-> external ITSM sync (ServiceNow, Jira, BMC Helix, Halo, Broadcom,
Freshservice, Zendesk, ManageEngine, TOPdesk): one HDItsmTicketLink per (ticket, connection).

Every sync of a link is one `reconcile`: read the external record, compare BOTH sides with
the link's last-synced snapshots (hd_state / ext_state), push what changed in the Help Desk,
apply what changed out there, then move the snapshots. A change we applied is part of the
new snapshot, so it is never echoed back; inbound writes also run under the _INBOUND origin
tag so the ticket events they raise do not start another outbound sync. Comments are tracked
by key (sent_keys / seen_ext) and by text hash (sent_hashes: our own comment coming back).

A field both sides changed is a conflict, settled by the connection's rule (hd_wins,
external_wins, latest_wins on the two update times) and logged. A failed push or apply keeps
the old snapshot for that field, so the next poll, webhook or Retry sends it again.

Triggers: tickets._emit (after-commit, background thread), the inbound webhook, the 5-minute
poll (grc.tasks.helpdesk_itsm_sync) and Retry on the sync log.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import html
import json
import logging
import os
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, sessionmaker

from grc.models import (
    HDAgent, HDAttachment, HDCommunication, HDItsmSyncConfig, HDItsmSyncLog, HDItsmTicketLink, HDTicket,
    HDTicketComment, HDTicketStatus, IntegrationConnection,
)
from grc.modules.connectors.base import TicketingAdapter, TicketRequest
from grc.modules.connectors.registry import get_provider_meta

logger = logging.getLogger(__name__)

FIELDS = ("status", "priority", "assignee", "group", "resolution")
MAPPED = ("status", "priority", "group")
DIRECTIONS = ("out", "in", "both", "off")
DEFAULT_DIRECTIONS = {**{f: "both" for f in FIELDS}, "comments": "both", "attachments": "out"}
RULES = ("hd_wins", "external_wins", "latest_wins")
POLL_BATCH = 200            # links per connection per poll run
RECENT_DAYS = 7             # a resolved ticket keeps syncing this long (reopened out there)
MAX_ATTACHMENT = 10 * 1024 * 1024
WEBHOOK_SKEW = timedelta(minutes=5)
_STORAGE_KEY = re.compile(r"^[0-9a-f]{32}$")
_INBOUND = contextvars.ContextVar("hd_itsm_inbound", default=False)
# shortcut: in-process lock per link; the API and the Celery poll can still overlap on one link.
_locks: Dict[int, threading.Lock] = defaultdict(threading.Lock)
_CATEGORY = {"new": "Open", "in_progress": "Open", "on_hold": "Paused", "resolved": "Resolved",
             "closed": "Resolved", "cancelled": "Resolved"}
_SEVERITY = {"urgent": "critical", "critical": "critical", "high": "high", "medium": "medium", "low": "low"}


class SyncError(RuntimeError):
    """A sync step failed; the message is safe to show (never a credential)."""


def _now() -> datetime:
    return datetime.utcnow()


# ── connections ─────────────────────────────────────────────────────────────

def adapter_class(conn) -> Optional[type]:
    """The connector's adapter class when it is a two-way ticketing connector, else None."""
    meta = get_provider_meta(getattr(conn, "integration_type", "") or "")
    cls = meta.adapter_cls if meta and meta.category == "ticketing" else None
    return cls if cls and cls.get_record is not TicketingAdapter.get_record else None


def label(conn) -> str:
    meta = get_provider_meta(conn.integration_type)
    return meta.label if meta else conn.integration_type


def ticketing_connections(db: Session, tid: int) -> List[IntegrationConnection]:
    rows = (db.query(IntegrationConnection)
            .filter(IntegrationConnection.tenant_id == tid, IntegrationConnection.category == "ticketing")
            .order_by(IntegrationConnection.id).all())
    return [c for c in rows if adapter_class(c)]


def get_connection(db: Session, tid: int, cid: int) -> IntegrationConnection:
    conn = (db.query(IntegrationConnection)
            .filter(IntegrationConnection.id == cid, IntegrationConnection.tenant_id == tid).first())
    if not conn or not adapter_class(conn):
        raise LookupError("Ticketing connection not found.")
    return conn


def adapter_for(conn) -> TicketingAdapter:
    from grc.services.itsm_service import _build_adapter  # the one credential-decrypting factory
    return _build_adapter(conn)


def config_row(db: Session, tid: int, conn) -> HDItsmSyncConfig:
    cfg = (db.query(HDItsmSyncConfig)
           .filter(HDItsmSyncConfig.tenant_id == tid, HDItsmSyncConfig.connection_id == conn.id).first())
    if cfg is None:
        from .sync_config import suggested_maps
        status_map, priority_map = suggested_maps(db, tid, adapter_class(conn))
        cfg = HDItsmSyncConfig(tenant_id=tid, connection_id=conn.id, status_map=status_map,
                               priority_map=priority_map, group_map=[], directions=dict(DEFAULT_DIRECTIONS))
        db.add(cfg)
        db.flush()
    return cfg


# ── values + mapping ────────────────────────────────────────────────────────

def _norm(v: Any) -> str:
    return str(v).strip().lower() if v not in (None, "") else ""


def hd_values(ticket: HDTicket) -> Dict[str, Optional[str]]:
    pr = ticket.priority
    return {"status": ticket.status.label_agent if ticket.status else None,
            "priority": (pr.name or pr.level) if pr else None,
            "assignee": (ticket.assigned_agent or "").lower() or None,
            "group": ticket.team.name if ticket.team else None,
            "resolution": ticket.resolution_details or None}


def ext_values(rec, readable) -> Dict[str, Optional[str]]:
    out = {f: (getattr(rec, f, None) or None) for f in readable}
    if out.get("assignee"):
        out["assignee"] = out["assignee"].lower()
    return out


def _rows(cfg: HDItsmSyncConfig, field: str) -> List[dict]:
    return [r for r in (getattr(cfg, f"{field}_map") or []) if isinstance(r, dict)]


def map_out(cfg: HDItsmSyncConfig, field: str, value: Any) -> Optional[str]:
    """Help Desk value -> the external value (status / priority / group via the map)."""
    if field not in MAPPED:
        return value
    hit = next((r for r in _rows(cfg, field) if _norm(value) and _norm(r.get("hd")) == _norm(value)), None)
    return str(hit["ext"]) if hit and hit.get("ext") not in (None, "") else None


def map_in(cfg: HDItsmSyncConfig, field: str, value: Any) -> Optional[str]:
    if field not in MAPPED:
        return value
    hit = next((r for r in _rows(cfg, field) if _norm(value) and _norm(r.get("ext")) == _norm(value)), None)
    return hit.get("hd") if hit else None


def _hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text or "").strip().lower()[:4000].encode()).hexdigest()[:32]


def _plain(content: Optional[str]) -> str:
    from grc.modules.helpdesk_native.channels import _plain as plain
    return plain(content or "")


# ── log ─────────────────────────────────────────────────────────────────────

def log(db: Session, tid: int, conn_id: int, *, direction: str, action: str, result: str,
        ticket_id: Optional[int] = None, link_id: Optional[int] = None, detail: Optional[dict] = None,
        error: Any = None) -> HDItsmSyncLog:
    err = str(error)[:500] if error else None
    if result == "error" and ticket_id:
        # the same failure on every poll is one log row (until someone retries it)
        last = (db.query(HDItsmSyncLog)
                .filter(HDItsmSyncLog.tenant_id == tid, HDItsmSyncLog.connection_id == conn_id,
                        HDItsmSyncLog.ticket_id == ticket_id, HDItsmSyncLog.action == action)
                .order_by(HDItsmSyncLog.id.desc()).first())
        if last and last.result == "error" and last.error == err and last.retried_at is None:
            return last
    row = HDItsmSyncLog(tenant_id=tid, connection_id=conn_id, ticket_id=ticket_id, link_id=link_id,
                        direction=direction, action=action, result=result, detail=detail, error=err)
    db.add(row)
    return row


# ── create ──────────────────────────────────────────────────────────────────

def _severity(ticket: HDTicket) -> str:
    pr = ticket.priority
    return _SEVERITY.get(_norm(pr.level if pr else ""), "medium")


def create_external(db: Session, tid: int, conn, cfg: HDItsmSyncConfig, ticket: HDTicket,
                    actor: Optional[str] = None, adapter: Optional[TicketingAdapter] = None) -> HDItsmTicketLink:
    """Create the external record for a Help Desk ticket, link it and run the first sync
    (which sends status, priority, assignee, group and the conversation). Idempotent."""
    link = (db.query(HDItsmTicketLink)
            .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.ticket_id == ticket.id,
                    HDItsmTicketLink.connection_id == conn.id).first())
    if link and link.external_id:
        return link
    adapter = adapter or adapter_for(conn)
    req = TicketRequest(kind="ticket", summary=(ticket.subject or f"Ticket {ticket.id}")[:255],
                        description=f"{_plain(ticket.description)}\n\nCAIVA Help Desk ticket #{ticket.id}".strip(),
                        severity=_severity(ticket), external_id=str(ticket.id))
    try:
        ext_id = str(adapter.create_ticket(req))
    except Exception as exc:  # noqa: BLE001 — adapters raise clean, secret-free messages
        log(db, tid, conn.id, direction="out", action="create", result="error", ticket_id=ticket.id, error=exc)
        db.commit()
        raise SyncError(f"{label(conn)} did not create the record: {str(exc)[:300]}") from exc
    link = link or HDItsmTicketLink(tenant_id=tid, ticket_id=ticket.id, connection_id=conn.id, created_by=actor)
    link.external_id, link.external_url = ext_id, adapter.record_url(ext_id)
    link.hd_state, link.ext_state, link.sent_keys, link.seen_ext, link.sent_hashes = {}, {}, [], [], []
    db.add(link)
    db.flush()
    log(db, tid, conn.id, direction="out", action="create", result="ok", ticket_id=ticket.id, link_id=link.id,
        detail={"external_id": ext_id})
    db.commit()
    reconcile(db, tid, conn, cfg, link, adapter)
    return link


# ── reconcile ───────────────────────────────────────────────────────────────

def reconcile(db: Session, tid: int, conn, cfg: HDItsmSyncConfig, link: HDItsmTicketLink,
              adapter: Optional[TicketingAdapter] = None) -> dict:
    with _locks[link.id]:
        return _reconcile(db, tid, conn, cfg, link, adapter or adapter_for(conn))


def _winner(rule: str, ticket: HDTicket, rec) -> str:
    if rule == "hd_wins":
        return "help_desk"
    if rule == "external_wins":
        return "external"
    hd_t = (ticket.updated_at or datetime.min).replace(tzinfo=timezone.utc)  # stored naive UTC
    ext_t = rec.updated_at
    if ext_t is not None and ext_t.tzinfo is None:
        ext_t = ext_t.replace(tzinfo=timezone.utc)
    return "external" if ext_t is not None and ext_t > hd_t else "help_desk"


def _reconcile(db: Session, tid: int, conn, cfg: HDItsmSyncConfig, link: HDItsmTicketLink,
               adapter: TicketingAdapter) -> dict:
    ticket = db.query(HDTicket).filter(HDTicket.id == link.ticket_id, HDTicket.tenant_id == tid).first()
    lg = lambda **kw: log(db, tid, conn.id, ticket_id=link.ticket_id, link_id=link.id, **kw)  # noqa: E731
    if not ticket:
        return {"ok": False, "error": "the Help Desk ticket no longer exists"}
    try:
        rec = adapter.get_record(link.external_id)
        if rec is None:
            raise SyncError(f"{link.external_id} no longer exists in {label(conn)}")
    except Exception as exc:  # noqa: BLE001
        link.last_error = str(exc)[:500]
        lg(direction="in", action="read", result="error", error=exc)
        db.commit()
        return {"ok": False, "error": link.last_error}

    first = link.last_synced_at is None
    dirs = {**DEFAULT_DIRECTIONS, **(cfg.directions or {})}
    readable = adapter.readable
    hd_now, hd_old = hd_values(ticket), dict(link.hd_state or {})
    ext_now, ext_old = ext_values(rec, readable), dict(link.ext_state or {})
    outs: Dict[str, Any] = {}
    ins: Dict[str, Any] = {}
    for f in FIELDS:
        d = dirs.get(f, "both")
        if d == "off":
            continue
        can_out, can_in = d in ("out", "both"), d in ("in", "both") and f in readable
        hd_ch = hd_now.get(f) != hd_old.get(f)
        ext_ch = can_in and not first and _norm(ext_now.get(f)) != _norm(ext_old.get(f))
        if hd_ch and ext_ch:
            if ext_now.get(f) and _norm(map_out(cfg, f, hd_now.get(f))) == _norm(ext_now.get(f)):
                continue  # both sides moved to the same value
            winner = _winner(cfg.conflict_rule, ticket, rec) if can_out else "external"
            lg(direction="in" if winner == "external" else "out", action="conflict", result="conflict",
               detail={"field": f, "help_desk": hd_now.get(f), "external": ext_now.get(f),
                       "winner": winner, "rule": cfg.conflict_rule})
            (ins if winner == "external" else outs)[f] = (ext_now if winner == "external" else hd_now).get(f)
        elif hd_ch and can_out:
            outs[f] = hd_now.get(f)
        elif ext_ch:
            ins[f] = ext_now.get(f)

    hashes: Set[str] = set(link.sent_hashes or [])
    pushed, out_failed = _push_fields(adapter, cfg, link, outs, ext_now, hashes, lg, label(conn))
    in_failed = _apply_fields(db, tid, conn, cfg, ticket, rec, ins, lg)
    errors = _sync_comments(db, tid, conn, link, ticket, rec, adapter, dirs, first, hashes, lg)
    errors += _sync_attachments(db, tid, link, ticket, adapter, dirs, lg)

    db.refresh(ticket)
    hd_after = hd_values(ticket)
    link.hd_state = {f: (hd_old.get(f) if f in out_failed else hd_after.get(f)) for f in FIELDS}
    new_ext = {f: ext_now.get(f) for f in readable}
    new_ext.update({f: ext_old.get(f) for f in in_failed})
    new_ext.update({f: v for f, v in pushed.items() if f in readable})
    link.ext_state = new_ext
    link.sent_hashes = sorted(hashes)
    link.last_synced_at = _now()
    failed = sorted(out_failed | in_failed)
    link.last_error = (f"Not synced: {', '.join(failed)}" if failed else errors[0] if errors else None)
    db.commit()
    return {"ok": not failed and not errors, "pushed": sorted(pushed), "applied": sorted(set(ins) - in_failed),
            "failed": failed, "errors": errors}


def _push_fields(adapter, cfg, link, outs, ext_now, hashes, lg, tool) -> Tuple[Dict[str, str], Set[str]]:
    changes: Dict[str, str] = {}
    for f, v in outs.items():
        mapped = map_out(cfg, f, v) if v else None
        if f in adapter.readable and mapped is not None and _norm(mapped) == _norm(ext_now.get(f)):
            continue  # already the value out there
        why = None
        if v in (None, ""):
            why = "a cleared value is not sent"
        elif f == "resolution" and f not in adapter.writable:
            continue  # sent below as a comment
        elif f not in adapter.writable:
            why = f"{tool} has no {f} field the sync can set"
        elif map_out(cfg, f, v) is None:
            why = f"no mapping for '{v}': add it on the mapping screen"
        if why:
            lg(direction="out", action=f, result="skipped", detail={"help_desk": v}, error=why)
        else:
            changes[f] = map_out(cfg, f, v)
    failed: Set[str] = set()
    if changes:
        try:
            adapter.push_changes(link.external_id, dict(changes))
            for f, ext in changes.items():
                lg(direction="out", action=f, result="ok", detail={"help_desk": outs[f], "external": ext})
        except Exception as exc:  # noqa: BLE001
            failed = set(changes)
            for f in changes:
                lg(direction="out", action=f, result="error", detail={"help_desk": outs[f]}, error=exc)
            changes = {}
    if outs.get("resolution") and "resolution" not in adapter.writable:
        text = f"Resolution: {outs['resolution']}"
        try:
            adapter.add_comment(link.external_id, text, True)
            hashes.add(_hash(text))
            lg(direction="out", action="resolution", result="ok", detail={"as": "comment"})
        except Exception as exc:  # noqa: BLE001
            failed.add("resolution")
            lg(direction="out", action="resolution", result="error", error=exc)
    return changes, failed


# ── inbound ─────────────────────────────────────────────────────────────────

def _fallback_status(db: Session, tid: int, ticket: HDTicket, normalised: Optional[str]) -> Optional[str]:
    """No status mapping row: the first enabled Help Desk status of the same category."""
    cat = _CATEGORY.get(normalised or "")
    if not cat:
        return None
    rows = (db.query(HDTicketStatus)
            .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.category == cat,
                    HDTicketStatus.enabled == True).all())  # noqa: E712
    rows = [s for s in rows if s.process in (ticket.process, "shared", None)]
    rows.sort(key=lambda s: (0 if s.process == ticket.process else 1, s.order if s.order is not None else 9999, s.id))
    return rows[0].label_agent if rows else None


def _apply_one(db: Session, tid: int, ticket: HDTicket, f: str, value: str, actor: str) -> Optional[str]:
    """Write one inbound value through the normal Help Desk operations. Returns an error or None."""
    from grc.modules.helpdesk_native import tickets as T
    name = str(ticket.id)
    if f == "status":
        r = T.set_status(db, tid, name, value, actor_email=actor)
    elif f == "priority":
        r = T.update(db, tid, name, {"priority": value}, actor_email=actor)
    elif f == "group":
        r = T.assign(db, tid, name, team=value, actor_email=actor)
    elif f == "assignee":
        agent = (db.query(HDAgent).filter(HDAgent.tenant_id == tid, func.lower(HDAgent.user) == value.lower()).first())
        if not agent:
            return f"{value} is not a Help Desk agent here"
        r = T.assign(db, tid, name, agent=agent.user, actor_email=actor)
    else:  # resolution
        from grc.modules.helpdesk_native.audit import hd_audit
        before = ticket.resolution_details
        ticket.resolution_details = value
        T._activity(db, tid, ticket, "resolution notes updated by the ITSM sync")
        db.commit()
        hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.update", entity="ticket",
                 entity_id=ticket.id, before={"resolution_details": bool(before)}, after={"resolution_details": True})
        db.commit()
        r = {"ok": True}
    return None if r.get("ok") else str(r.get("error") or "refused")


def _apply_fields(db, tid, conn, cfg, ticket, rec, ins, lg) -> Set[str]:
    failed: Set[str] = set()
    actor = f"itsm:{conn.integration_type}"
    token = _INBOUND.set(True)  # origin tag: the events these writes raise are not synced back out
    try:
        for f, v in ins.items():
            hd = map_in(cfg, f, v)
            if f == "status" and hd is None:
                hd = _fallback_status(db, tid, ticket, rec.normalised_status)
            if hd in (None, ""):
                lg(direction="in", action=f, result="skipped", detail={"external": v},
                   error=f"no mapping for '{v}': add it on the mapping screen")
                continue
            if _norm(hd) == _norm(hd_values(ticket).get(f)):
                continue
            err = _apply_one(db, tid, ticket, f, hd, actor)
            if err:
                failed.add(f)
                lg(direction="in", action=f, result="error", detail={"external": v, "help_desk": hd}, error=err)
            else:
                lg(direction="in", action=f, result="ok", detail={"external": v, "help_desk": hd})
    finally:
        _INBOUND.reset(token)
    db.commit()
    return failed


# ── comments + attachments ──────────────────────────────────────────────────

def _hd_comments(db: Session, tid: int, ticket: HDTicket) -> List[Tuple[datetime, str, Optional[str], str, bool]]:
    comms = (db.query(HDCommunication)
             .filter(HDCommunication.tenant_id == tid, HDCommunication.reference_ticket_id == ticket.id).all())
    notes = (db.query(HDTicketComment)
             .filter(HDTicketComment.tenant_id == tid, HDTicketComment.reference_ticket_id == ticket.id).all())
    items = [(c.communication_date or c.created_at or datetime.min, f"c{c.id}", c.sender, c.content, True) for c in comms]
    items += [(n.created_at or datetime.min, f"n{n.id}", n.commented_by, n.content, False) for n in notes]
    return sorted(items, key=lambda x: (x[0], x[1]))


def _sync_comments(db, tid, conn, link, ticket, rec, adapter, dirs, first, hashes, lg) -> List[str]:
    d = dirs.get("comments", "both")
    sent, seen = set(link.sent_keys or []), set(link.seen_ext or [])
    errors: List[str] = []
    if first:
        seen |= {c.id for c in rec.comments}  # what the record already holds (e.g. the description) stays there
    tool = label(conn)
    if d in ("in", "both"):
        for c in rec.comments:
            if c.id in seen:
                continue
            seen.add(c.id)
            if not (c.body or "").strip() or _hash(c.body) in hashes:
                continue  # empty, or our own comment coming back
            who = f" ({c.author})" if c.author else ""
            content = (f"<p><em>From {html.escape(tool)}{html.escape(who)}</em></p>"
                       f"<p>{html.escape(c.body).replace(chr(10), '<br>')}</p>")
            if c.public:
                row = HDCommunication(tenant_id=tid, reference_ticket_id=ticket.id, sent_or_received="Sent",
                                      sender=tool, content=content, communication_date=_now())
            else:
                row = HDTicketComment(tenant_id=tid, reference_ticket_id=ticket.id, content=content, commented_by=tool)
            db.add(row)
            db.flush()
            sent.add(f"{'c' if c.public else 'n'}{row.id}")
            lg(direction="in", action="comment", result="ok", detail={"external_comment": c.id, "public": c.public})
    if d in ("out", "both"):
        for _, key, who, content, public in _hd_comments(db, tid, ticket):
            if key in sent:
                continue
            text = _plain(content)
            if not text:
                sent.add(key)
                continue
            body = f"{who or 'CAIVA Help Desk'} (CAIVA Help Desk):\n{text}"
            try:
                adapter.add_comment(link.external_id, body, public)
            except Exception as exc:  # noqa: BLE001
                lg(direction="out", action="comment", result="error", detail={"comment": key}, error=exc)
                errors.append(f"comment not sent: {str(exc)[:200]}")
                break  # keep order: the rest go on the next sync
            sent.add(key)
            hashes.add(_hash(body))
            lg(direction="out", action="comment", result="ok", detail={"comment": key, "public": public})
    link.sent_keys, link.seen_ext = sorted(sent), sorted(seen)
    return errors


def _sync_attachments(db, tid, link, ticket, adapter, dirs, lg) -> List[str]:
    if not adapter.supports_attachments or dirs.get("attachments", "out") not in ("out", "both"):
        return []
    from grc.modules.helpdesk_native.attachments import _storage_dir
    sent = set(link.sent_keys or [])
    errors: List[str] = []
    rows = (db.query(HDAttachment).filter(HDAttachment.tenant_id == tid, HDAttachment.ticket_id == ticket.id)
            .order_by(HDAttachment.id).all())
    for a in rows:
        key = f"a{a.id}"
        if key in sent:
            continue
        if (a.size_bytes or 0) > MAX_ATTACHMENT or not _STORAGE_KEY.match(a.storage_key or ""):
            sent.add(key)
            lg(direction="out", action="attachment", result="skipped", detail={"file": a.filename},
               error="over 10 MB" if (a.size_bytes or 0) > MAX_ATTACHMENT else "file not stored")
            continue
        try:
            with open(os.path.join(_storage_dir(tid), a.storage_key), "rb") as fh:
                adapter.add_attachment(link.external_id, a.filename, fh.read(), a.content_type or "application/octet-stream")
        except Exception as exc:  # noqa: BLE001
            lg(direction="out", action="attachment", result="error", detail={"file": a.filename}, error=exc)
            errors.append(f"attachment not sent: {str(exc)[:200]}")
            break
        sent.add(key)
        lg(direction="out", action="attachment", result="ok", detail={"file": a.filename})
    link.sent_keys = sorted(sent)
    return errors


# ── triggers ────────────────────────────────────────────────────────────────

def on_event(db: Session, tid: int, event: str, ticket) -> int:
    """tickets._emit hook (after commit): sync a linked ticket, or create it out there when
    the connection auto-creates. Runs in the background; never raises."""
    if _INBOUND.get():
        return 0
    try:
        cfgs = (db.query(HDItsmSyncConfig)
                .filter(HDItsmSyncConfig.tenant_id == tid, HDItsmSyncConfig.enabled.is_(True)).all())
        if not cfgs:
            return 0
        linked = {cid for (cid,) in db.query(HDItsmTicketLink.connection_id)
                  .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.ticket_id == ticket.id)}
        jobs = [c.connection_id for c in cfgs
                if c.connection_id in linked or (event == "ticket_created" and c.auto_create)]
        make = sessionmaker(bind=db.get_bind())
        for cid in jobs:
            threading.Thread(target=_run_job, args=(make, tid, cid, ticket.id), daemon=True).start()
        return len(jobs)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("itsm sync on_event %s failed", event, exc_info=True)
        return 0


def sync_ticket(db: Session, tid: int, cid: int, ticket_id: int, actor: Optional[str] = None) -> dict:
    """Create-or-sync one ticket on one connection, now."""
    conn = get_connection(db, tid, cid)
    cfg = config_row(db, tid, conn)
    link = (db.query(HDItsmTicketLink)
            .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.ticket_id == ticket_id,
                    HDItsmTicketLink.connection_id == cid).first())
    if link and link.external_id:
        return reconcile(db, tid, conn, cfg, link)
    ticket = db.query(HDTicket).filter(HDTicket.id == ticket_id, HDTicket.tenant_id == tid).first()
    if not ticket:
        raise LookupError("Ticket not found.")
    link = create_external(db, tid, conn, cfg, ticket, actor=actor)
    return {"ok": True, "external_id": link.external_id, "external_url": link.external_url}


def _run_job(make_session, tid: int, cid: int, ticket_id: int) -> None:
    s = make_session()
    try:
        sync_ticket(s, tid, cid, ticket_id)
    except Exception:  # noqa: BLE001 — recorded in the sync log where it matters
        s.rollback()
        logger.warning("itsm sync job conn=%s ticket=%s failed", cid, ticket_id, exc_info=True)
    finally:
        s.close()


def poll(db: Session) -> Dict[str, int]:
    """Scheduled sync of every enabled connection's open (or recently resolved) links."""
    out = {"connections": 0, "links": 0, "errors": 0}
    cutoff = _now() - timedelta(days=RECENT_DAYS)
    for cfg in db.query(HDItsmSyncConfig).filter(HDItsmSyncConfig.enabled.is_(True)).all():
        conn = db.query(IntegrationConnection).filter(IntegrationConnection.id == cfg.connection_id,
                                                      IntegrationConnection.tenant_id == cfg.tenant_id).first()
        if not conn or conn.is_active is False or not adapter_class(conn):
            continue
        out["connections"] += 1
        try:
            adapter = adapter_for(conn)
        except Exception:  # noqa: BLE001
            logger.warning("itsm sync poll: adapter for connection %s failed", conn.id, exc_info=True)
            continue
        links = (db.query(HDItsmTicketLink).join(HDTicket, HDTicket.id == HDItsmTicketLink.ticket_id)
                 .filter(HDItsmTicketLink.tenant_id == cfg.tenant_id, HDItsmTicketLink.connection_id == conn.id,
                         HDItsmTicketLink.external_id.isnot(None),
                         or_(HDTicket.status_category.is_(None), HDTicket.status_category != "Resolved",
                             HDTicket.updated_at >= cutoff))
                 .order_by(func.coalesce(HDItsmTicketLink.last_synced_at, datetime(1970, 1, 1)))
                 .limit(POLL_BATCH).all())
        for link in links:
            out["links"] += 1
            try:
                if not reconcile(db, cfg.tenant_id, conn, cfg, link, adapter).get("ok"):
                    out["errors"] += 1
            except Exception:  # noqa: BLE001
                db.rollback()
                out["errors"] += 1
                logger.warning("itsm sync poll: link %s failed", link.id, exc_info=True)
        cfg.last_poll_at = _now()
        db.commit()
    return out


# ── inbound webhook ─────────────────────────────────────────────────────────

def _sign(secret: str, data: bytes) -> bytes:
    return hmac.new(secret.encode(), data, hashlib.sha256).digest()


def _fresh(ts: str) -> bool:
    try:
        t = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return abs(datetime.now(timezone.utc) - t) <= WEBHOOK_SKEW


def verify_webhook(mode: Optional[str], secret: Optional[str], body: bytes, headers) -> bool:
    """hub_sha256: X-Hub-Signature "sha256=<hex>" (Jira). zendesk: base64 HMAC of timestamp+body
    in X-Zendesk-Webhook-Signature, timestamp within 5 minutes. token: X-CAIVA-Token equal to the
    secret, or X-CAIVA-Signature "sha256=<hex HMAC of the body>". Constant-time compares."""
    if not mode or not secret:
        return False
    h = {str(k).lower(): str(v) for k, v in dict(headers).items()}
    eq = lambda a, b: hmac.compare_digest(a.encode(), b.encode())  # noqa: E731
    if mode == "hub_sha256":
        return eq(h.get("x-hub-signature", ""), "sha256=" + _sign(secret, body).hex())
    if mode == "zendesk":
        ts = h.get("x-zendesk-webhook-signature-timestamp", "")
        return bool(ts) and _fresh(ts) and eq(h.get("x-zendesk-webhook-signature", ""),
                                              base64.b64encode(_sign(secret, ts.encode() + body)).decode())
    if h.get("x-caiva-token"):
        return eq(h["x-caiva-token"], secret)
    sig = h.get("x-caiva-signature", "")
    return bool(sig) and eq(sig, "sha256=" + _sign(secret, body).hex())


def webhook_secret(cfg: HDItsmSyncConfig) -> Optional[str]:
    from grc.services.connector_credentials import decrypt_credentials
    return (decrypt_credentials(cfg.webhook_secret_enc) or {}).get("secret") if cfg.webhook_secret_enc else None


def handle_webhook(db: Session, conn, body: bytes, headers) -> Tuple[int, dict, Optional[Tuple[str, int]]]:
    """Verify and route one webhook. Returns (HTTP status, body, job) where job is
    ("link", link_id) or ("vuln", connection_id) for the caller to run in the background."""
    tid = conn.tenant_id
    cls = adapter_class(conn)
    cfg = (db.query(HDItsmSyncConfig)
           .filter(HDItsmSyncConfig.tenant_id == tid, HDItsmSyncConfig.connection_id == conn.id).first())
    if not cfg or not cfg.enabled:
        return 409, {"detail": "Two-way sync is off for this connection."}, None
    if not cls.webhook_mode:
        return 404, {"detail": f"{label(conn)} is synced by the scheduled poll; it has no webhook."}, None
    if not verify_webhook(cls.webhook_mode, webhook_secret(cfg), body, headers):
        log(db, tid, conn.id, direction="in", action="webhook", result="rejected", error="signature or token check failed")
        db.commit()
        return 401, {"detail": "Signature check failed."}, None
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, {"detail": "The body must be JSON."}, None
    ext_id = cls.webhook_record_id(payload)
    link = None
    if ext_id:
        link = (db.query(HDItsmTicketLink)
                .filter(HDItsmTicketLink.tenant_id == tid, HDItsmTicketLink.connection_id == conn.id,
                        HDItsmTicketLink.external_id == ext_id).first())
    if link:
        log(db, tid, conn.id, direction="in", action="webhook", result="ok", ticket_id=link.ticket_id,
            link_id=link.id, detail={"external_id": ext_id})
        db.commit()
        return 202, {"matched": True}, ("link", link.id)
    from grc.models import VulnTicketLink
    if ext_id and db.query(VulnTicketLink.id).filter(VulnTicketLink.tenant_id == tid, VulnTicketLink.connection_id == conn.id,
                                                     VulnTicketLink.external_ticket_id == ext_id).first():
        log(db, tid, conn.id, direction="in", action="webhook", result="ok", detail={"external_id": ext_id, "vulnerability": True})
        db.commit()
        return 202, {"matched": True}, ("vuln", conn.id)
    log(db, tid, conn.id, direction="in", action="webhook", result="skipped", detail={"external_id": ext_id},
        error="no Help Desk ticket is linked to this record")
    db.commit()
    return 202, {"matched": False}, None


def run_webhook_job(db: Session, conn, job: Tuple[str, int]) -> None:
    """Background half of a webhook: sync the link now (or refresh vulnerability ticket statuses)."""
    tid = conn.tenant_id
    if job[0] == "vuln":
        from grc.services import itsm_service
        itsm_service.sync_ticket_statuses(db, conn)  # status + remediation plan (resolved -> applied)
        db.commit()
        return
    link = db.query(HDItsmTicketLink).filter(HDItsmTicketLink.id == job[1], HDItsmTicketLink.tenant_id == tid).first()
    if link:
        reconcile(db, tid, conn, config_row(db, tid, conn), link)


# ── retry ───────────────────────────────────────────────────────────────────

def retry(db: Session, tid: int, log_id: int, actor: Optional[str]) -> dict:
    row = db.query(HDItsmSyncLog).filter(HDItsmSyncLog.id == log_id, HDItsmSyncLog.tenant_id == tid).first()
    if not row:
        raise LookupError("Sync log entry not found.")
    if row.result != "error" or not row.ticket_id:
        raise ValueError("Only a failed ticket step can be retried.")
    row.retried_at = _now()
    db.commit()
    try:
        res = sync_ticket(db, tid, row.connection_id, row.ticket_id, actor=actor)
    except SyncError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": bool(res.get("ok", True)), **{k: v for k, v in res.items() if k != "ok"}}
