from ._60_helpdesk_native_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk night-b — mailbox rules + intake log, per-agent notification
# preferences / daily digest, and collab-channel (Teams/Slack) posts.
# New tables only; create_all builds them at boot.
# =============================================================================


class HDMailRule(Base):
    """One inbound-mail rule. Evaluated in `position` order before a mail becomes a
    ticket or a reply; the first match wins unless it has `continue_matching`.
    `conditions` = [{"field", "op", "value", "header"?}], combined by `match` (all|any).
    `action`: ignore | block_sender | spam (drop the mail) or route (set the set_* fields)."""
    __tablename__ = "grc_hd_mail_rule"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(140), nullable=False)
    position = Column(Integer, nullable=False, default=100)
    enabled = Column(Boolean, nullable=False, default=True)
    builtin_key = Column(String(40), nullable=True)     # shipped default: can be disabled, not deleted
    match = Column(String(5), nullable=False, default="all")
    conditions = Column(JSON, nullable=False, default=list)
    action = Column(String(20), nullable=False, default="route")
    continue_matching = Column(Boolean, nullable=False, default=False)
    set_process = Column(String(30), nullable=True)
    set_ticket_type_id = Column(Integer, ForeignKey("grc_hd_ticket_type.id", ondelete="SET NULL"), nullable=True)
    set_priority_id = Column(Integer, ForeignKey("grc_hd_ticket_priority.id", ondelete="SET NULL"), nullable=True)
    set_department_id = Column(Integer, ForeignKey("grc_hd_department.id", ondelete="SET NULL"), nullable=True)
    set_team_id = Column(Integer, ForeignKey("grc_teams.id", ondelete="SET NULL"), nullable=True)
    set_request_item_id = Column(Integer, nullable=True)  # r18: the catalogue item the new request is for
    add_tag = Column(String(140), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDMailBlockedSender(Base):
    """A sender a `block_sender` rule blocked: their later mail is dropped before the rules run."""
    __tablename__ = "grc_hd_mail_blocked_sender"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    address = Column(String(255), nullable=False)
    rule_id = Column(Integer, ForeignKey("grc_hd_mail_rule.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_mail_blocked_sender", "tenant_id", "address", unique=True),)


class HDMailIntakeLog(Base):
    """What happened to each inbound mail: created | threaded | ignored | blocked | spam | loop_guard."""
    __tablename__ = "grc_hd_mail_intake_log"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    received_at = Column(DateTime, default=datetime.utcnow, index=True)
    mailbox = Column(String(255), nullable=True)
    from_addr = Column(String(255), nullable=True)
    subject = Column(String(255), nullable=True)
    outcome = Column(String(20), nullable=False)
    detail = Column(String(255), nullable=True)
    rule_id = Column(Integer, nullable=True)            # no FK: the log outlives a deleted rule
    ticket_id = Column(Integer, nullable=True)


class HDNotifyPref(Base):
    """One agent's notification choices. `prefs` = {event: {"bell": bool, "email": bool}};
    a missing event means the built-in default (notify.EVENTS). Digest: one email a day at
    `digest_hour` (tenant time); `digest_last_sent_on` makes the send once-per-day."""
    __tablename__ = "grc_hd_notify_pref"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("grc_users.id", ondelete="CASCADE"), nullable=False)
    prefs = Column(JSON, nullable=False, default=dict)
    digest_enabled = Column(Boolean, nullable=False, default=False)
    digest_hour = Column(Integer, nullable=False, default=8)
    digest_last_sent_on = Column(Date, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("uq_hd_notify_pref_user", "tenant_id", "user_id", unique=True),)


class HDCollabPost(Base):
    """Post chosen Help Desk events to a connected collab connection (Teams / Slack / …,
    an IntegrationConnection of category 'collab'). `channel_id` is passed to the adapter
    (Slack channel id, Teams Graph channel id; blank = the connection's default / webhook)."""
    __tablename__ = "grc_hd_collab_post"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, ForeignKey("grc_integration_connections.id", ondelete="CASCADE"), nullable=False)
    channel_id = Column(String(200), nullable=True)
    events = Column(JSON, nullable=False, default=list)
    enabled = Column(Boolean, nullable=False, default=True)
    last_status = Column(String(20), nullable=True)
    last_error = Column(String(500), nullable=True)
    last_sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
