from ._64_helpdesk_major_approval_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk rfp-b — preventive maintenance: admin-defined recurring tickets.
# New tables only (create_all builds them at boot). Contract tables (incl. the
# rfp-b document repository) live in grc/modules/contracts/models.py.
# =============================================================================


class HDMaintenanceSchedule(Base):
    """A ticket template plus a recurrence. The beat task creates the ticket when
    next_run_at is due (helpdesk_native/maintenance.py)."""
    __tablename__ = "grc_hd_maintenance_schedule"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(140), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)

    # ticket template
    process = Column(String(20), nullable=False, default="service_request")
    subject = Column(String(300), nullable=False)
    description = Column(Text, nullable=True)
    checklist = Column(Text, nullable=True)                 # one item per line
    team_id = Column(Integer, ForeignKey("grc_teams.id"), nullable=True)
    ci_id = Column(Integer, ForeignKey("grc_hd_ci.id"), nullable=True)
    priority_id = Column(Integer, ForeignKey("grc_hd_ticket_priority.id"), nullable=True)
    category_id = Column(Integer, nullable=True)            # the process's category table (incident/problem/change)

    # recurrence (UTC)
    recurrence = Column(String(20), nullable=False)         # daily | weekly | monthly | interval | cron
    weekdays = Column(String(20), nullable=True)            # weekly: "0,2,4" (Mon=0)
    day_of_month = Column(Integer, nullable=True)           # monthly: 1-31 (short months use their last day)
    interval_days = Column(Integer, nullable=True)          # interval: every N days from start
    cron = Column(String(120), nullable=True)               # cron: "m h dom mon dow"
    time_of_day = Column(String(5), nullable=False, default="09:00")  # HH:MM, not used by cron
    start_date = Column(DateTime, nullable=False)
    end_date = Column(DateTime, nullable=True)
    next_run_at = Column(DateTime, nullable=True, index=True)  # NULL = finished
    last_run_at = Column(DateTime, nullable=True)

    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDMaintenanceRun(Base):
    """Idempotency ledger: one row per (schedule, occurrence). The unique key is what
    makes a second worker / a re-run unable to create the same ticket twice."""
    __tablename__ = "grc_hd_maintenance_run"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    schedule_id = Column(Integer, ForeignKey("grc_hd_maintenance_schedule.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    occurrence_at = Column(DateTime, nullable=False)
    ticket_id = Column(Integer, nullable=True)
    manual = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("schedule_id", "occurrence_at", name="uq_hd_maintenance_run_occurrence"),
    )
