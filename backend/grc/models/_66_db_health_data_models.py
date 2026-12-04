"""Database health data platform: high-resolution metrics, query analytics samples and saved plans.

New tables only: created per tenant by Base.metadata.create_all on engine init.
Metrics and query samples are written by grc.modules.db_health.metrics.record_run after each run
and pruned by metrics.prune (30 days); saved plans are user-created and kept.
"""
from ._00_base import JSON, Base, Column, DateTime, Float, ForeignKey, Index, Integer, String, datetime


class DbHealthMetric(Base):
    """One numeric check value of one finished run (PMM / PerformanceMonitor style time series)."""
    __tablename__ = "grc_db_health_metrics"
    __table_args__ = (Index("ix_grc_db_health_metrics_conn_key_ts", "connection_id", "key", "ts"),
                      Index("ix_grc_db_health_metrics_tenant_ts", "tenant_id", "ts"))

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    key = Column(String(60), nullable=False)
    ts = Column(DateTime, nullable=False)                 # UTC, naive
    value = Column(Float, nullable=False)


class DbHealthQueryStat(Base):
    """One top_queries sample per statement per run. calls / total_ms are the DB's cumulative counters;
    delta_* are the increase since the previous sample of the same statement (counter reset aware)."""
    __tablename__ = "grc_db_health_query_stats"
    __table_args__ = (Index("ix_grc_db_health_qstats_conn_q_ts", "connection_id", "query_id", "ts"),
                      Index("ix_grc_db_health_qstats_conn_ts", "connection_id", "ts"),
                      Index("ix_grc_db_health_qstats_tenant_ts", "tenant_id", "ts"))

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    connection_id = Column(Integer, nullable=False)
    query_id = Column(String(100), nullable=False)
    ts = Column(DateTime, nullable=False)
    calls = Column(Float, nullable=True)
    total_ms = Column(Float, nullable=True)
    mean_ms = Column(Float, nullable=True)
    rows = Column(Float, nullable=True)
    query = Column(String(300), nullable=True)           # masked text (engine.mask)
    delta_calls = Column(Float, nullable=False, default=0)
    delta_ms = Column(Float, nullable=False, default=0)


class DbHealthPlan(Base):
    """Saved query plan snapshot (DBA Dash style) for later comparison."""
    __tablename__ = "grc_db_health_plans"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False, index=True)
    query_id = Column(String(100), nullable=True)
    label = Column(String(200), nullable=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    plan = Column(JSON, nullable=False)                   # explain.plan_for result (raw dropped when > 200 KB)
