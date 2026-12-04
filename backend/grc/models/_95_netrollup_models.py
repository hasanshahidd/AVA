"""Long-term network history (grc/modules/netmon/rollup.py): hourly and daily rollups of the raw 5-minute interface
samples (NetIfSample) and flow buckets (NetFlowBucket). Raw rows are kept for days, hourly rows for months, daily
rows for years (settings: sample / flow retention, hourly_retention_days, daily_retention_days).

ponytail: plain Postgres tables, one row per period; past ~100 M rows per tier, TimescaleDB hypertables with
continuous aggregates (and native retention policies) are the upgrade path.
New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from sqlalchemy import BigInteger

from ._00_base import Base, Column, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint


class NetIfRollup(Base):
    """One interface over one hour or day: average / peak rates and utilization, bytes moved, errors, uptime share."""
    __tablename__ = "grc_net_if_rollups"
    __table_args__ = (UniqueConstraint("tenant_id", "res", "connection_id", "if_index", "ts", name="uq_net_if_rollup"),
                      Index("ix_net_if_rollup_tenant_res_ts", "tenant_id", "res", "ts"))

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    res = Column(String(4), nullable=False)                 # hour | day
    ts = Column(DateTime, nullable=False)                   # period start (UTC)
    connection_id = Column(Integer, nullable=False)
    if_index = Column(Integer, nullable=False)
    asset_id = Column(Integer, nullable=True)
    if_name = Column(String(120), nullable=True)
    samples = Column(Integer, nullable=False, default=0)    # raw samples with rates behind this row
    in_bps_avg = Column(Float, nullable=True)
    out_bps_avg = Column(Float, nullable=True)
    in_bps_max = Column(Float, nullable=True)
    out_bps_max = Column(Float, nullable=True)
    in_util_avg = Column(Float, nullable=True)
    out_util_avg = Column(Float, nullable=True)
    in_util_max = Column(Float, nullable=True)
    out_util_max = Column(Float, nullable=True)
    in_bytes = Column(Float, nullable=True)
    out_bytes = Column(Float, nullable=True)
    err_pct_avg = Column(Float, nullable=True)
    err_pct_max = Column(Float, nullable=True)
    up_pct = Column(Float, nullable=True)                   # % of samples with the port operationally up


class NetFlowRollup(Base):
    """NetFlowBucket summed per hour or day; same columns, so the traffic queries run on it unchanged.
    Per exporter and period only the top conversations are kept, the rest is one "other" row (src/dst NULL)."""
    __tablename__ = "grc_net_flow_rollups"
    __table_args__ = (Index("ix_net_flow_rollup_tenant_res_ts", "tenant_id", "res", "ts"),)

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    res = Column(String(4), nullable=False)                 # hour | day
    ts = Column(DateTime, nullable=False)
    exporter_asset_id = Column(Integer, nullable=True)
    exporter_ip = Column(String(64), nullable=True)
    if_in = Column(Integer, nullable=True)
    if_out = Column(Integer, nullable=True)
    src_ip = Column(String(64), nullable=True)
    dst_ip = Column(String(64), nullable=True)
    protocol = Column(Integer, nullable=True)
    app_port = Column(Integer, nullable=True)
    bytes = Column(Float, nullable=False, default=0)
    packets = Column(Float, nullable=False, default=0)
    flows = Column(Integer, nullable=False, default=0)
