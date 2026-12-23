"""Data protection tables, registered by one star-import in grc/models/__init__.py; create_all builds them.

grc_dp_browser_keys    keys the CAIVA Data Guard browser extension sends: only the sha256, a display prefix and last four.
grc_dp_browser_events  one decision of the extension (blocked, warned, masked, sent anyway, cancelled): the site, the
                       kinds found with counts, who and where. Never any of the text.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String

from grc.models._00_base import Base

__all__ = ["DpBrowserKey", "DpBrowserEvent"]


class DpBrowserKey(Base):
    __tablename__ = "grc_dp_browser_keys"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True)
    key_prefix = Column(String(80), nullable=False)
    key_last4 = Column(String(4), nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class DpBrowserEvent(Base):
    __tablename__ = "grc_dp_browser_events"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    at = Column(DateTime, nullable=False)                    # when it happened in the browser (UTC)
    site = Column(String(253), nullable=False)               # host name only
    kinds = Column(JSON, nullable=False)                     # {"card": 1, "secret": 2}; {} when too_large
    too_large = Column(Boolean, nullable=False, default=False)   # the text was too large to check
    action = Column(String(12), nullable=False)              # blocked | warned | masked | sent_anyway | cancelled
    trigger = Column(String(8), nullable=False)              # paste | send | drop
    device = Column(String(120), nullable=True)
    user_email = Column(String(200), nullable=True)
    browser = Column(String(60), nullable=True)
    ext_version = Column(String(20), nullable=True)
    key_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_dp_browser_event_time", "tenant_id", "at"),)
