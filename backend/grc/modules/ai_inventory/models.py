"""AI inventory tables (registered by one star-import in grc/models/__init__.py; create_all builds them)."""
from ...models._00_base import Base, Column, DateTime, ForeignKey, Index, Integer, String, Text, datetime

__all__ = ["AiApproval"]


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
    decided_by = Column(Integer, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_ai_approval_tenant_key", "tenant_id", "catalogue_key"),)
