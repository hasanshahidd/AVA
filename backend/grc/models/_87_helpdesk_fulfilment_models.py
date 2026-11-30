from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk service request fulfilment (round 14): the checklist of tasks a
# service request is fulfilled through. Generated from the catalogue item's
# task template (HDRequestItem.task_template) or a default 3-task list. New table only.
# =============================================================================


class HDTicketTask(Base):
    """One fulfilment task on a service request. A removed task stays as a row
    (removed=True) so the checklist is never regenerated once it was made."""
    __tablename__ = "grc_hd_ticket_task"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False)
    idx = Column(Integer, nullable=False)                  # display order within the ticket
    title = Column(String(120), nullable=False)
    owner = Column(String(255), nullable=True)             # agent email (an active HD agent)
    status = Column(String(20), nullable=False, default="todo")  # todo | in_progress | done
    done_at = Column(DateTime, nullable=True)
    done_by = Column(String(255), nullable=True)
    removed = Column(Boolean, nullable=False, default=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # unique order slot: two racing first reads can't both generate the checklist
    __table_args__ = (Index("uq_hd_ticket_task_idx", "tenant_id", "ticket_id", "idx", unique=True),)
