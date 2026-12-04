"""DB & Device Health operations: settings templates and SLOs.

New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from ._00_base import JSON, Base, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, datetime


class DbHealthTemplate(Base):
    """Reusable health settings (schedule, thresholds, notify, calculated) for one engine."""
    __tablename__ = "grc_db_health_templates"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_db_health_template_name"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    engine = Column(String(30), nullable=False)                       # integration_type it applies to
    settings = Column(JSON, nullable=False, default=dict)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DbHealthSlo(Base):
    """Availability / latency objective for one monitored connection, computed from stored runs."""
    __tablename__ = "grc_db_health_slos"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False, index=True)       # IntegrationConnection.id
    name = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False)                         # availability | latency
    check_key = Column(String(80), nullable=True)                     # latency: e.g. response_time
    target_pct = Column(Float, nullable=False, default=99.9)
    threshold = Column(Float, nullable=True)                          # latency: good when value <= threshold
    window_days = Column(Integer, nullable=False, default=30)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
