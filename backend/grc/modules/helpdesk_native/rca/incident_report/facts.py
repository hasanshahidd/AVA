# Ported from Avacom (avacom/incident_report/facts.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What AVACOM knows about an incident, read once into a report version: the incident and its times, how fast it
was acknowledged and resolved, the latest root cause analysis, the approved fix and its trail, and where the RCA
was sent.

Every text that came from alerts, logs or the AI is masked (``grc.modules.helpdesk_native.rca.incident_report.masking``: secrets, card numbers,
IBANs and email addresses masked); hosts, services and times stay. The people who acted (who acknowledged,
approved, sent) are named as they signed in. Times to acknowledge and to resolve run from when the incident was
opened, as the overview's MTTA and MTTR do (``avacom.api.core.incident_overview_stats``).

The RCA is read whatever its shape: confidence graded with its basis, hypotheses and blind spots when the
analysis wrote them, else the AI's confidence reason and plain gaps.
"""

import datetime
from uuid import UUID

from grc.modules.helpdesk_native.rca.compat.sql import col, select

from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session, get_incident_by_id, ticket_actions
from grc.modules.helpdesk_native.rca.compat.models import ActionType
from grc.modules.helpdesk_native.rca.compat.models import AlertAudit
from grc.modules.helpdesk_native.rca.compat.models import IncidentSeverity, IncidentStatus
from grc.modules.helpdesk_native.rca.compat.models import IncidentAnalysis, IncidentAnalysisStatus, with_report
from grc.modules.helpdesk_native.rca.compat.models import RcaDelivery
from grc.modules.helpdesk_native.rca.rca.fix import latest_fix
from grc.modules.helpdesk_native.rca.incident_report.masking import Masker
from grc.modules.helpdesk_native.sla_state import UNRESOLVED_ENDS

FACTS_VERSION = 1
MAX_TEXT = 2000
MAX_ITEMS = 50
_ACTIVITY = (ActionType.INCIDENT_STATUS_CHANGE.value, ActionType.INCIDENT_ASSIGN.value)
_ACKNOWLEDGED = f"to {IncidentStatus.ACKNOWLEDGED.value}"
_RESOLVED = f"to {IncidentStatus.RESOLVED.value}"


def iso(moment: datetime.datetime | None) -> str | None:
    """Naive UTC, as the tables hold it, as ISO with a Z."""
    if moment is None:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return moment.replace(microsecond=0).isoformat() + "Z"


def _seconds(start: datetime.datetime | None, end: datetime.datetime | None) -> int | None:
    if start is None or end is None or end < start:  # a clock that ran backwards says nothing
        return None
    return int((end - start).total_seconds())


def duration(seconds: int | None) -> str:
    """2 h 05 min, 14 min, 40 s; a dash when unknown."""
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(seconds // 60, 60)
    if hours >= 48:
        return f"{hours // 24} d {hours % 24} h"
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


class _Masked:
    """Masks every text it is given and counts what it masked."""

    def __init__(self):
        self.redact = Masker()

    def text(self, value, limit: int = MAX_TEXT) -> str:
        text = " ".join(self.redact.text(value if isinstance(value, str) else str(value or "")).split())
        return text if len(text) <= limit else text[: limit - 1] + "…"

    def texts(self, values) -> list[str]:
        return [self.text(v, 200) for v in values or [] if isinstance(v, str) and v.strip()][:MAX_ITEMS]


def _objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)][:MAX_ITEMS] if isinstance(value, list) else []


def _severity(number) -> str | None:
    try:
        return IncidentSeverity.from_number(number).value
    except (ValueError, TypeError):
        return None


def _activity(session, tenant_id: str, incident_id: UUID) -> list[AlertAudit]:
    rows = session.exec(
        select(AlertAudit)
        .where(AlertAudit.tenant_id == tenant_id, AlertAudit.fingerprint == str(incident_id),
               col(AlertAudit.action).in_(_ACTIVITY))
        .order_by(col(AlertAudit.timestamp))
    ).all()
    # CAIVA: the ticket holds its own first response and resolution (Avacom audits each status change)
    from grc.modules.helpdesk_native.rca.compat.db import status_changes
    return sorted([*rows, *status_changes(session, tenant_id, incident_id)], key=lambda row: row.timestamp)


def _first(rows: list[AlertAudit], ending: str) -> AlertAudit | None:
    return next((row for row in rows if row.action == ActionType.INCIDENT_STATUS_CHANGE.value
                 and (row.description or "").endswith(ending)), None)


def latest_rca(session, tenant_id: str, incident_id: UUID) -> IncidentAnalysis | None:
    """The newest finished analysis that wrote an RCA (a later failed run does not hide it)."""
    rows = session.exec(
        select(IncidentAnalysis)
        .where(IncidentAnalysis.tenant_id == tenant_id, IncidentAnalysis.incident_id == incident_id,
               IncidentAnalysis.status == IncidentAnalysisStatus.DONE.value,
               with_report())
        .order_by(col(IncidentAnalysis.finished_at).desc(), col(IncidentAnalysis.created_at).desc())
        .limit(5)
    ).all()
    return next((row for row in rows if isinstance(row.report, dict) and row.report), None)


def _basis(cause: dict, m: _Masked) -> list[str]:
    """Why the confidence is what it is: the graded basis's reasons, else the AI's own reason."""
    basis = cause.get("confidence_basis") if isinstance(cause.get("confidence_basis"), dict) else {}
    reasons = [m.text(r.get("text"), 400) for r in _objects(basis.get("reasons")) if r.get("text")]
    if reasons:
        return reasons
    reason = cause.get("confidence_reason")
    return [m.text(reason, 600)] if isinstance(reason, str) and reason.strip() else []


def _blind_spots(report: dict, m: _Masked) -> list[dict]:
    spots = [{"area": m.text(s.get("area"), 20) or "other", "text": m.text(s.get("text"), 400)}
             for s in _objects(report.get("blind_spots")) if s.get("text")]
    if spots:
        return spots
    return [{"area": "other", "text": text} for text in m.texts(report.get("gaps"))]


def _rca(analysis: IncidentAnalysis | None, m: _Masked) -> dict | None:
    if analysis is None:
        return None
    report = analysis.report
    cause = report.get("probable_cause") if isinstance(report.get("probable_cause"), dict) else {}
    meta = analysis.report_meta if isinstance(analysis.report_meta, dict) else {}
    confidence = cause.get("confidence") if cause.get("confidence") in ("high", "medium", "low") else None
    claimed = cause.get("claimed_confidence")
    return {
        "analysis_id": str(analysis.id),
        "finished_at": iso(analysis.finished_at),
        "model": m.text(meta.get("model"), 80) or None,
        "title": m.text(report.get("title"), 300),
        "summary": m.text(report.get("summary")),
        "category": m.text(report.get("category"), 40) or None,
        "component": m.text(report.get("component"), 200) or None,
        "cause": m.text(cause.get("statement")),
        "confidence": confidence,
        "claimed_confidence": claimed if claimed in ("high", "medium", "low") and claimed != confidence else None,
        "confidence_basis": _basis(cause, m),
        "supported": cause.get("supported") is not False,
        "hypotheses": [{"statement": m.text(h.get("statement"), 600),
                        "status": h.get("status") if h.get("status") in ("confirmed", "likely", "ruled_out")
                        else "likely"}
                       for h in _objects(report.get("hypotheses")) if h.get("statement")],
        "findings": [m.text(f.get("claim"), 600) for f in _objects(report.get("findings")) if f.get("claim")],
        "timeline": [{"at": m.text(t.get("time"), 40), "event": m.text(t.get("event"), 600)}
                     for t in _objects(report.get("timeline")) if t.get("event")],
        "impact": m.text(report.get("impact")),
        "owner": m.text((report.get("owner") or {}).get("team"), 200) if isinstance(report.get("owner"), dict)
        else "",
        "related": [{"name": m.text(r.get("name") or r.get("id"), 300), "reason": m.text(r.get("reason"), 400),
                     "incident_id": str(r["incident_id"]) if r.get("incident_id") else None}
                    for r in _objects(report.get("related_incidents"))],
        "blind_spots": _blind_spots(report, m),
        "masked_for_ai": meta.get("redactions") if isinstance(meta.get("redactions"), dict) else {},
    }


def _fix(tenant_id: str, incident_id: UUID, session, m: _Masked) -> dict | None:
    fix = latest_fix(tenant_id, incident_id, session=session)
    if fix is None:
        return None
    return {
        "id": str(fix.id),
        "status": fix.status,
        "prepared_by": fix.requested_by,
        "prepared_at": iso(fix.created_at),
        "edited_by": [e for e in fix.editors or [] if isinstance(e, str)],
        "decided_by": fix.decided_by,
        "decided_at": iso(fix.decided_at),
        "comment": m.text(fix.decision_comment, 600) or None,
        "change_ticket": m.text(fix.change_ticket, 100) or None,
        "audit_trail": "incident activity and MSN" if fix.audit_sink == "msn" else "incident activity",
        "digest": fix.approved_digest,
        "finished_at": iso(fix.finished_at),
        "steps": [{"number": s.get("number"), "action": m.text(s.get("action"), 600),
                   "host": m.text(s.get("host"), 255), "command": m.text(s.get("command"), 600),
                   "status": s.get("status"), "done_by": s.get("done_by"), "exit_code": s.get("exit_code"),
                   "finished_at": s.get("finished_at"), "simulated": (s.get("runner") or {}).get("kind") == "simulated"}
                  for s in _objects(fix.steps)],
    }


def _deliveries(session, tenant_id: str, incident_id: UUID, m: _Masked) -> list[dict]:
    rows = session.exec(
        select(RcaDelivery)
        .where(RcaDelivery.tenant_id == tenant_id, RcaDelivery.incident_id == incident_id)
        .order_by(col(RcaDelivery.sent_at))
        .limit(MAX_ITEMS)
    ).all()
    return [{"route": m.text(d.route_name, 200), "channel": d.provider_type, "status": d.status,
             "sent_by": d.sent_by, "sent_at": iso(d.sent_at), "trigger": d.trigger,
             "reference": m.text(d.reference, 100) or None} for d in rows]


def _timeline(incident: dict, rca: dict | None, fix: dict | None, deliveries: list[dict]) -> list[dict]:
    """Everything dated, in order: the incident's own moments, the RCA's events, the fix and the deliveries."""
    events = [{"at": incident["started_at"], "event": "First alert of the incident", "source": "incident"},
              {"at": incident["opened_at"], "event": "Incident opened in CAIVA", "source": "incident"}]
    if incident["acknowledged_at"]:
        who = f" by {incident['acknowledged_by']}" if incident["acknowledged_by"] else ""
        events.append({"at": incident["acknowledged_at"], "event": f"Acknowledged{who}", "source": "incident"})
    if incident["resolved_at"]:
        events.append({"at": incident["resolved_at"], "event": "Resolved", "source": "incident"})
    if incident.get("cancelled_at"):
        events.append({"at": incident["cancelled_at"], "event": incident.get("status") or "Cancelled", "source": "incident"})
    for item in (rca or {}).get("timeline", []):
        events.append({"at": item["at"], "event": item["event"], "source": "rca"})
    if rca:
        events.append({"at": rca["finished_at"], "event": "Root cause analysis written", "source": "rca"})
    if fix:
        events.append({"at": fix["prepared_at"], "event": f"Fix prepared by {fix['prepared_by']}", "source": "fix"})
        if fix["decided_at"]:
            verb = "rejected" if fix["status"] == "rejected" else "approved"
            ticket = f" under {fix['change_ticket']}" if fix["change_ticket"] else ""
            events.append({"at": fix["decided_at"], "event": f"Fix {verb} by {fix['decided_by']}{ticket}",
                           "source": "fix"})
        for step in fix["steps"]:
            if step["finished_at"] and step["status"] in ("done", "failed"):
                who = f" by {step['done_by']}" if step["done_by"] else ""
                events.append({"at": step["finished_at"], "event": f"Fix step {step['number']} {step['status']}{who}: "
                                                                    f"{step['action']}", "source": "fix"})
    for delivery in deliveries:
        events.append({"at": delivery["sent_at"], "event": f"RCA sent to {delivery['route']} ({delivery['status']})",
                       "source": "delivery"})
    dated = [e for e in events if e["at"]]
    return sorted(dated, key=lambda e: _sortable(e["at"]))[:MAX_ITEMS * 2]


def _sortable(value: str) -> tuple[int, str]:
    """ISO times sort as text once they share a shape; the RCA's may lack seconds or the Z, and a time it wrote
    without a date ("08:35") cannot be placed, so it goes last."""
    try:
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            moment = moment.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return 1, value
    return 0, moment.isoformat()


def build_facts(tenant_id: str, incident_id: UUID | str, now: datetime.datetime | None = None,
                session=None) -> dict:
    """The facts of one incident, masked. Raises LookupError for an unknown incident."""
    m = _Masked()
    with existed_or_new_session(session) as session:
        incident = get_incident_by_id(tenant_id, incident_id, session=session)
        if incident is None:
            raise LookupError("incident not found")
        status = (incident.enrichments or {}).get("status") or incident.status
        activity = _activity(session, tenant_id, incident.id)
        acknowledged, resolved_row = _first(activity, _ACKNOWLEDGED), _first(activity, _RESOLVED)
        resolved = status == IncidentStatus.RESOLVED.value
        # CAIVA r10: a Cancelled / Rejected ticket ended without a resolution: no resolved time, no time to resolve
        cancelled = resolved and (getattr(incident, "status_label", None) or "").strip().lower() in UNRESOLVED_ENDS
        resolved = resolved and not cancelled
        # an incident resolved without an end time ended when it was last seen, as in the overview
        ended = (incident.end_time or incident.last_seen_time) if resolved else None
        analysis = latest_rca(session, tenant_id, incident.id)
        if analysis is None:  # CAIVA rd-rca-kb: a linked incident's RCA is its problem's (root_cause.py)
            from grc.modules.helpdesk_native.root_cause import linked_problems
            analysis = next(filter(None, (latest_rca(session, tenant_id, p.id)
                                          for p in linked_problems(session, tenant_id, incident.id))), None)
        rca = _rca(analysis, m)
        fix = _fix(tenant_id, incident.id, session, m)
        deliveries = _deliveries(session, tenant_id, incident.id, m)
        hosts = (((analysis.evidence or {}).get("entities") or {}).get("hosts") if analysis else None) or []
        facts_incident = {
            "id": str(incident.id),
            "number": incident.running_number,
            "name": m.text(incident.user_generated_name or incident.ai_generated_name or "Incident", 300),
            "summary": m.text(incident.user_summary or incident.generated_summary or ""),
            "severity": _severity(incident.severity),
            "status": getattr(incident, "status_label", None) or status,  # r9: "Cancelled", not "resolved"
            "assignee": incident.assignee,
            "services": m.texts(s for s in incident.affected_services or []
                                if isinstance(s, str) and s.strip().lower() not in ("null", "none")),
            "sources": m.texts(incident.sources),
            "hosts": m.texts(hosts),
            "alerts_count": incident.alerts_count,
            "started_at": iso(incident.start_time),
            "opened_at": iso(incident.creation_time),
            "acknowledged_at": iso(acknowledged.timestamp) if acknowledged else None,
            "acknowledged_by": acknowledged.user_id if acknowledged else None,
            "resolved_at": iso(ended),
            "resolved_by": resolved_row.user_id if resolved and resolved_row else None,
            "cancelled_at": iso(getattr(incident, "cancelled_on", None) or incident.last_seen_time) if cancelled else None,
            "last_seen_at": iso(incident.last_seen_time),
        }
        return {
            "version": FACTS_VERSION,
            "read_at": iso(now or datetime.datetime.utcnow()),
            "incident": facts_incident,
            "durations": {
                "to_acknowledge_s": _seconds(incident.creation_time, acknowledged.timestamp if acknowledged else None),
                "to_resolve_s": _seconds(incident.creation_time, ended),
                "outage_s": _seconds(incident.start_time or incident.creation_time, ended),
            },
            "rca": rca,
            "fix": fix,
            "deliveries": deliveries,
            # CAIVA: the timeline also holds the actions taken on the ticket and its incidents (status changes,
            # assignments, replies, notes, work logs), masked
            "timeline": sorted(_timeline(facts_incident, rca, fix, deliveries) + [
                {**a, "at": iso(a["at"]), "event": m.text(a["event"], 400)}
                for a in ticket_actions(session, tenant_id, incident.id)],
                key=lambda e: _sortable(e["at"]))[:MAX_ITEMS * 4],
            "masked": m.redact.summary(),
        }
