from ._68_helpdesk_channels_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, UniqueConstraint
from sqlalchemy import JSON, Uuid
from sqlalchemy.orm import deferred
from uuid import uuid4

# =============================================================================
# Help Desk AI root cause analysis, ported from Avacom (avacom/api/models/db/*, e53a30d).
# Same columns as Avacom's SQLModel tables; "incident" is a Help Desk ticket (a Problem or a
# major incident), so incident_id is the grc_hd_ticket id. New tables only: create_all builds them.
# =============================================================================


class _RowJson:
    """SQLModel's ``model_dump_json``, which the ported memory code uses to show a row."""

    def model_dump_json(self, exclude=None) -> str:
        import json
        skip = set(exclude or ())
        return json.dumps({c.key: getattr(self, c.key) for c in self.__table__.columns if c.key not in skip},
                          default=lambda v: v.isoformat() if hasattr(v, "isoformat") else str(v))


def _ticket_fk():
    return Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)


class HDRcaAnalysis(Base):
    """One analysis run: the evidence collected and the RCA the AI wrote from it (IncidentAnalysis)."""
    __tablename__ = "grc_hd_rca_analysis"
    # one live run per ticket, across workers: live_for holds the ticket's id while the run goes
    __table_args__ = (Index("ix_hd_rca_analysis_live_for", "live_for", unique=True),)

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    finished_at = Column(DateTime, nullable=True)
    trigger = Column(String(40), default="manual")
    requested_by = Column(String(255), nullable=True)
    status = Column(String(20), default="running")
    alerts_count = Column(Integer, default=0)
    evidence = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    report = Column(JSON, nullable=True)
    report_meta = Column(JSON, nullable=True)
    report_error = Column(Text, nullable=True)
    reason = Column(JSON, nullable=True)
    same_as = Column(Uuid, nullable=True)
    live_for = Column(String(40), nullable=True)
    # CAIVA: an RCA is a draft until an agent approves it; approving a Problem's writes its root cause
    approved_by = Column(String(255), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approved_root_cause = Column(Text, nullable=True)


class HDRcaEpisode(_RowJson, Base):
    """What one resolved ticket taught (IncidentEpisode): the similar-incident memory."""
    __tablename__ = "grc_hd_rca_episode"
    __table_args__ = (UniqueConstraint("tenant_id", "incident_id", name="uq_hd_rca_episode_tenant_incident"),)

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, index=True)
    source = Column(String(20), default="resolve")
    resolved_at = Column(DateTime, nullable=True, index=True)
    name = Column(Text, nullable=True)
    problem_summary = Column(Text, default="")
    problem_shape = Column(String(80), default="unclassified")
    shape_set_by = Column(String(255), nullable=True)
    hosts = Column(JSON, default=list)
    services = Column(JSON, default=list)
    rule_id = Column(String(80), nullable=True)
    same_incident_id = Column(String(80), nullable=True)
    cause_category = Column(String(60), nullable=True, index=True)
    note = Column(Text, nullable=True)
    rca_verdict = Column(String(20), nullable=True)
    resolved_by = Column(String(20), nullable=True)
    resolved_by_fix_id = Column(String(80), nullable=True)
    recorded_by = Column(String(255), nullable=True)
    recorded_at = Column(DateTime, nullable=True)
    analysis_id = Column(String(80), nullable=True)
    rca_title = Column(Text, nullable=True)
    rca_cause = Column(Text, nullable=True)
    rca_category = Column(String(60), nullable=True)
    rca_confidence = Column(String(20), nullable=True)
    fixes = Column(JSON, default=list)
    fix_outcome = Column(String(20), default="none")
    mtta_s = Column(Integer, nullable=True)
    mttr_s = Column(Integer, nullable=True)
    terms = Column(JSON, default=dict)
    embedding = Column(JSON, nullable=True)
    embedding_model = Column(String(120), nullable=True)
    forgotten_at = Column(DateTime, nullable=True)
    forgotten_by = Column(String(255), nullable=True)


