"""AI inventory tables (registered by one star-import in grc/models/__init__.py; create_all builds them)."""
from sqlalchemy import BigInteger

from ...models._00_base import (JSON, Base, Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text,
                                UniqueConstraint, datetime, relationship)

__all__ = ["AiApproval", "AiBrowserVisit", "AiCriticalityItem", "AiPcBlock", "AiRepoWebhook", "AiSaasUsage"]


class AiApproval(Base):
    """An approval decision for one catalogue key: estate-wide (asset_id NULL) or a per-asset override.
    One row per (tenant, catalogue_key, asset_id), enforced in approval.set_approval."""

    __tablename__ = "grc_ai_approvals"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    catalogue_key = Column(String(64), nullable=False)
    asset_id = Column(Integer, nullable=True)   # NULL = estate-wide
    status = Column(String(24), nullable=False, default="unreviewed")
    conditions = Column(Text, nullable=True)
    block_on_pcs = Column(Boolean, nullable=True)   # rejected: also block on PCs (NULL = yes, when the tenant switch is on)
    block_mode = Column(String(16), nullable=True)  # NULL = today's block; "deny_run" = also deny running (agent 1.5.4+)
    decided_by = Column(Integer, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_ai_approval_tenant_key", "tenant_id", "catalogue_key"),)


class AiPcBlock(Base):
    """What a PC's agent last reported for blocking one rejected AI tool (pc_block.py). One row per
    (tenant, asset, catalogue key). `programs` holds program file names only, never paths (paths name the user)."""

    __tablename__ = "grc_ai_pc_blocks"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False, index=True)
    catalogue_key = Column(String(64), nullable=False)
    state = Column(String(24), nullable=False)        # blocked | unblocked | failed | not_supported | not_found
    detail = Column(String(500), nullable=True)
    programs = Column(JSON, nullable=True)
    agent_id = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "asset_id", "catalogue_key", name="uq_ai_pc_block"),)


class AiCriticalityItem(Base):
    """An AI-system criticality assessment (kind "ai" of Criticality Assessments, F16): one AI item of the
    inventory (host + catalogue key) scored 1-4 on five criteria, through the shared submit -> business owner
    -> CISO flow. The CISO-approved result is written onto the host's AI item (criticality.record_on_item)."""

    __tablename__ = "grc_ai_criticality_items"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    host_asset_id = Column(Integer, ForeignKey("grc_it_assets.id", ondelete="CASCADE"), nullable=False, index=True)
    catalogue_key = Column(String(64), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)       # what it is used for

    business_owner_user_id = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    business_owner_name = Column(String(255), nullable=True)
    business_owner_designation = Column(String(255), nullable=True)
    business_owner_phone = Column(String(64), nullable=True)
    business_owner_email = Column(String(255), nullable=True)
    assessor_user_id = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    assessor_name = Column(String(255), nullable=True)
    assessor_designation = Column(String(255), nullable=True)
    assessor_phone = Column(String(64), nullable=True)
    assessor_email = Column(String(255), nullable=True)
    date_of_assessment = Column(Date, nullable=True)

    data_sensitivity = Column(Integer, nullable=True)    # 1-4 each, see criticality.CRITERIA
    autonomy = Column(Integer, nullable=True)
    human_oversight = Column(Integer, nullable=True)
    external_exposure = Column(Integer, nullable=True)
    model_source = Column(Integer, nullable=True)
    total_score = Column(Integer, nullable=True)
    criticality_level = Column(String(32), nullable=True, index=True)
    comments = Column(Text, nullable=True)

    approval_status = Column(String(32), nullable=True, default="draft", index=True)
    current_approval_tier = Column(Integer, nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    submitted_by = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    rejected_by = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    rejection_reason = Column(Text, nullable=True)

    created_by = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    updated_by = Column(Integer, ForeignKey("grc_users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    host = relationship("ITAsset", foreign_keys=[host_asset_id])
    business_owner_user = relationship("GRCUser", foreign_keys=[business_owner_user_id])
    assessor_user = relationship("GRCUser", foreign_keys=[assessor_user_id])
    submitter = relationship("GRCUser", foreign_keys=[submitted_by])
    approver = relationship("GRCUser", foreign_keys=[approved_by])
    rejecter = relationship("GRCUser", foreign_keys=[rejected_by])

    __table_args__ = (Index("ix_ai_crit_tenant_item", "tenant_id", "host_asset_id", "catalogue_key"),)
class AiRepoWebhook(Base):
    """The GitHub push webhook of one repository asset (F15): one row per (tenant, asset), enforced in
    repo_webhook.setup. The URL token is stored only as its SHA-256; the HMAC secret is encrypted with the
    connector credential key (like the Help Desk sync webhook secret) and never returned after setup."""

    __tablename__ = "grc_ai_repo_webhooks"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True)
    secret_enc = Column(Text, nullable=False)
    recent_deliveries = Column(JSON, nullable=True)      # last X-GitHub-Delivery ids (replay guard)
    last_delivery_at = Column(DateTime, nullable=True)
    last_result = Column(String(120), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class AiSaasUsage(Base):
    """Cloud AI use per (catalogue key, source, user, day), from identity-provider app grants and proxy logs
    (plan §8.12). Aggregates only: never a URL, a prompt or a raw log line. user_ref is a keyed pseudonym
    unless the tenant opted in to names ("*" = granted for every user by an admin). Kept 30 days."""

    __tablename__ = "grc_ai_saas_usage"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    catalogue_key = Column(String(64), nullable=False)
    source = Column(String(48), nullable=False)        # identity:entra | identity:okta | identity:google_workspace | proxy:<vendor>
    user_ref = Column(String(160), nullable=False)
    day = Column(Date, nullable=False)
    bytes = Column(BigInteger, nullable=True)          # proxy only; grants carry no volume
    evidence = Column(JSON, nullable=True)             # app name, scopes, request count, inventory asset ids
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "catalogue_key", "source", "user_ref", "day", name="uq_ai_saas_usage"),
                      Index("ix_ai_saas_usage_tenant_day", "tenant_id", "day"))


class AiBrowserVisit(Base):
    """Visits to AI websites from a PC's browser history (browser_history.py), per (PC, browser file, site, UTC day).
    The PC sends only AI sites (filtered there): host + day, never a title or content; full URLs only when the
    tenant's ai_browser_full_urls switch is on. last_visit_id: a resent visit (id <= it) is not counted twice."""

    __tablename__ = "grc_ai_browser_visits"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    host_asset_id = Column(Integer, nullable=False)
    browser = Column(String(32), nullable=False)          # browser_history.BROWSERS key
    profile = Column(String(160), nullable=False, default="")
    user_name = Column(String(128), nullable=False, default="")
    site = Column(String(253), nullable=False)            # the host name visited (chatgpt.com)
    catalogue_key = Column(String(64), nullable=False)
    day = Column(Date, nullable=False)                    # UTC
    visits = Column(Integer, nullable=False, default=0)
    last_visit_id = Column(BigInteger, nullable=False, default=0)
    urls = Column(JSON, nullable=True)                    # only with ai_browser_full_urls on; at most URLS_KEPT
    origin = Column(String(12), nullable=False)           # agent | agentless
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "host_asset_id", "browser", "profile", "user_name", "site", "day",
                                       name="uq_ai_browser_visit"),
                      Index("ix_ai_browser_visit_tenant_day", "tenant_id", "day"))
