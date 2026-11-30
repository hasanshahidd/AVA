"""Avacom's database models, as the ported code names them, over CAIVA's tables.

The RCA's own tables (analyses, episodes, playbooks, fixes, reports, hints, deliveries, its audit trail)
are ``grc.models._71_helpdesk_rca_models``. What Avacom reads from its platform is mapped onto the Help
Desk instead, read-only, under Avacom's attribute names:

- ``Incident``: a Help Desk ticket (``grc_hd_ticket``): a Problem or a major incident is the incident
  analysed; the incidents linked to it are its "alerts" (``compat.alerts``).
- ``TopologyService`` / ``TopologyServiceDependency``: CMDB CIs and their relationships (a CI depends on
  the CI its relationships point to); ``TopologyApplication``: business services; a CI belongs to its
  business service (``TopologyServiceApplication``).
"""
import enum

from sqlalchemy import String, and_, case, cast, null, select
from sqlalchemy.orm import column_property, object_session, synonym

from grc.models import (
    Base,
    HDBusinessService,
    HDCIRelationship,
    HDConfigurationItem,
    HDRcaAnalysis,
    HDRcaAudit,
    HDRcaDelivery,
    HDRcaEpisode,
    HDRcaFix,
    HDRcaHint,
    HDRcaIncidentReport,
    HDRcaPendingReanalysis,
    HDRcaPlaybook,
    HDRcaRoute,
    HDTicket,
    HDTicketPriority,
    HDTicketStatus,
)

# --- the RCA's own tables, under Avacom's names --------------------------------------------------------
IncidentAnalysis = HDRcaAnalysis
IncidentEpisode = HDRcaEpisode
MemoryPlaybook = HDRcaPlaybook
IncidentFix = HDRcaFix
IncidentReport = HDRcaIncidentReport
IncidentHint = HDRcaHint
PendingReanalysis = HDRcaPendingReanalysis
RcaRoute = HDRcaRoute
RcaDelivery = HDRcaDelivery
AlertAudit = HDRcaAudit


