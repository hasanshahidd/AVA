"""Network config backup & compliance (grc/modules/netcfg) and per-device SNMP state read by the netmon poller
(vendor driver, CPU / memory, VLANs, STP, route next hops, wireless).

New tables only: created per tenant by Base.metadata.create_all on engine init.
"""
from ._00_base import (JSON, Base, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                       UniqueConstraint, datetime)


class NetConfigDevice(Base):
    """One network device whose running config is backed up: the SSH login used and the last attempt."""
    __tablename__ = "grc_net_cfg_devices"
    __table_args__ = (UniqueConstraint("tenant_id", "asset_id", name="uq_net_cfg_device_asset"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False, index=True)
    connection_id = Column(Integer, nullable=True)                     # the SSH login (netdev_ssh / linux_ssh)
    driver = Column(String(30), nullable=True)
    last_attempt_at = Column(DateTime, nullable=True)
    last_ok_at = Column(DateTime, nullable=True)
    last_error = Column(String(500), nullable=True)
    last_change_at = Column(DateTime, nullable=True)


class NetConfigVersion(Base):
    """One distinct running config (secrets masked). A new row only when the normalised content hash changes."""
    __tablename__ = "grc_net_cfg_versions"
    __table_args__ = (Index("ix_net_cfg_versions_asset", "tenant_id", "asset_id", "id"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, nullable=False)
    driver = Column(String(30), nullable=True)
    captured_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    content = Column(Text, nullable=False)                             # masked; never a clear-text secret
    sha256 = Column(String(64), nullable=False)                        # of the normalised content
    lines = Column(Integer, nullable=False, default=0)
    added = Column(Integer, nullable=True)                             # lines vs the previous version
    removed = Column(Integer, nullable=True)
    change = Column(String(20), nullable=False, default="baseline")    # baseline | approved | pending_approval | unapproved
    ticket = Column(String(60), nullable=True)                         # Help Desk change that covers it
    alarm_id = Column(Integer, nullable=True)
    compliance = Column(JSON, nullable=False, default=list)            # [{rule, status: pass|fail}]
    score = Column(Float, nullable=True)                               # % of applicable rules passed
    trigger = Column(String(20), nullable=True)                        # schedule | manual


class NetDeviceState(Base):
    """Latest SNMP state of one polled device beyond its interfaces (one row per SNMP login)."""
    __tablename__ = "grc_net_device_state"
    __table_args__ = (UniqueConstraint("tenant_id", "connection_id", name="uq_net_device_state_conn"),)

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    connection_id = Column(Integer, nullable=False)
    asset_id = Column(Integer, nullable=True, index=True)
    driver = Column(String(30), nullable=True)
    sys_object_id = Column(String(200), nullable=True)
    sys_descr = Column(String(500), nullable=True)
    cpu_pct = Column(Float, nullable=True)
    mem_pct = Column(Float, nullable=True)
    vlans = Column(JSON, nullable=False, default=list)                 # [{id, name}]
    port_vlans = Column(JSON, nullable=False, default=dict)            # {if_name: [vlan ids]}
    stp = Column(JSON, nullable=False, default=dict)                   # {bridge, root, is_root, root_port, upstream, blocked}
    routes = Column(JSON, nullable=False, default=list)                # [{next_hop, if_name}] distinct next hops
    wireless = Column(JSON, nullable=False, default=dict)              # {role, clients, aps: [{name, up, clients, ip}]}
    polled_at = Column(DateTime, nullable=True)
    topology_at = Column(DateTime, nullable=True)                      # VLAN / STP / routes are read hourly
    note = Column(Text, nullable=True)
