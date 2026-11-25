from ._64_helpdesk_major_approval_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey, UniqueConstraint

# =============================================================================
# Help Desk wave F — chat-channel intake (WhatsApp via Meta Cloud API or Twilio).
# New tables only; create_all builds them at boot.
# =============================================================================


class HDWhatsAppChannel(Base):
    """The tenant's WhatsApp channel (one per tenant). `channel_key` is the random,
    unguessable id in the public webhook URL; the provider signature is the real auth.
    Secret columns hold `crypto.encrypt_secret` ciphertext and are never serialized."""
    __tablename__ = "grc_hd_whatsapp_channel"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, unique=True)
    provider = Column(String(10), nullable=False, default="meta")   # meta | twilio
    enabled = Column(Boolean, nullable=False, default=False)
    channel_key = Column(String(64), nullable=False, unique=True)

    phone_number_id = Column(String(64), nullable=True)      # Meta: the WABA phone number id
    sender_number = Column(String(32), nullable=True)        # Twilio: the WhatsApp sender, +E.164
    twilio_account_sid = Column(String(64), nullable=True)

    app_secret = Column(Text, nullable=True)                 # Meta app secret (webhook HMAC)
    access_token = Column(Text, nullable=True)               # Meta system-user token (send)
    verify_token = Column(Text, nullable=True)               # Meta webhook verify handshake
    twilio_auth_token = Column(Text, nullable=True)          # Twilio auth token (HMAC + basic auth)

    last_inbound_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HDChannelMessage(Base):
    """Provider message ids already handled. Inbound ids dedupe provider retries
    (`direction` "in"); outbound ids map a later delivery-failure status back to
    its ticket (`direction` "out")."""
    __tablename__ = "grc_hd_channel_message"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    provider = Column(String(10), nullable=False)
    direction = Column(String(3), nullable=False, default="in")
    message_id = Column(String(128), nullable=False)
    ticket_id = Column(Integer, ForeignKey("grc_hd_ticket.id", ondelete="CASCADE"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "direction", "message_id", name="uq_hd_channel_message"),
    )
