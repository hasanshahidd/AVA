"""Software enforcement tables: an admin's decision on a software item, one-time actions on PCs, and the standing
"keep stopped" state each PC reports. A target is one software item ("software": name|publisher from the PCs' own
software lists) or one AI catalogue tool ("ai"; its decision stays in grc_ai_approvals)."""
from ...models._00_base import JSON, Base, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, datetime

__all__ = ["SoftwareAction", "SoftwareBlock", "SoftwareDecision"]


class SoftwareDecision(Base):
    """Rejected / allowed for a non-AI software item, for the whole organization (asset_id NULL) or one PC (an
    exception). keep_stopped: the PCs keep it from running (standing, re-applied by the agent every 5 minutes)."""

    __tablename__ = "grc_software_decisions"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=True)
    target_key = Column(String(300), nullable=False)    # "name|publisher", lower case
    name = Column(String(255), nullable=False)
    publisher = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False)         # rejected | allowed
    keep_stopped = Column(Boolean, nullable=False, default=False)
    reason = Column(Text, nullable=True)
    decided_by = Column(Integer, nullable=True)
    decided_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("ix_sw_decision_tenant_key", "tenant_id", "target_key"),)


class SoftwareAction(Base):
    """One one-time action on one target on one PC: "stop" now, or a check-only "preview". `target` is the PC's own
    recorded entry when it was asked (exact install folders / packages), signed to the agent. Paths in `result` are
    only the preview's list of what would be touched."""

    __tablename__ = "grc_software_actions"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False, index=True)
    target_type = Column(String(16), nullable=False)    # software | ai
    target_key = Column(String(300), nullable=False)
    target_name = Column(String(255), nullable=True)
    target = Column(Text, nullable=True)                # canonical JSON snapshot (signed as is)
    kind = Column(String(16), nullable=False)           # stop | preview | keep | unkeep (the last two: agentless only)
    via = Column(String(16), nullable=True)             # agent | agentless | None (nothing can act)
    state = Column(String(24), nullable=False)          # actions.STATES
    detail = Column(String(500), nullable=True)
    programs = Column(JSON, nullable=True)              # file names
    result = Column(JSON, nullable=True)                # stopped, still_running, privileged, notice, files, processes
    agent_id = Column(Integer, nullable=True)
    requested_by = Column(Integer, nullable=True)
    requested_at = Column(DateTime, default=datetime.utcnow)
    sent_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=False)
    sig = Column(Text, nullable=True)                   # agentless: signed when asked, checked before logging in

    __table_args__ = (Index("ix_sw_action_tenant_target", "tenant_id", "target_key"),)


class SoftwareBlock(Base):
    """What one PC reports for a "keep stopped" software item (the AI tools' twin is grc_ai_pc_blocks)."""

    __tablename__ = "grc_software_blocks"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False, index=True)
    target_key = Column(String(300), nullable=False)
    state = Column(String(24), nullable=False)          # blocked | unblocked | failed | not_supported | not_found | needs_admin
    detail = Column(String(500), nullable=True)
    programs = Column(JSON, nullable=True)
    agent_id = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    via = Column(String(16), nullable=True)             # agent | agentless
    target = Column(Text, nullable=True)                # agentless: the item as kept stopped (its folders / packages)
    applied = Column(JSON, nullable=True)               # agentless: exactly what was changed, to put it back on allow
