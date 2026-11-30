from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk ai-fill: AI field suggestions waiting on a ticket (an email-created
# ticket with no category gets its AI-suggested category / type / priority here,
# and an agent applies or dismisses each one). create_all builds it at boot.
# =============================================================================


class HDAiSuggestion(Base):
    """One AI-suggested value for one ticket field. field is a key of
    ai_assist.TICKET_FIELDS (incident_category_id | request_category | ticket_type |
    priority); value is what applying it sets (an id or a name), label what an agent reads."""
    __tablename__ = "grc_hd_ai_suggestion"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    field = Column(String(40), nullable=False)
    value = Column(String(255), nullable=False)
    label = Column(String(255), nullable=True)
    confidence = Column(Float, nullable=True)            # 0..1, as the AI rated it
    reason = Column(String(300), nullable=True)
    status = Column(String(12), default="pending", nullable=False)  # pending | applied | dismissed
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
