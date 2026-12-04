"""Network monitoring (grc/modules/netmon): interface traffic samples, alarms, trap / syslog events,
maintenance windows and per-tenant settings.

New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from sqlalchemy import BigInteger

from ._00_base import (JSON, Base, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                       UniqueConstraint, datetime)


class NetIfSample(Base):
    """One poll of one interface: raw counters (for the next delta) plus the rates computed from the last poll."""
    __tablename__ = "grc_net_if_samples"
    __table_args__ = (Index("ix_net_if_samples_conn_if_ts", "connection_id", "if_index", "ts"),)

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False)                    # the SNMP login polled
    asset_id = Column(Integer, nullable=True, index=True)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    if_index = Column(Integer, nullable=False)
    if_name = Column(String(120), nullable=True)
    if_alias = Column(String(200), nullable=True)
    admin_up = Column(Boolean, nullable=True)
    oper_up = Column(Boolean, nullable=True)
    speed_bps = Column(Float, nullable=True)
    hc = Column(Boolean, nullable=False, default=True)                 # 64-bit counters (False: 32-bit, wraps)
    uptime = Column(Float, nullable=True)                              # device uptime s: a drop = reboot, deltas invalid
    in_octets = Column(Float, nullable=True)
    out_octets = Column(Float, nullable=True)
    in_pkts = Column(Float, nullable=True)
    out_pkts = Column(Float, nullable=True)
    in_errors = Column(Float, nullable=True)
    out_errors = Column(Float, nullable=True)
    in_bps = Column(Float, nullable=True)                              # rates since the previous sample
    out_bps = Column(Float, nullable=True)
    in_util = Column(Float, nullable=True)                             # % of speed
    out_util = Column(Float, nullable=True)
    err_pct = Column(Float, nullable=True)                             # errors as % of packets, both directions


class NetAlarm(Base):
    """One problem, deduplicated by `key` while it is not resolved. Lifecycle: open -> acknowledged -> resolved."""
    __tablename__ = "grc_net_alarms"
    __table_args__ = (Index("ix_net_alarms_tenant_state", "tenant_id", "state"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    key = Column(String(200), nullable=False, index=True)              # e.g. down:a12, link:a12:Gi1/0/3
    kind = Column(String(30), nullable=False)                          # unreachable | link_down | utilization | errors | trap | syslog | restart
    source = Column(String(20), nullable=False)                        # poll | trap | syslog
    severity = Column(String(10), nullable=False)                      # critical | major | minor | warning
    state = Column(String(15), nullable=False, default="open")         # open | acknowledged | resolved
    title = Column(String(300), nullable=False)
    detail = Column(JSON, nullable=False, default=dict)
    asset_id = Column(Integer, nullable=True, index=True)
    connection_id = Column(Integer, nullable=True)
    if_name = Column(String(120), nullable=True)
    first_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    count = Column(Integer, nullable=False, default=1)                 # occurrences (re-raised / flapping)
    root_cause_id = Column(Integer, nullable=True, index=True)         # set: a symptom of that alarm, not notified
    in_maintenance = Column(Boolean, nullable=False, default=False)    # raised inside a maintenance window: not notified
    notified_at = Column(DateTime, nullable=True)
    acked_by = Column(String(200), nullable=True)
    acked_at = Column(DateTime, nullable=True)
    assignee_id = Column(Integer, nullable=True)
    assignee_name = Column(String(200), nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(String(200), nullable=True)                   # a user, or "auto" when the condition cleared
    ticket = Column(String(60), nullable=True)                         # Help Desk ticket name
    comments = Column(JSON, nullable=False, default=list)              # [{at, by, text}]


class NetEvent(Base):
    """A received SNMP trap or syslog message (kept for a short window; alarms carry what matters)."""
    __tablename__ = "grc_net_events"

    id = Column(BigInteger, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    kind = Column(String(10), nullable=False)                          # trap | syslog
    source_ip = Column(String(64), nullable=False)
    asset_id = Column(Integer, nullable=True, index=True)
    severity = Column(String(10), nullable=False)                      # critical | major | minor | warning | info
    name = Column(String(200), nullable=True)                          # trap name / syslog tag
    message = Column(Text, nullable=True)
    raw = Column(JSON, nullable=False, default=dict)
    alarm_id = Column(Integer, nullable=True)


class NetMaintenance(Base):
    """A planned window: alarms of the devices in scope are still recorded but nobody is notified."""
    __tablename__ = "grc_net_maintenance"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    reason = Column(Text, nullable=True)
    asset_ids = Column(JSON, nullable=False, default=list)             # [] = the whole network
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    created_by = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    ended_early_at = Column(DateTime, nullable=True)


class NetMonSettings(Base):
    """Per-tenant settings: thresholds and notification channels (webhook URLs are secrets: masked on read)."""
    __tablename__ = "grc_net_settings"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_net_settings_tenant"),)

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False)
    data = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_by = Column(String(200), nullable=True)
