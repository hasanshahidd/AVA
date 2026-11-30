from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk portal announcements (r15): a banner on the requester portal home
# ("Email is down in Tower B until 14:00"). Admins write them in Settings → Portal;
# requesters see the active ones for their audience and can dismiss each one.
# New tables only; itsm_seed.ensure_itsm_tables creates them on existing tenants.
# =============================================================================


class HDAnnouncement(Base):
    """One portal announcement. Active while starts_at <= now < ends_at (naive UTC).
    department_id NULL = everyone; set = only requesters of that department."""
    __tablename__ = "grc_hd_announcement"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    title = Column(String(160), nullable=False)
    body = Column(Text, nullable=True)                 # short rich text (sanitized HTML)
    severity = Column(String(20), nullable=False, default="info")  # info | warning | outage
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    department_id = Column(Integer, ForeignKey("grc_hd_department.id", ondelete="SET NULL"), nullable=True)
    created_by = Column(String(255), nullable=True)
    updated_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_hd_announcement_window", "tenant_id", "starts_at", "ends_at"),)


class HDAnnouncementDismissal(Base):
    """A requester closed this announcement's banner: it stays closed for them on every device."""
    __tablename__ = "grc_hd_announcement_dismissal"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    announcement_id = Column(Integer, ForeignKey("grc_hd_announcement.id", ondelete="CASCADE"), nullable=False)
    user_email = Column(String(255), nullable=False)
    dismissed_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_announcement_dismissal", "announcement_id", "user_email", unique=True),)
