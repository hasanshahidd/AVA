"""Traffic analysis (grc/modules/netflow): NetFlow / IPFIX / sFlow aggregated into 5-minute buckets, and the
external destinations each internal address has talked to (for "new destination" events).

New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from sqlalchemy import BigInteger

from ._00_base import Base, Column, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint, datetime


class NetFlowBucket(Base):
    """Traffic of one 5-minute bucket, one exporter, one conversation (src, dst, protocol, application port).
    Per exporter and bucket only the top N conversations are kept; the rest is one row with src/dst NULL ("other")."""
    __tablename__ = "grc_net_flow_buckets"
    __table_args__ = (Index("ix_net_flow_tenant_ts", "tenant_id", "ts"),)

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    ts = Column(DateTime, nullable=False)                              # bucket start (UTC)
    exporter_asset_id = Column(Integer, nullable=True, index=True)     # the router / switch / firewall that exported
    exporter_ip = Column(String(64), nullable=True)
    if_in = Column(Integer, nullable=True)                             # exporter ifIndex the traffic came in on
    if_out = Column(Integer, nullable=True)
    src_ip = Column(String(64), nullable=True)                         # NULL = "other" (outside the top N)
    dst_ip = Column(String(64), nullable=True)
    protocol = Column(Integer, nullable=True)                          # IP protocol number: 6 TCP, 17 UDP, 1 ICMP
    app_port = Column(Integer, nullable=True)                          # the lower of the two ports: usually the service
    bytes = Column(Float, nullable=False, default=0)                   # already scaled by the sampling rate
    packets = Column(Float, nullable=False, default=0)
    flows = Column(Integer, nullable=False, default=0)


class NetFlowSeen(Base):
    """An external address an internal address has talked to: first / last time and volume."""
    __tablename__ = "grc_net_flow_seen"
    __table_args__ = (UniqueConstraint("tenant_id", "src_ip", "dst_ip", name="uq_net_flow_seen"),)

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    src_ip = Column(String(64), nullable=False)
    dst_ip = Column(String(64), nullable=False)
    asset_id = Column(Integer, nullable=True)
    first_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    bytes = Column(Float, nullable=False, default=0)
