from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey
from sqlalchemy.orm import relationship

# =============================================================================
# Help Desk OLA / underpinning-contract clocks (r18, Halo row 42). New tables only;
# itsm_seed.ensure_itsm_tables creates them on existing tenants.
#   grc_hd_ola_target  a support team's internal target per priority (respond / finish its part)
#   grc_hd_ola_leg     one timed stretch of a ticket with one team (OLA) or one supplier contract (UC)
# =============================================================================


class HDOLATarget(Base):
    """An operational level agreement: team X responds within / finishes its part within N minutes for
    tickets of priority P. priority_id NULL = any priority without its own row. The business calendar is an
    SLA policy's working hours + holiday list (calendar_sla_id); NULL = round the clock."""
    __tablename__ = "grc_hd_ola_target"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("grc_teams.id", ondelete="CASCADE"), nullable=False)
    priority_id = Column(Integer, ForeignKey("grc_hd_ticket_priority.id", ondelete="CASCADE"), nullable=True)
    response_minutes = Column(Integer, nullable=True)
    resolve_minutes = Column(Integer, nullable=True)
    calendar_sla_id = Column(Integer, ForeignKey("grc_hd_service_level_agreement.id", ondelete="SET NULL"),
                             nullable=True)
    updated_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_hd_ola_target_team", "tenant_id", "team_id"),)


class HDOLALeg(Base):
    """kind 'ola' (team_id set) or 'uc' (contract_id set). Targets and calendar are copied from the
    definition when the leg starts, so editing a target never re-judges history. paused_secs are business
    seconds on hold (the SLA's total_hold_time rule); the dues already include them."""
    __tablename__ = "grc_hd_ola_leg"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(3), nullable=False)            # ola | uc
    team_id = Column(Integer, nullable=True)            # soft refs: a deleted team/contract keeps its history
    contract_id = Column(Integer, nullable=True)
    response_minutes = Column(Integer, nullable=True)
    resolve_minutes = Column(Integer, nullable=True)
    calendar_sla_id = Column(Integer, nullable=True)
    started_at = Column(DateTime, nullable=False)
    responded_at = Column(DateTime, nullable=True)
    response_due = Column(DateTime, nullable=True)
    resolve_due = Column(DateTime, nullable=True)
    paused_since = Column(DateTime, nullable=True)
    paused_secs = Column(Float, nullable=False, default=0.0)
    stopped_at = Column(DateTime, nullable=True)
    stop_reason = Column(String(20), nullable=True)     # reassigned | escalated | resolved | merged | coverage_ended | target_changed
    result = Column(String(10), nullable=True)          # met | breached (set when the leg stops)

    ticket = relationship("HDTicket")

    __table_args__ = (Index("ix_hd_ola_leg_open", "tenant_id", "stopped_at"),)
