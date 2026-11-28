from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk night-e: skills-based routing, cluster escalation suggestions and
# release management (lite). New tables only; create_all builds them at boot.
# =============================================================================


class HDAgentSkill(Base):
    """A skill tag an agent holds, with a proficiency 1 (basic) .. 3 (expert).
    agent_user is the HD agent's login email (HDAgent.user / HDTicket.assigned_agent)."""
    __tablename__ = "grc_hd_agent_skill"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    agent_user = Column(String(255), nullable=False)
    skill = Column(String(40), nullable=False)           # normalised lower-case tag
    proficiency = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_agent_skill", "tenant_id", "agent_user", "skill", unique=True),)


class HDSkillRequirement(Base):
    """A skill a ticket needs when it carries this target. target_kind is one of
    incident_category | ticket_type | business_service | request_item (soft link
    to that table's id); an incident category's requirement also covers its children."""
    __tablename__ = "grc_hd_skill_requirement"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    target_kind = Column(String(30), nullable=False)
    target_id = Column(Integer, nullable=False)
    skill = Column(String(40), nullable=False)
    min_proficiency = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("uq_hd_skill_requirement", "tenant_id", "target_kind", "target_id", "skill", unique=True),
    )


class HDClusterSuggestion(Base):
    """A cluster escalation rule found N similar incidents and suggests a major
    incident. Shown as a banner on the newest incident (ticket_id) until an agent
    declares it (accepted) or dismisses it."""
    __tablename__ = "grc_hd_cluster_suggestion"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    rule_id = Column(Integer, ForeignKey("grc_hd_escalation_rule.id", ondelete="SET NULL"), nullable=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    member_ids = Column(JSON, nullable=False)            # every incident in the cluster, oldest first
    status = Column(String(12), default="open", nullable=False)  # open | accepted | dismissed
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class HDRelease(Base):
    """ITIL release (lite): a named, versioned bundle of changes deployed together."""
    __tablename__ = "grc_hd_release"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    version = Column(String(40), nullable=True)
    planned_start = Column(DateTime, nullable=True)
    planned_end = Column(DateTime, nullable=True)
    status = Column(String(20), default="planned", nullable=False)  # planned|in_progress|deployed|rolled_back|cancelled
    release_manager = Column(String(255), nullable=True)            # user email
    notes = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDReleaseChange(Base):
    """A change (grc_hd_ticket, process=change) in a release; a change is in at most one."""
    __tablename__ = "grc_hd_release_change"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    release_id = Column(Integer, ForeignKey("grc_hd_release.id", ondelete="CASCADE"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False)
    added_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_release_change", "tenant_id", "ticket_id", unique=True),)
