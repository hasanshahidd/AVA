from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk link stamps (round 14, G2): who linked two tickets and when, for the
# relations stored as ticket columns (a problem's linked_incident_ids, a raised
# record's origin_ticket_id). Parent/child links stamp their own row
# (HDTicketParentLink.created_by/created_at). New table only.
# =============================================================================


class HDTicketLinkStamp(Base):
    """One row per stored relation: `ticket_id` holds the link (the problem, or the record raised from
    another), `related_id` is the other ticket. A re-link restamps the row."""
    __tablename__ = "grc_hd_ticket_link_stamp"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False)
    related_id = Column(Integer, nullable=False)  # no FK: a linked id is a soft reference, as the columns are
    linked_by = Column(String(255), nullable=True)  # user email
    linked_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_ticket_link_stamp", "tenant_id", "ticket_id", "related_id", unique=True),)
