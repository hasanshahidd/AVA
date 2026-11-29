from ._62_helpdesk_itsm_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk round 3 (mail-ldap): email Message-ID threading + LDAP first-sign-in
# rate limiting. New tables only; create_all builds them at boot.
# =============================================================================


class HDMailMessage(Base):
    """One Message-ID the Help Desk sent or received, and the ticket it belongs to.

    Every outbound mail that names a ticket (acknowledgement, agent reply, CSAT link,
    agent notification) and every inbound mail that became a ticket or a reply is
    recorded, so a reply is matched by its In-Reply-To / References headers even when
    the "[#id]" subject token was removed. A row in its own table rather than a column
    on grc_hd_communication because most outbound mail (acknowledgements, notifications)
    has no communication row. ticket_id is a soft link: the row is written in its own
    session, possibly before the caller's ticket insert is committed."""
    __tablename__ = "grc_hd_mail_message"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    ticket_id = Column(Integer, nullable=False)
    message_id = Column(String(512), nullable=False)   # normalised: no angle brackets, lower-case
    direction = Column(String(3), nullable=False)      # out | in
    in_reply_to = Column(String(512), nullable=True)   # inbound only: what it answered
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("ix_hd_mail_message_lookup", "tenant_id", "message_id"),)


class LdapLoginAttempt(Base):
    """Failed first-time directory sign-ins for an identifier that has no account yet.

    An existing account's failures count on grc_users (the password-login lockout);
    an unknown identifier has no user row, so its counter lives here and uses the same
    policy threshold and lock minutes."""
    __tablename__ = "grc_ldap_login_attempt"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    identifier = Column(String(255), nullable=False)   # lower-cased typed sign-in name
    failed_count = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("uq_ldap_login_attempt", "tenant_id", "identifier", unique=True),)
