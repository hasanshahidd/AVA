"""Network alarm notifications (grc/modules/netmon/channels.py): one row per SMS / Telegram / WhatsApp send or
suppression. Drives the per-tenant SMS hourly limit and the "N more alarms" summary text.

New table only: created per tenant by Base.metadata.create_all on engine init.
"""
from sqlalchemy import BigInteger

from ._00_base import Base, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, datetime


class NetNotifyLog(Base):
    __tablename__ = "grc_net_notify_log"
    __table_args__ = (Index("ix_net_notify_tenant_channel_ts", "tenant_id", "channel", "ts"),)

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow)
    channel = Column(String(20), nullable=False)                  # sms | telegram | whatsapp
    kind = Column(String(20), nullable=False)                     # alarm | summary | test | suppressed
    alarm_id = Column(Integer, nullable=True)
    ok = Column(Boolean, nullable=False, default=True)
    error = Column(String(300), nullable=True)                    # safe text only, never a token
    summarised = Column(Boolean, nullable=False, default=False)   # suppressed row already counted in a summary SMS
