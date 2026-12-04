"""DB & Device Health dashboards: performance samples, alert history, saved views, per-query I/O samples.

New tables only: created per tenant by Base.metadata.create_all on engine init.
Perf samples, alert history and query I/O samples are pruned by metrics.prune (30 days); views are kept.
"""
from ._00_base import JSON, Base, Column, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint, datetime


class DbHealthPerf(Base):
    """One performance sample (PerformanceMonitor / DBA Dash style). The computed columns are rates / gauges
    served by the API; `raw` holds the DB's cumulative counters for the next delta and is never served."""
    __tablename__ = "grc_db_health_perf"
    __table_args__ = (Index("ix_grc_db_health_perf_conn_ts", "connection_id", "ts"),
                      Index("ix_grc_db_health_perf_tenant_ts", "tenant_id", "ts"))

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    ts = Column(DateTime, nullable=False)                 # UTC, naive
    cpu_sql = Column(Float, nullable=True)
    cpu_other = Column(Float, nullable=True)
    mem_used_pct = Column(Float, nullable=True)
    mem_used_mb = Column(Float, nullable=True)
    mem_total_mb = Column(Float, nullable=True)
    active_sessions = Column(Float, nullable=True)
    total_sessions = Column(Float, nullable=True)
    threads_used = Column(Float, nullable=True)
    threads_max = Column(Float, nullable=True)
    read_mb_s = Column(Float, nullable=True)
    write_mb_s = Column(Float, nullable=True)
    read_lat_ms = Column(Float, nullable=True)
    write_lat_ms = Column(Float, nullable=True)
    iops = Column(Float, nullable=True)
    tps = Column(Float, nullable=True)
    waits = Column(JSON, nullable=True)                   # {wait type: ms per s | sessions waiting}
    raw = Column(JSON, nullable=True)                     # cumulative counters: never returned by the API


class DbHealthAlert(Base):
    """One alert / recovery sent by alerts.notify_if_worse. Channels hold only name, ok, recipient count and a
    short scrubbed error: never URLs, email addresses or user ids."""
    __tablename__ = "grc_db_health_alerts"
    __table_args__ = (Index("ix_grc_db_health_alerts_tenant_id", "tenant_id", "id"),
                      Index("ix_grc_db_health_alerts_conn", "connection_id"))

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    connection_name = Column(String(255), nullable=True)
    engine = Column(String(30), nullable=True)
    ts = Column(DateTime, default=datetime.utcnow, nullable=False)
    event = Column(String(20), nullable=False)            # alert | recovered
    status = Column(String(20), nullable=True)
    subject = Column(String(300), nullable=True)
    checks = Column(JSON, nullable=True)
    channels = Column(JSON, nullable=True)


class DbHealthView(Base):
    """Saved custom dashboard: up to 12 panels of (connection, metric)."""
    __tablename__ = "grc_db_health_views"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_db_health_view_name"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    panels = Column(JSON, nullable=False, default=list)


class DbHealthQueryIo(Base):
    """I/O counters of one top_queries statement per run, next to DbHealthQueryStat (same query_id / ts).
    reads = blocks / physical reads / rows examined (engine dependent), io_ms = time spent reading."""
    __tablename__ = "grc_db_health_query_io"
    __table_args__ = (Index("ix_grc_db_health_qio_conn_q_ts", "connection_id", "query_id", "ts"),
                      Index("ix_grc_db_health_qio_tenant_ts", "tenant_id", "ts"))

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    query_id = Column(String(100), nullable=False)
    ts = Column(DateTime, nullable=False)
    reads = Column(Float, nullable=True)
    io_ms = Column(Float, nullable=True)
    delta_reads = Column(Float, nullable=True)
    delta_io_ms = Column(Float, nullable=True)


class DbHealthPerfExt(Base):
    """Extra served metrics of one perf sample (blocking, deadlocks, cache, execution time, host CPU source).
    A separate table so existing tenant databases need no ALTER; one row per DbHealthPerf row."""
    __tablename__ = "grc_db_health_perf_ext"
    __table_args__ = (Index("ix_grc_db_health_perf_ext_conn_ts", "connection_id", "ts"),)

    perf_id = Column(Integer, primary_key=True)          # DbHealthPerf.id
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    ts = Column(DateTime, nullable=False)
    data = Column(JSON, nullable=True)                   # EXT_FIELDS of perf.py + "host_source"
