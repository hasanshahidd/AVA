from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk virtual agent (r18): the "Get help" chat on the requester portal, the website widget and the
# Teams bot. One row per conversation; kept for Settings → Portal → Virtual agent → retention days.
# New table only; itsm_seed.ensure_itsm_tables creates it on existing tenants.
# =============================================================================


class HDVAConversation(Base):
    """A requester's chat with the virtual agent. ``messages`` is a JSON list of
    {role: user|agent, text, citations?, at}; requester text is stored masked (kb_ai.Masker).
    ``user_email`` is the signed-in requester (portal / widget); a Teams chat has ``teams_user`` instead.
    ``helpful`` True = the requester said the answer helped (a deflection)."""
    __tablename__ = "grc_hd_va_conversation"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    channel = Column(String(20), nullable=False, default="portal")   # portal | widget | teams
    user_email = Column(String(255), nullable=True, index=True)
    teams_user = Column(String(120), nullable=True)                  # Teams aadObjectId / from.id
    messages = Column(JSON, nullable=True)
    helpful = Column(Boolean, nullable=True)
    ticket_name = Column(String(40), nullable=True)                  # the request raised from this chat
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_hd_va_conversation_tenant_updated", "tenant_id", "updated_at"),)
