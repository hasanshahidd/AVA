from ._64_helpdesk_major_approval_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk wave E — locations on tickets, typed custom fields, change freezes.
# New tables only (create_all builds them at boot). The two new grc_hd_ticket
# columns (location_id, custom_fields) are healed in itsm_seed._ALTER_COLUMNS.
# =============================================================================


class HDLocation(Base):
    """Site → building → floor, as one tenant-scoped tree. `level` is fixed at
    create and must sit exactly one below its parent's (a site has no parent)."""
    __tablename__ = "grc_hd_location"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    level = Column(String(10), nullable=False)             # site | building | floor
    parent_id = Column(Integer, ForeignKey("grc_hd_location.id"), nullable=True, index=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDCustomField(Base):
    """An admin-defined, typed ticket field. Values live per ticket in
    grc_hd_ticket.custom_fields (JSON object keyed by this row's id)."""
    __tablename__ = "grc_hd_custom_field"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    label = Column(String(120), nullable=False)
    field_type = Column(String(20), nullable=False)         # text | number | select | date | checkbox (+ form types)
    options = Column(JSON, nullable=True)                   # list[str], select / multiselect only
    required = Column(Boolean, default=False, nullable=False)
    process = Column(String(20), nullable=True)             # null = every process
    sort_order = Column(Integer, default=0, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    # r18: set = a question on that catalogue item's request form (not a global ticket field).
    # Plain column (no FK), healed in itsm_seed like the other ALTER-added columns.
    request_item_id = Column(Integer, nullable=True, index=True)
    help_text = Column(String(500), nullable=True)          # r18: shown behind (i)
    show_if = Column(JSON, nullable=True)                   # r18: {"field_id": int, "equals": str}
    # F16: a global incident field shown only for tickets in this incident category (key) or under it.
    # Healed in itsm_seed like request_item_id.
    category_key = Column(String(255), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDChangeFreeze(Base):
    """A change-freeze window (naive UTC). Submitting or scheduling a non-emergency
    change whose planned window overlaps one is refused."""
    __tablename__ = "grc_hd_change_freeze"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=False)
    reason = Column(String(500), nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
