"""Enterprise network monitoring (grc/modules/netsvc): remote sites served by a branch collector agent, and
business services with an availability SLA computed from network alarms.

New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from ._00_base import JSON, Base, Column, DateTime, Float, ForeignKey, Integer, String, Text, datetime


class NetSite(Base):
    """A site / zone. When it has a collector agent, that agent polls its devices and receives their traps,
    syslog and flows locally, and forwards the results; the central poller skips those devices."""
    __tablename__ = "grc_net_sites"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    collector_agent_id = Column(Integer, nullable=True, index=True)    # grc_compliance_agents.id; NULL = central
    subnets = Column(JSON, nullable=False, default=list)               # ["10.20.0.0/16", ...]: devices inside belong here
    asset_ids = Column(JSON, nullable=False, default=list)             # devices assigned explicitly
    last_ingest_at = Column(DateTime, nullable=True)
    last_ingest = Column(JSON, nullable=False, default=dict)           # counts of the last batch
    created_by = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class NetService(Base):
    """A business service = the assets it needs (all of them: one down = the service is down) and an SLA target."""
    __tablename__ = "grc_net_services"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    asset_ids = Column(JSON, nullable=False, default=list)
    sla_target = Column(Float, nullable=False, default=99.9)           # % over 30 days
    hd_business_service_id = Column(Integer, nullable=True)            # Help Desk service catalogue (grc_hd_business_service)
    created_by = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
