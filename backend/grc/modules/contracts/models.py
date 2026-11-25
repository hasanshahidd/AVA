"""Contract management: two additive, tenant-scoped tables.

  grc_contracts         one row per agreement
  grc_contract_assets   the IT assets an agreement covers

ITIL roles (``kind``):
  customer  SLA with a Help Desk customer        -> may carry the ticket SLA
  internal  OLA with an internal department      -> may carry the ticket SLA
  supplier  underpinning contract with a vendor  -> shown to the agent, never drives the clock

Both tables are new, so Base.metadata.create_all creates them on every tenant DB
at engine init (no Alembic, no per-tenant ALTER). Importing the router in main.py
registers the classes on Base.metadata, the same way license_management does.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint,
)

from grc.models import Base


class Contract(Base):
    __tablename__ = "grc_contracts"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)

    reference = Column(String(120), nullable=False)          # contract number, unique per tenant
    title = Column(String(300), nullable=False)
    kind = Column(String(20), nullable=False, default="supplier")         # customer | internal | supplier
    contract_type = Column(String(40), nullable=False, default="support")  # support | maintenance | ...

    # Parties. customer -> customer_id; internal -> department_id; supplier -> supplier_* text.
    customer_id = Column(Integer, ForeignKey("grc_hd_customer.id", ondelete="SET NULL"), nullable=True, index=True)
    department_id = Column(Integer, ForeignKey("grc_hd_department.id", ondelete="SET NULL"), nullable=True, index=True)
    supplier_name = Column(String(255), nullable=True)
    supplier_contact = Column(String(255), nullable=True)     # name
    supplier_email = Column(String(255), nullable=True)
    supplier_phone = Column(String(100), nullable=True)
    support_reference = Column(String(120), nullable=True)    # the vendor's customer/support ID
    supplier_terms = Column(Text, nullable=True)              # e.g. "4h on-site, 24x7" (informational)

    # Customer/internal contracts: the Help Desk SLA (with its business hours and
    # holidays = coverage hours) that replaces the default on covered tickets.
    sla_id = Column(Integer, ForeignKey("grc_hd_service_level_agreement.id", ondelete="SET NULL"),
                    nullable=True, index=True)

    start_date = Column(DateTime, nullable=True)
    end_date = Column(DateTime, nullable=True)                 # NULL = open-ended
    auto_renew = Column(Boolean, nullable=False, default=False)
    notice_days = Column(Integer, nullable=False, default=30)  # renewal alert window
    value = Column(Float, nullable=True)
    currency = Column(String(8), nullable=False, default="USD")

    owner_user_id = Column(Integer, nullable=True, index=True)  # gets renewal alerts
    status = Column(String(20), nullable=False, default="active")  # draft | active | terminated (expired is derived)
    notes = Column(Text, nullable=True)
    last_alert_at = Column(DateTime, nullable=True)            # last renewal alert sent

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(String(255), nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant_id", "reference", name="uq_contract_tenant_reference"),
        Index("ix_contract_tenant_kind", "tenant_id", "kind"),
    )


class ContractAsset(Base):
    __tablename__ = "grc_contract_assets"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    contract_id = Column(Integer, ForeignKey("grc_contracts.id", ondelete="CASCADE"), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("grc_it_assets.id", ondelete="CASCADE"), nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("contract_id", "asset_id", name="uq_contract_asset"),
    )
