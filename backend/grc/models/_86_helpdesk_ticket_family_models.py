from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk parent / child tickets (round 3, ui-polish): any ticket can be the
# child of one other ticket. Separate from the major-incident link
# (HDTicket.major_parent_id), which stays as it is. New tables only.
# =============================================================================


class HDTicketParentLink(Base):
    """One row per child ticket: its parent. A ticket has at most one parent."""
    __tablename__ = "grc_hd_ticket_parent"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    child_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False)
    parent_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_ticket_parent_child", "tenant_id", "child_id", unique=True),)


class HDTicketFamilyOption(Base):
    """A parent ticket's own choice: resolve its open children when it is resolved."""
    __tablename__ = "grc_hd_ticket_family_option"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False)
    resolve_children = Column(Boolean, nullable=False, default=False)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("uq_hd_ticket_family_option", "tenant_id", "ticket_id", unique=True),)
