# Ported from Avacom (avacom/rca/fault_map/__init__.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The fault map of an incident: a picture of the system it hit, with the part at fault.

Built on read, nothing stored: from the incident's latest finished RCA (its report and evidence), its
alerts, the Service Topology around it (the blast radius) and what the topology says about each service.

Three levels, top to bottom:
- the system: the nearest business service hit, else the incident service the others are beneath, else
  the incident;
- modules: Network, Database, Compute, Storage, Application, Security, External (``signals``);
- components: the hosts, devices and services, each with its state, its fault and its alerts. Edges between
  them follow the topology's dependencies.

The root cause is the component the RCA names (``reading``): a host or device in its ``component``, else in
the probable cause's statement, else the one its citations are most about. A service it names stands for
that service's host the citations are most about. A host only the evidence's words name (the NFS server a
database's log line blames) is added to the map. Its fault is read first from what the probable cause
rests on (``signals``), and the panel that opens on it (``brief``) says what, why, the cause and the fix.

States: root_cause; affected (it raised alerts, the probable cause cites it as a symptom, it is one of the
incident's services, or a hypothesis about it is still open or confirmed); ruled_out (a hypothesis about it
was ruled out and nothing else involves it); uninvolved (a service one hop away in the topology). A low
confidence makes the root "suspected". Without an RCA the map shows the affected parts only.
"""

from grc.modules.helpdesk_native.rca.rca.fault_map.answer import FaultMap
from grc.modules.helpdesk_native.rca.rca.fault_map.build import ServiceInfo, Surroundings, build_fault_map, surroundings

__all__ = ["FaultMap", "ServiceInfo", "Surroundings", "build_fault_map", "surroundings"]
