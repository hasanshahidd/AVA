from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk ai-kb: knowledge captured from resolved tickets by the AI.
# New tables only; create_all builds them at boot.
# =============================================================================


class HDKBCaptureSettings(Base):
    """Per-tenant switch for "Capture resolved tickets as knowledge".
    mode: off | draft (AI draft waits for review) | auto_publish (published when the
    resolving agent ticks "publish") | publish_internal (the default, rd-rca-kb: published for
    agents at once, one approval puts it on the portal). skip_codes: resolution codes never captured."""
    __tablename__ = "grc_hd_kb_capture_settings"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, unique=True, index=True)
    mode = Column(String(20), nullable=False, default="publish_internal")
    min_agent_replies = Column(Integer, nullable=False, default=1)
    skip_codes = Column(JSON, nullable=True)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDKBCapture(Base):
    """One capture attempt per ticket (the unique pair stops a second draft).
    state: queued | drafted | published | discarded | skipped | failed."""
    __tablename__ = "grc_hd_kb_capture"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    article_id = Column(Integer, ForeignKey("grc_hd_article.id", ondelete="SET NULL"), nullable=True)
    state = Column(String(20), nullable=False, default="queued")
    reason = Column(String(255), nullable=True)            # why it was skipped / failed
    tags = Column(JSON, nullable=True)
    publish_requested = Column(Boolean, nullable=False, default=False)
    reviewed_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("uq_hd_kb_capture_ticket", "tenant_id", "ticket_id", unique=True),)
