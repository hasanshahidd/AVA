from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — pulls Base, Column types, datetime, Index, ForeignKey, JSON via the section chain

# =============================================================================
# AVA-native Help Desk — SLA watch + configurable escalation rules (wave A)
# =============================================================================
# New tables only (create_all builds them at boot). The built-in L1->L2->L3 SLA
# escalation (helpdesk_native/escalation.py) stays the default; these rules add
# admin-defined conditions/actions evaluated by the same 5-minute beat sweep.


class HDEscalationRule(Base):
    """One admin-defined escalation rule: filters (process / priority) + ONE
    condition + any combination of actions. Evaluated in `sort_order`, at most
    once per (rule, ticket) — see HDEscalationFiring."""
    __tablename__ = "grc_hd_escalation_rule"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)

    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)

    # filters (null = any)
    process = Column(String(20), nullable=True)
    priority_id = Column(Integer, ForeignKey("grc_hd_ticket_priority.id"), nullable=True)

    # condition: sla_elapsed_pct | unassigned_for_minutes | no_update_for_hours | breached | similar_incidents
    condition_type = Column(String(30), nullable=False)
    condition_value = Column(Float, default=0, nullable=False)

    # actions
    notify_assignee = Column(Boolean, default=False, nullable=False)
    notify_team_lead = Column(Boolean, default=False, nullable=False)
    notify_emails = Column(JSON, nullable=True)            # list of user emails
    notify_role = Column(String(40), nullable=True)        # HDRoleMap.code (Governance -> Roles)
    reassign_team_id = Column(Integer, ForeignKey("grc_teams.id"), nullable=True)
    raise_priority = Column(Boolean, default=False, nullable=False)
    mark_escalated = Column(Boolean, default=False, nullable=False)
    escalation_reason = Column(String(500), nullable=True)
    open_major_incident = Column(Boolean, default=False, nullable=False)  # via helpdesk_native.major_incident
    # night-e cluster condition "similar_incidents": N (condition_value) within this window;
    # cluster_action suggest | declare (helpdesk_native.escalation_cluster). itsm_seed ALTERs them in.
    cluster_window_minutes = Column(Integer, nullable=True)
    cluster_action = Column(String(10), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDEscalationFiring(Base):
    """Idempotency ledger for the sweep: one row per (ticket, key) that fired.
    Keys: "breach" (SLA breach written + announced), "warn1:<clock>" / "warn2:<clock>"
    (pre-breach warnings, clock = response|resolution), "rule:<id>" (a rule fired).
    The unique index makes a double-fire impossible even with two sweeps racing."""
    __tablename__ = "grc_hd_escalation_firing"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=False, index=True)
    rule_id = Column(Integer, ForeignKey("grc_hd_escalation_rule.id", ondelete="CASCADE"), nullable=True)
    key = Column(String(40), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("uq_hd_escalation_firing", "tenant_id", "ticket_id", "key", unique=True),
    )
