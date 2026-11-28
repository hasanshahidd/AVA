from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, JSON

# =============================================================================
# Help Desk two-way ITSM sync (round 2, itsm-sync): a Help Desk ticket <-> a record
# in an external ticketing tool (ServiceNow, Jira, BMC Helix, ...), one link per
# (ticket, connection). New tables only; create_all builds them at boot.
# =============================================================================


class HDItsmSyncConfig(Base):
    """Two-way sync settings for one ticketing connection (grc_integration_connections).

    Maps are lists of {"hd": <Help Desk value>, "ext": <external value>} rows: outbound
    uses the first row whose hd matches, inbound the first row whose ext matches.
    directions: {field: "out" | "in" | "both" | "off"} for status, priority, assignee,
    group, comments, attachments, resolution."""
    __tablename__ = "grc_hd_itsm_sync_config"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False)       # soft link: grc_integration_connections.id
    enabled = Column(Boolean, nullable=False, default=False)
    auto_create = Column(Boolean, nullable=False, default=False)  # every new Help Desk ticket is created there
    conflict_rule = Column(String(20), nullable=False, default="latest_wins")  # hd_wins | external_wins | latest_wins
    status_map = Column(JSON, nullable=True)
    priority_map = Column(JSON, nullable=True)
    group_map = Column(JSON, nullable=True)
    directions = Column(JSON, nullable=True)
    webhook_secret_enc = Column(Text, nullable=True)      # connector_credentials-encrypted; never returned
    last_poll_at = Column(DateTime, nullable=True)
    updated_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("uq_hd_itsm_sync_config_conn", "tenant_id", "connection_id", unique=True),)


class HDItsmTicketLink(Base):
    """A Help Desk ticket and the external record it is synced with.

    hd_state / ext_state are each side's field values as of the last successful sync
    (the "last-synced" snapshot): a field differs from its snapshot only when that side
    changed it since, which is how an applied change is never echoed back.
    sent_keys: Help Desk comments/attachments already sent or created by the sync
    ("c<id>" reply, "n<id>" note, "a<id>" attachment). seen_ext: external comment ids
    already brought in. sent_hashes: text hashes of comments we sent, so the copy the
    external tool shows us on the next read is not imported back."""
    __tablename__ = "grc_hd_itsm_ticket_link"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, nullable=False, index=True)     # soft link: grc_hd_ticket.id
    connection_id = Column(Integer, nullable=False, index=True)
    external_id = Column(String(120), nullable=True)            # INC0010234, SEC-12, 4821 ...
    external_url = Column(String(500), nullable=True)
    hd_state = Column(JSON, nullable=True)
    ext_state = Column(JSON, nullable=True)
    sent_keys = Column(JSON, nullable=True)
    seen_ext = Column(JSON, nullable=True)
    sent_hashes = Column(JSON, nullable=True)
    last_synced_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("uq_hd_itsm_link_ticket_conn", "tenant_id", "ticket_id", "connection_id", unique=True),
        Index("ix_hd_itsm_link_ext", "tenant_id", "connection_id", "external_id"),
    )


class HDItsmSyncLog(Base):
    """One sync step: direction (out | in), what (create, status, priority, assignee, group,
    comment, attachment, resolution, conflict, webhook), the change, its result
    (ok | error | skipped | conflict | rejected) and a secret-free error text."""
    __tablename__ = "grc_hd_itsm_sync_log"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False, index=True)
    ticket_id = Column(Integer, nullable=True, index=True)
    link_id = Column(Integer, nullable=True)
    direction = Column(String(5), nullable=False)
    action = Column(String(20), nullable=False)
    detail = Column(JSON, nullable=True)
    result = Column(String(10), nullable=False)
    error = Column(Text, nullable=True)
    retried_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
