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
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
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

    # rfp-b (KMBL Legal). Existing tenant DBs get these from itsm_seed._CONTRACT_ALTER_COLUMNS.
    parent_id = Column(Integer, ForeignKey("grc_contracts.id", ondelete="SET NULL"), nullable=True, index=True)
    relation = Column(String(20), nullable=True)               # addendum | renewal (children only)
    primary_contact = Column(JSON, nullable=True)              # {name, email, phone, role}
    secondary_contact = Column(JSON, nullable=True)
    # Owner = user | team | department. owner_user_id is kept as the legacy mirror of an
    # accountable USER; a row with only owner_user_id reads as accountable = that user.
    accountable_type = Column(String(20), nullable=True)
    accountable_id = Column(Integer, nullable=True)
    responsible_type = Column(String(20), nullable=True)
    responsible_id = Column(Integer, nullable=True)
    alert_days = Column(String(40), nullable=True)             # "90,60,30"; NULL = 90,60,30
    alerts_sent = Column(JSON, nullable=True)                  # ["<end YYYY-MM-DD>:<days>", ...] fire-once ledger

    # night-f: pre-paid hours bank (hours.py). NULL hours_total = no bank. Billable worklogs on
    # covered tickets draw it down. Existing tenant DBs get these from itsm_seed._CONTRACT_ALTER_COLUMNS.
    hours_total = Column(Float, nullable=True)                 # allowance per period, in hours
    hours_period = Column(String(10), nullable=True)           # one_off | monthly | yearly
    hours_rollover = Column(Boolean, nullable=False, default=False)  # unused hours carry into the next period
    hours_alerts_sent = Column(JSON, nullable=True)            # ["<period start>:<80|100>", ...] fire-once ledger

    # r3-reports (RFP row 29): the purchase order behind the contract. itsm_seed ALTERs them in.
    po_number = Column(String(120), nullable=True)
    po_date = Column(DateTime, nullable=True)

    # r18 (Halo row 42): underpinning-contract targets. A covered ticket runs a UC clock (helpdesk_native/ola.py)
    # on uc_calendar_sla_id's working hours (NULL = round the clock). itsm_seed ALTERs them in.
    uc_response_minutes = Column(Integer, nullable=True)
    uc_resolve_minutes = Column(Integer, nullable=True)
    uc_calendar_sla_id = Column(Integer, nullable=True)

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


class ContractDocument(Base):
    """A file in the contract's document repository (signed contract, addendum, ...).
    Bytes live on disk in the Help Desk attachment store (random storage_key, tenant dir),
    never in the DB. `version` counts up per contract and doc_type."""
    __tablename__ = "grc_contract_documents"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    contract_id = Column(Integer, ForeignKey("grc_contracts.id", ondelete="CASCADE"), nullable=False, index=True)
    doc_type = Column(String(20), nullable=False, default="contract")   # contract | addendum | other
    version = Column(Integer, nullable=False, default=1)
    filename = Column(String(255), nullable=False)
    content_type = Column(String(140), nullable=True)
    size_bytes = Column(Integer, nullable=True)
    storage_key = Column(String(64), nullable=False)
    uploaded_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
