"""An analysed ticket's "alerts", in the shape Avacom's RCA reads (its AlertDto).

Avacom analyses an incident made of monitoring alerts. In the Help Desk the analysed ticket is a Problem
or a major incident, and what it is made of is its incidents: a Problem's linked incidents, a major
incident's child incidents, and the ticket itself. Each becomes one alert: its subject, its priority as
the severity, its CI as the host, its CI and business service as the services, and, for a ticket opened
by an alert (itsm_integrations), that alert's source, fingerprint and count.
"""
import contextvars
import hashlib
import json
from datetime import timezone

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from grc.models import HDBusinessService, HDConfigurationItem, HDTicket, HDTicketCI, ITAsset

from ...html_sanitize import html_to_text  # rte: rich fields reach the LLM as plain text

MAX_MEMBERS = 1000
# the tickets of the analysis running in this context: the Help Desk source always reads their own timeline
ANALYSED: contextvars.ContextVar[tuple] = contextvars.ContextVar("hd_rca_analysed_tickets", default=())
_NOTES = (("symptom", "Symptom"), ("workaround", "Workaround"), ("root_cause", "Root cause noted"),
          ("problem_resolution", "Problem resolution"), ("resolution_details", "Resolution notes"))
_SEVERITY = {5: "critical", 4: "high", 3: "warning", 2: "info", 1: "low"}


class AlertDto(BaseModel):
    """The fields of Avacom's AlertDto the RCA reads; any other is kept as an extra."""
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    name: str = ""
    status: str = "firing"
    severity: str = "warning"
    lastReceived: str | None = None
    firingStartTime: str | None = None
    startedAt: str | None = None
    firingCounter: int = 1
    source: list[str] = []
    fingerprint: str | None = Field(default=None, validate_default=True)
    description: str | None = None
    message: str | None = None
    service: str | None = None
    host: str | None = None
    labels: dict = {}

    @field_validator("fingerprint", mode="before")
    @classmethod
    def _fingerprint(cls, value, info: ValidationInfo):
        """Avacom's default: the alert's name, hashed."""
        if value is None:
            value = hashlib.sha256(str(info.data.get("name") or "").encode()).hexdigest()
        return str(value)[:255]


def _linked(ticket) -> list[int]:
    try:
        ids = json.loads(ticket.linked_incident_ids or "[]")
    except (TypeError, ValueError):
        return []
    return [int(i) for i in ids if str(i).isdigit()] if isinstance(ids, list) else []


def member_ids(session, ticket) -> list[int]:
    """The ticket's own id first, then its linked incidents (a Problem) or child incidents (a major)."""
    ids = [ticket.id, *_linked(ticket)]
    if getattr(ticket, "is_major", False):
        ids += [row[0] for row in session.query(HDTicket.id).filter(
            HDTicket.tenant_id == ticket.tenant_id, HDTicket.major_parent_id == ticket.id).limit(MAX_MEMBERS)]
    return list(dict.fromkeys(ids))[:MAX_MEMBERS]


def _cis(session, ticket) -> list:
    ids = [ticket.ci_id] if ticket.ci_id else []
    ids += [row[0] for row in session.query(HDTicketCI.ci_id).filter(
        HDTicketCI.tenant_id == ticket.tenant_id, HDTicketCI.ticket_id == ticket.id)]
    if not ids:
        return []
    rows = session.query(HDConfigurationItem).filter(
        HDConfigurationItem.tenant_id == ticket.tenant_id, HDConfigurationItem.id.in_(ids)).all()
    order = {ci_id: n for n, ci_id in enumerate(dict.fromkeys(ids))}
    return sorted(rows, key=lambda ci: order[ci.id])


def host_names(session, ci) -> list[str]:
    """A CI as sources may name it: its name, and the host name, FQDN and address of its discovered asset."""
    names = [ci.name]
    if ci.ava_asset_id:
        asset = session.query(ITAsset).filter(ITAsset.tenant_id == ci.tenant_id,
                                              ITAsset.id == ci.ava_asset_id).first()
        if asset is not None:
            names += [asset.host_name, asset.fqdn, asset.ip_address]
    return list(dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()))


def services_of(session, ticket) -> list[str]:
    names = [ci.name for ci in _cis(session, ticket)]
    service_ids = [ticket.business_service_id] if ticket.business_service_id else []
    service_ids += [ci.business_service_id for ci in _cis(session, ticket) if ci.business_service_id]
    if service_ids:
        names += [row[0] for row in session.query(HDBusinessService.name).filter(
            HDBusinessService.tenant_id == ticket.tenant_id, HDBusinessService.id.in_(service_ids))]
    return list(dict.fromkeys(n for n in names if n))


def ticket_notes(ticket) -> str:
    """The ticket's own record of the problem: its symptom, workaround, resolution notes and description."""
    parts = [f"{label}: {html_to_text(getattr(ticket, field))}" for field, label in _NOTES if getattr(ticket, field, None)]
    return " | ".join(parts + ([html_to_text(ticket.description)] if ticket.description else []))


def _iso(moment):
    return moment.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if moment else None


def ticket_alert(session, ticket) -> AlertDto:
    from grc.modules.helpdesk_native.rca.compat.models import RcaIncident
    from grc.modules.itsm_integrations.models import ItsmAlertLink

    incident = session.get(RcaIncident, ticket.id)
    link = session.query(ItsmAlertLink).filter(ItsmAlertLink.tenant_id == ticket.tenant_id,
                                               ItsmAlertLink.ticket_id == ticket.id).first()
    cis = _cis(session, ticket)
    services = services_of(session, ticket)
    host = host_names(session, cis[0])[-1] if cis else None  # the discovered host name when there is one
    resolved = ticket.status_category in ("Resolved", "Closed")
    return AlertDto(
        id=str(ticket.id), name=ticket.subject or f"Ticket {ticket.id}",
        status="resolved" if resolved else "firing",
        severity=_SEVERITY.get(incident.severity if incident else 3, "warning"),
        firingStartTime=_iso(link.first_seen if link else ticket.created_at),
        lastReceived=_iso(link.last_seen if link else (ticket.updated_at or ticket.created_at)),
        firingCounter=(link.occurrences or 1) if link else 1,
        source=[link.source] if link else ["helpdesk"],
        fingerprint=f"{link.source}:{link.fingerprint}" if link else f"ticket:{ticket.id}",
        description=ticket_notes(ticket)[:4000], service=services[0] if services else None, host=host,
        labels={"ticket": str(ticket.id), "process": ticket.process or "incident",
                **({"ci": cis[0].name} if cis else {}),
                **({"user": ticket.raised_by} if ticket.raised_by and "@" in ticket.raised_by else {})},
    )


def incident_alerts(session, tenant_id, incident_id, limit: int = MAX_MEMBERS) -> list[AlertDto]:
    ticket = session.query(HDTicket).filter(HDTicket.tenant_id == tenant_id, HDTicket.id == int(incident_id)).first()
    if ticket is None:
        return []
    ids = member_ids(session, ticket)[:limit]
    ANALYSED.set(tuple(ids))
    rows = {t.id: t for t in session.query(HDTicket).filter(HDTicket.tenant_id == tenant_id, HDTicket.id.in_(ids))}
    return [ticket_alert(session, rows[i]) for i in ids if i in rows]


def convert_db_alerts_to_dto_alerts(alerts, session=None) -> list[AlertDto]:
    return list(alerts)  # compat.db already builds them as AlertDto
