from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — pulls Base, Column types, datetime via the section chain
from sqlalchemy import UniqueConstraint

# =============================================================================
# AVA-native Help Desk — agent workspace additions (wave C)
#   * watchers  — who follows a ticket (agents, or a requester's colleague by email)
#   * worklogs  — time an agent logged against a ticket
# Both are tenant-scoped and cascade with their ticket. New tables only, so
# create_all builds them at boot; no ALTER needed.
# =============================================================================


class HDTicketWatcher(Base):
    __tablename__ = "grc_hd_ticket_watcher"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    email = Column(String(255), nullable=False)          # lower-cased; need not be a user
    added_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("ticket_id", "email", name="uq_hd_ticket_watcher"),)


class HDTicketWorklog(Base):
    __tablename__ = "grc_hd_ticket_worklog"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    agent = Column(String(255), nullable=False)          # the logging user's email
    minutes = Column(Integer, nullable=False)
    note = Column(Text, nullable=True)
    work_date = Column(Date, nullable=False)
    billable = Column(Boolean, default=False, nullable=False)
    # night-f: the contract whose hours bank this billable entry draws from, fixed when logged
    # (grc_contracts.id; no ORM FK: that model lives in grc.modules.contracts). itsm_seed ALTERs it in.
    contract_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
