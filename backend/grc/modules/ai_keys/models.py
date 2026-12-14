"""AI provider keys seen on PCs (fingerprints only) and the provider-reported usage of watched keys.
Registered by one star-import in grc/models/__init__.py; create_all builds both tables."""
from sqlalchemy import BigInteger

from ...models._00_base import (Base, Column, Date, DateTime, Float, ForeignKey, Index, Integer, String,
                                UniqueConstraint, datetime)

__all__ = ["AiKeySighting", "AiKeyUsageDay"]


class AiKeySighting(Base):
    """One place on a PC where a provider key was found (an environment variable or a file). The key never leaves
    the PC: only fp (the first 32 hex of its SHA-256) and its last 4 characters. A place no longer reported by the
    origin that saw it gets gone_at (kept, not deleted); seeing it again clears gone_at."""

    __tablename__ = "grc_ai_key_sightings"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    host_asset_id = Column(Integer, nullable=False, index=True)
    provider = Column(String(20), nullable=False)
    fp = Column(String(32), nullable=False, index=True)
    hint = Column(String(4), nullable=True)
    kind = Column(String(8), nullable=False)          # env | file
    where = Column(String(500), nullable=False)       # variable name, or path with the home folder as ~
    scope = Column(String(8), nullable=True)          # user | machine
    os_user = Column(String(128), nullable=True)
    app = Column(String(80), nullable=True)
    origin = Column(String(12), nullable=False)       # agent | agentless (the last one that reported it)
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    gone_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "host_asset_id", "fp", "kind", "where", name="uq_ai_key_sighting"),)


class AiKeyUsageDay(Base):
    """One UTC day of what a provider reports for a watched account's organisation: kind "usage" rows per API key,
    project, model and user (tokens, requests); kind "cost" rows per project and line item (USD)."""

    __tablename__ = "grc_ai_key_usage_days"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False)
    day = Column(Date, nullable=False)
    kind = Column(String(8), nullable=False, default="usage")
    api_key_id = Column(String(120), nullable=True)
    api_key_label = Column(String(200), nullable=True)            # the provider's key name and redacted value
    is_account_key = Column(Integer, nullable=False, default=0)   # 1: this row is the account's own key (by hint)
    project_id = Column(String(120), nullable=True)
    model = Column(String(160), nullable=True)
    user_id = Column(String(160), nullable=True)
    line_item = Column(String(200), nullable=True)
    requests = Column(BigInteger, nullable=False, default=0)
    input_tokens = Column(BigInteger, nullable=False, default=0)
    output_tokens = Column(BigInteger, nullable=False, default=0)
    cached_tokens = Column(BigInteger, nullable=False, default=0)
    cost_usd = Column(Float, nullable=False, default=0.0)

    __table_args__ = (Index("ix_ai_key_usage_conn_day", "connection_id", "day"),)
