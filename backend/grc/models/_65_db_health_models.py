"""Database health check runs (read-only checks against saved database logins).

New table only: created per tenant by Base.metadata.create_all on engine init.
Per-connection settings (schedule, thresholds, enabled) live in
IntegrationConnection.provider_config["db_health"], so no settings table.
"""
from ._00_base import JSON, Base, Column, DateTime, ForeignKey, Integer, String, Text, datetime


class DbHealthRun(Base):
    __tablename__ = "grc_db_health_runs"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False, index=True)       # IntegrationConnection.id
    asset_id = Column(Integer, nullable=True, index=True)             # ITAsset matched by host, if any
    engine = Column(String(30), nullable=False)                       # postgres_sql | ...
    status = Column(String(10), nullable=False)                       # worst check: ok | warn | crit | error
    results = Column(JSON, nullable=False, default=list)              # one dict per check
    summary = Column(JSON, nullable=False, default=dict)              # counts per status
    error = Column(Text, nullable=True)                               # connect failure
    trigger = Column(String(20), nullable=False, default="schedule")  # schedule | manual
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    finished_at = Column(DateTime, nullable=True)