class IncidentAnalysisStatus(str, enum.Enum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class IncidentAnalysisTrigger(str, enum.Enum):
    INCIDENT_CREATED = "incident_created"
    INCIDENT_CHANGED = "incident_changed"
    MANUAL = "manual"


AUTOMATIC_TRIGGERS = (IncidentAnalysisTrigger.INCIDENT_CREATED.value, IncidentAnalysisTrigger.INCIDENT_CHANGED.value)


def with_report():
    """The runs that wrote their RCA (JSON null is not SQL NULL)."""
    return and_(IncidentAnalysis.report.is_not(None), cast(IncidentAnalysis.report, String) != "null")


class IncidentFixStatus(str, enum.Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    RUNNING = "running"
    WAITING = "waiting"
    DONE = "done"
    FAILED = "failed"
    REJECTED = "rejected"
    ABORTED = "aborted"


FIX_OPEN_STATUSES = (IncidentFixStatus.PROPOSED.value, IncidentFixStatus.APPROVED.value,
                     IncidentFixStatus.RUNNING.value, IncidentFixStatus.WAITING.value)


class IncidentReportStatus(str, enum.Enum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"


REPORT_OPEN_STATUSES = (IncidentReportStatus.DRAFT.value, IncidentReportStatus.IN_REVIEW.value)


class RcaDeliveryStatus(str, enum.Enum):
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class RcaDeliveryTrigger(str, enum.Enum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"


class ActionType(enum.Enum):
    """The audit actions the RCA writes (Avacom's ActionType values)."""
    INCIDENT_STATUS_CHANGE = "Incident status changed"
    INCIDENT_ASSIGN = "Incident assigned"
    INCIDENT_FIX = "Incident fix"
    INCIDENT_RESOLUTION = "Incident resolution recorded"
    RCA_SENT = "RCA sent"
    INCIDENT_REPORT = "Incident report"


class IncidentSeverity(enum.Enum):
    """Avacom's incident severity (SeverityBaseInterface): a name and an order."""

    def __new__(cls, severity_name, severity_order):
        obj = object.__new__(cls)
        obj._value_ = severity_name
        obj.severity_order = severity_order
        return obj

    CRITICAL = ("critical", 5)
    HIGH = ("high", 4)
    WARNING = ("warning", 3)
    INFO = ("info", 2)
    LOW = ("low", 1)

    @property
    def order(self):
        return self.severity_order

    def __str__(self):
        return self._value_

    @classmethod
    def from_number(cls, n):
        for severity in cls:
            if severity.order == n:
                return severity
        raise ValueError(f"No IncidentSeverity with order {n}")


class IncidentStatus(enum.Enum):
    FIRING = "firing"
    RESOLVED = "resolved"
    ACKNOWLEDGED = "acknowledged"
    MERGED = "merged"
    DELETED = "deleted"


RESOLVED_CATEGORIES = ("Resolved", "Closed")
_LEVEL_ORDER = {"urgent": 5, "critical": 5, "high": 4, "medium": 3, "low": 2}
_t = HDTicket.__table__


# --- a ticket, as Avacom reads an incident ------------------------------------------------------------
class RcaIncident(Base):
    """A Help Desk ticket under Avacom's incident attribute names. Read-only: the RCA never writes tickets."""
    __table__ = _t
    __mapper_args__ = {"include_properties": [
        "id", "tenant_id", "subject", "description", "summary", "created_at", "updated_at", "resolution_date",
        "first_responded_on", "status_category", "priority_id", "assigned_agent", "process", "is_major",
        "major_parent_id", "linked_incident_ids", "ci_id", "business_service_id", "incident_category_id",
        "problem_category_id", "root_cause", "workaround", "known_error", "resolution_details", "symptom",
        "cancelled_on"]}

    status = column_property(case((_t.c.status_category.in_(RESOLVED_CATEGORIES), IncidentStatus.RESOLVED.value),
                                  (_t.c.first_responded_on.is_not(None), IncidentStatus.ACKNOWLEDGED.value),
                                  else_=IncidentStatus.FIRING.value))
    # r9: the ticket's own status name (Cancelled, Closed...) for what the report SAYS; `status` drives the logic
    status_label = column_property(select(HDTicketStatus.label_agent)
                                   .where(HDTicketStatus.id == _t.c.status_id).scalar_subquery())
    creation_time = synonym("created_at")
    start_time = synonym("created_at")
    last_seen_time = synonym("updated_at")
    end_time = synonym("resolution_date")
    acknowledged_at = synonym("first_responded_on")
    user_generated_name = synonym("subject")
    generated_summary = synonym("summary")
    assignee = synonym("assigned_agent")

    ai_generated_name = None
    same_incident_in_the_past_id = None
    incident_type = "manual"   # put together by people: the evidence window follows the linked incidents
    enrichments: dict = {}
    is_visible = True
    is_candidate = False

    @property
    def running_number(self):
        return self.id

    @property
    def user_summary(self):
        from ...html_sanitize import html_to_text  # rte: rich fields reach the LLM as plain text
        return html_to_text(self.symptom or self.description)

    @property
    def sources(self):
        return ["helpdesk"]

    @property
    def rule_id(self):
        category = self.problem_category_id or self.incident_category_id
        return f"category:{category}" if category else None

    @property
    def severity(self) -> int:
        session = object_session(self)
        priority = session.get(HDTicketPriority, self.priority_id) if session and self.priority_id else None
        if priority is None:
            return IncidentSeverity.WARNING.order
        if priority.rank:
            return max(1, min(5, 6 - int(priority.rank)))
        return _LEVEL_ORDER.get((priority.level or "").lower(), IncidentSeverity.WARNING.order)

    @property
    def affected_services(self) -> list[str]:
        """The ticket's CI and business service, as the services it touches."""
        from grc.modules.helpdesk_native.rca.compat import alerts
        session = object_session(self)
        return alerts.services_of(session, self) if session else []

    @property
    def alerts_count(self) -> int:
        from grc.modules.helpdesk_native.rca.compat import alerts
        session = object_session(self)
        return len(alerts.member_ids(session, self)) if session else 0


Incident = RcaIncident


# --- the CMDB, as Avacom reads its service topology ---------------------------------------------------
class TopologyService(Base):
    __table__ = HDConfigurationItem.__table__
    __mapper_args__ = {"include_properties": ["id", "tenant_id", "name", "environment"]}
    service = synonym("name")
    display_name = synonym("name")
    ip_address = column_property(cast(null(), String))


class TopologyServiceDependency(Base):
    __table__ = HDCIRelationship.__table__
    __mapper_args__ = {"include_properties": ["id", "source_ci_id", "target_ci_id"]}
    service_id = synonym("source_ci_id")
    depends_on_service_id = synonym("target_ci_id")


class TopologyApplication(Base):
    __table__ = HDBusinessService.__table__
    __mapper_args__ = {"include_properties": ["id", "tenant_id", "name"]}


class TopologyServiceApplication(Base):
    __table__ = HDConfigurationItem.__table__
    __mapper_args__ = {"include_properties": ["id", "business_service_id"]}
    service_id = synonym("id")
    application_id = synonym("business_service_id")


__all__ = [name for name in dir() if not name.startswith("_")] + ["select"]
