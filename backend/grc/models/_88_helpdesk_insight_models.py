from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk insight (round 5): saved read-only SQL "script reports" over the
# rpt_hd_* views (RFP row 34), and the AI risk assessment of a change (RFP row 46).
# New tables only.
# =============================================================================


class HDScriptReport(Base):
    """A saved read-only SQL query over the rpt_hd_* reporting views. Admins with
    helpdesk:reports:script write it; report viewers can run it but not edit it."""
    __tablename__ = "grc_hd_script_report"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(String(500), nullable=True)
    sql = Column(Text, nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    last_run_at = Column(DateTime, nullable=True)
    last_run_by = Column(String(255), nullable=True)
    last_row_count = Column(Integer, nullable=True)
    # r18 no-code builder: the builder's choices (JSON, report_builder.BuilderSpec), compiled again on every
    # run; NULL = a SQL script report. visibility private | role (a builder report); NULL = every report viewer.
    # itsm_seed ALTERs these in on existing tenant DBs.
    spec = Column(Text, nullable=True)
    visibility = Column(String(10), nullable=True)
    shared_role_id = Column(Integer, nullable=True)

    __table_args__ = (Index("uq_hd_script_report_name", "tenant_id", "name", unique=True),)


class HDChangeRiskAssessment(Base):
    """One AI risk assessment of a change: the level (from the tenant's risk matrix),
    the factors with their evidence and the mitigations. A person applies the level;
    applied_at/by record that. The newest row per change is the one shown."""
    __tablename__ = "grc_hd_change_risk_assessment"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    level = Column(String(20), nullable=False)
    impact = Column(String(20), nullable=True)
    likelihood = Column(String(20), nullable=True)
    confidence = Column(Float, nullable=True)
    summary = Column(Text, nullable=True)
    factors = Column(JSON, nullable=True)        # [{title, weight, evidence: [{kind, text}]}]
    mitigations = Column(JSON, nullable=True)    # ["..."]
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    applied_at = Column(DateTime, nullable=True)
    applied_by = Column(String(255), nullable=True)
