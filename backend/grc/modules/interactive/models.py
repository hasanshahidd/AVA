"""grc_ui_saved_views — a named filter/sort/search set a user keeps for one screen ("scope").

Brand-new table, so Base.metadata.create_all creates it on every tenant DB at engine init
(no Alembic, no ALTER). Importing the router at app load registers the class (see main.py).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String

from grc.models import Base


class UISavedView(Base):
    __tablename__ = "grc_ui_saved_views"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, nullable=False, index=True)           # owner (grc_users.id)
    scope = Column(String(120), nullable=False)                     # which screen/entity, e.g. "findings"
    name = Column(String(120), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)            # {filters, q, sort, ...} — opaque to the server
    is_shared = Column(Boolean, nullable=False, default=False)      # visible to everyone in the tenant
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_ui_saved_views_tenant_scope", "tenant_id", "scope"),)