class HDRcaPlaybook(_RowJson, Base):
    """A playbook drawn from the episodes of one kind of problem or one cause (MemoryPlaybook)."""
    __tablename__ = "grc_hd_rca_playbook"
    __table_args__ = (UniqueConstraint("tenant_id", "kind", "key", name="uq_hd_rca_playbook_tenant_kind_key"),)

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    key = Column(String(120), nullable=False)
    title = Column(Text, default="")
    body = Column(JSON, default=dict)
    episode_ids = Column(JSON, default=list)
    digest = Column(String(80), default="")
    written_by = Column(String(20), default="code")
    model = Column(String(120), nullable=True)
    generated_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    edited_by = Column(String(255), nullable=True)
    edited_at = Column(DateTime, nullable=True)
    stale = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class HDRcaFix(Base):
    """A fix plan from an RCA's steps, approved by a person, run in order (IncidentFix)."""
    __tablename__ = "grc_hd_rca_fix"

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    analysis_id = Column(Uuid, ForeignKey("grc_hd_rca_analysis.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    requested_by = Column(String(255), nullable=False)
    status = Column(String(20), default="proposed")
    steps = Column(JSON, default=list)
    revision = Column(Integer, default=0)
    editors = Column(JSON, default=list)
    audit_sink = Column(String(20), default="activity")
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    decision_comment = Column(Text, nullable=True)
    change_ticket = Column(String(120), nullable=True)
    approved_digest = Column(String(80), nullable=True)
    finished_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)


class HDRcaIncidentReport(Base):
    """One version of a ticket's incident report (IncidentReport)."""
    __tablename__ = "grc_hd_rca_incident_report"
    __table_args__ = (UniqueConstraint("incident_id", "version", name="uq_hd_rca_report_incident_version"),)

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    version = Column(Integer, default=1)
    template = Column(String(40), nullable=False)
    stage = Column(String(20), nullable=False)
    status = Column(String(20), default="draft")
    facts = Column(JSON, default=dict)
    facts_at = Column(DateTime, default=datetime.utcnow)
    fields = Column(JSON, default=dict)
    revision = Column(Integer, default=0)
    created_by = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    editors = Column(JSON, default=list)
    submitted_by = Column(String(255), nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    approved_by = Column(String(255), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    review_comment = Column(Text, nullable=True)
    approved_digest = Column(String(80), nullable=True)
    ai_meta = Column(JSON, nullable=True)


class HDRcaHint(Base):
    """What people tell an analysis: a hint, or an answer to a question the RCA asked (IncidentHint)."""
    __tablename__ = "grc_hd_rca_hint"

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    text = Column(Text, nullable=False)
    question = Column(Text, nullable=True)
    question_id = Column(String(20), nullable=True)
    analysis_id = Column(String(80), nullable=True)
    created_by = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class HDRcaPendingReanalysis(Base):
    """A re-analysis a ticket is due (PendingReanalysis)."""
    __tablename__ = "grc_hd_rca_pending_reanalysis"

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, unique=True)
    changes = Column(JSON, nullable=False, default=list)
    first_at = Column(DateTime, default=datetime.utcnow)
    last_at = Column(DateTime, default=datetime.utcnow)
    due_at = Column(DateTime, nullable=False, index=True)


class HDRcaRoute(Base):
    """Where an RCA is sent (RcaRoute)."""
    __tablename__ = "grc_hd_rca_route"

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    provider_id = Column(String(80), nullable=False)
    provider_type = Column(String(60), nullable=False)
    options = Column(JSON, default=dict)
    automatic = Column(Boolean, default=False)
    min_severity = Column(String(20), nullable=True)
    created_by = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    sending_until = Column(DateTime, nullable=True)


class HDRcaDelivery(Base):
    """One RCA delivery, sent or not (RcaDelivery)."""
    __tablename__ = "grc_hd_rca_delivery"

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    incident_id = _ticket_fk()
    analysis_id = Column(Uuid, ForeignKey("grc_hd_rca_analysis.id", ondelete="SET NULL"), nullable=True)
    route_id = Column(Uuid, ForeignKey("grc_hd_rca_route.id", ondelete="SET NULL"), nullable=True)
    route_name = Column(String(200), nullable=False)
    provider_type = Column(String(60), nullable=False)
    trigger = Column(String(20), default="manual")
    status = Column(String(20), nullable=False)
    sent_by = Column(String(255), nullable=False)
    sent_at = Column(DateTime, default=datetime.utcnow, index=True)
    reference = Column(String(255), nullable=True)
    link = Column(String(1000), nullable=True)
    error = Column(Text, nullable=True)


class HDRcaAudit(Base):
    """The RCA trail on a ticket (Avacom's AlertAudit rows): fixes, reports, resolutions, deliveries."""
    __tablename__ = "grc_hd_rca_audit"
    __table_args__ = (Index("ix_hd_rca_audit_tenant_fingerprint", "tenant_id", "fingerprint"),)

    id = Column(Uuid, primary_key=True, default=uuid4)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    fingerprint = Column(String(80), nullable=False)  # the ticket id, as text
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False)
    user_id = Column(String(255), nullable=False)
    action = Column(String(80), nullable=False)
    description = Column(Text, nullable=True)


class HDRcaSettings(Base):
    """The tenant's RCA configuration (Avacom's tenant configuration dict): auto-RCA, auto-fix,
    drill-down, AI cause chains, memory and re-analysis settings, as one JSON object."""
    __tablename__ = "grc_hd_rca_settings"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, unique=True)
    configuration = Column(JSON, nullable=False, default=dict)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # r16: the tenant's own AI service key (Administration → AI provider), grc.crypto-encrypted; deferred so the
    # configuration reads never load it (and still work on a tenant DB not yet healed)
    ai_key = deferred(Column(Text, nullable=True))
