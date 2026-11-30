"""Escalation rules page KPI strip (r13): rules enabled, tickets escalated and outages
detected in the last 7 days, each with exactly the records its number counts so every
tile drills (count == len(records) unless capped, then `total` says so).

  escalated  distinct tickets with an escalation firing in the window: the built-in SLA
             breach / tier move ("breach") or one of the rules here ("rule:<id>").
             Pre-breach warnings ("warn1/2:*") are notices, not escalations.
  outages    similar-incident clusters found in the window (grc_hd_cluster_suggestion),
             whatever was decided on them.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDClusterSuggestion, HDEscalationFiring, HDEscalationRule, HDTicket, get_db
from .common import iso, require_settings_view, tenant_id

WINDOW = timedelta(days=7)
CAP = 200
OUTAGE_STATUS = {"open": "Suggested", "accepted": "Declared", "dismissed": "Dismissed"}

router = APIRouter(prefix="/helpdesk")


def stats(db: Session, tid: int, now: Optional[datetime] = None) -> dict:
    since = (now or datetime.utcnow()) - WINDOW
    rules = {r.id: r for r in db.query(HDEscalationRule).filter(HDEscalationRule.tenant_id == tid)}
    fired = (db.query(HDEscalationFiring.ticket_id, HDEscalationFiring.key, HDEscalationFiring.rule_id,
                      HDEscalationFiring.created_at)
             .filter(HDEscalationFiring.tenant_id == tid, HDEscalationFiring.created_at >= since,
                     or_(HDEscalationFiring.key == "breach", HDEscalationFiring.key.like("rule:%")))
             .order_by(HDEscalationFiring.created_at.desc()).all())
    by_ticket: dict = {}
    for tid_, key, rid, at in fired:  # newest first: a ticket's first row is its latest escalation
        e = by_ticket.setdefault(tid_, {"at": at, "why": []})
        why = "SLA tier escalation" if key == "breach" else (rules[rid].name if rid in rules else "A deleted rule")
        if why not in e["why"]:
            e["why"].append(why)
    clusters = (db.query(HDClusterSuggestion)
                .filter(HDClusterSuggestion.tenant_id == tid, HDClusterSuggestion.created_at >= since)
                .order_by(HDClusterSuggestion.created_at.desc()).all())
    ids = set(by_ticket) | {c.ticket_id for c in clusters}
    subj = dict(db.query(HDTicket.id, HDTicket.subject)
                .filter(HDTicket.tenant_id == tid, HDTicket.id.in_(ids)).all()) if ids else {}
    escalated = [{"name": str(k), "subject": subj.get(k) or "Untitled ticket", "why": v["why"], "at": iso(v["at"])}
                 for k, v in by_ticket.items() if k in subj]
    outages = [{"name": str(c.ticket_id), "subject": subj.get(c.ticket_id) or "Untitled ticket",
                "incidents": len(c.member_ids or []), "status": OUTAGE_STATUS.get(c.status, "Suggested"),
                "rule": rules[c.rule_id].name if c.rule_id in rules else None, "at": iso(c.created_at)}
               for c in clusters if c.ticket_id in subj]
    return {
        "window_days": WINDOW.days,
        "rules_enabled": sum(1 for r in rules.values() if r.enabled),
        "rules_total": len(rules),
        "escalated": {"total": len(escalated), "records": escalated[:CAP]},
        "outages": {"total": len(outages), "records": outages[:CAP]},
    }


@router.get("/admin/escalation-rules/stats")
def get_stats(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return stats(db, tenant_id(db))
