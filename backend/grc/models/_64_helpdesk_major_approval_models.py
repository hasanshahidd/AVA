from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk wave B — multi-step approval chains + approve-from-email links.
# (Major-incident state is plain columns on grc_hd_ticket, healed in itsm_seed.)
# =============================================================================


class HDApprovalChain(Base):
    """An admin-defined approval chain: ordered stages, sequential across stages,
    parallel approvers within a stage. Matched when an approval opens, by process
    plus (optionally) change_type / request category; the most specific wins.
    stages = [{"role_codes": ["ROLE-*"], "users": ["a@x"], "quorum": 1}, ...]."""
    __tablename__ = "grc_hd_approval_chain"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    process = Column(String(20), nullable=False)            # change | service_request
    change_type = Column(String(20), nullable=True)         # null = any
    request_category = Column(String(100), nullable=True)   # null = any
    stages = Column(JSON, nullable=False)
    enabled = Column(Boolean, server_default=text("true"))

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDApprovalToken(Base):
    """Approve-from-email link: one per approver per stage, single-use, expiring.
    Only the SHA-256 of the token is stored. The token only identifies the
    approval — the approver must still be signed in as `approver_email`."""
    __tablename__ = "grc_hd_approval_token"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    approval_id = Column(Integer, ForeignKey("grc_hd_approval.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    stage = Column(Integer, nullable=False)
    approver_email = Column(String(255), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
