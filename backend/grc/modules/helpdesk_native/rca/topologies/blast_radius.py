# Ported from Avacom (avacom/topologies/blast_radius.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""An incident's blast radius over the Service Topology.

The walk starts at the incident's services: its affected services, its alerts'
services, and its alerts' hosts when a service in the topology has that name
or IP address. From them it goes two ways:
- **Upstream**: the services that depend on them, transitively. They are
  what the incident can reach: the impact.
- **Downstream**: the services they depend on, transitively. A cause may sit
  there.

Each service found has its hop distance from the nearest incident service,
and one shortest path from that incident service. Business services are the
topology's applications: one is hit when any of its services is an incident
service (0 hops) or upstream of one, and it names the nearest such service.

The walk is breadth first and visits each service once, so cycles end. It
stops after ``max_hops`` hops, and says so when there is more beyond. Counts
and business services cover everything within those hops; each direction
lists at most ``max_services`` services, the nearest. Services in
NON_PRODUCTION environments are left out, as the RCA leaves them out. A
service pulled by two providers is two services: both are listed, with their
ids.
"""

import dataclasses
import os
from typing import Iterable, Literal

from pydantic import BaseModel
from sqlalchemy import func, or_
from grc.modules.helpdesk_native.rca.compat.sql import select

from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.models import (
    TopologyApplication,
    TopologyService,
    TopologyServiceApplication,
    TopologyServiceDependency,
)
from grc.modules.helpdesk_native.rca.rca.correlation import NON_PRODUCTION, service_key

DEFAULT_MAX_HOPS = 6
DEFAULT_MAX_SERVICES = 500
HOPS_RANGE = (1, 20)
SERVICES_RANGE = (1, 5000)


def _setting(name: str, default: int, bounds: tuple[int, int]) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return min(max(value, bounds[0]), bounds[1])


def max_hops() -> int:
    return _setting("AVACOM_BLAST_RADIUS_MAX_HOPS", DEFAULT_MAX_HOPS, HOPS_RANGE)


def max_services() -> int:
    return _setting("AVACOM_BLAST_RADIUS_MAX_SERVICES", DEFAULT_MAX_SERVICES, SERVICES_RANGE)


# --- the answer -------------------------------------------------------------------------------
class ServiceHit(BaseModel):
    id: int
    service: str
    name: str                          # its display name
    hops: int                          # 0 for the incident's own services
    path: list[str]                    # service names, from the incident's service to this one


class BusinessServiceHit(BaseModel):
    id: str
    name: str
    hops: int                          # to the nearest of its services that is hit
    through: str                       # that service
    path: list[str]
    services_hit: int                  # how many of its services are hit
    services: int                      # how many it has


class Direction(BaseModel):
    count: int                         # every service found within max_hops
    services: list[ServiceHit]         # the nearest max_services of them
    stopped_at: Literal["hops"] | None = None  # "hops" when there is more beyond max_hops


class BlastRadius(BaseModel):
    topology: bool                     # whether the tenant has a production topology at all
    incident_services: list[ServiceHit]
    unmatched: list[str]               # the incident's service names the topology does not have
    upstream: Direction                # who depends on the incident's services: the impact
    downstream: Direction              # what they depend on: possible causes
    business_services: list[BusinessServiceHit]
    max_hops: int
    max_services: int


# --- the topology ------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class Graph:
    services: dict[int, tuple[str, str, str | None]]  # id -> (service, display name, IP address)
    calls: dict[int, frozenset[int]]                   # id -> the services it depends on
    called_by: dict[int, frozenset[int]]               # id -> the services that depend on it
    applications: dict[str, tuple[str, frozenset[int]]]  # id -> (name, its services)

    def name(self, service_id: int) -> str:
        return self.services[service_id][0]


def _grouped(pairs: Iterable[tuple]) -> dict:
    grouped: dict = {}
    for key, value in pairs:
        grouped.setdefault(key, set()).add(value)
    return {key: frozenset(values) for key, values in grouped.items()}


def load_graph(tenant_id: str, session=None) -> Graph:
    """The tenant's production services, their dependencies and the applications they are in."""
    production = or_(TopologyService.environment.is_(None),
                     func.lower(TopologyService.environment).not_in(NON_PRODUCTION))
    with existed_or_new_session(session) as session:
        rows = session.exec(select(TopologyService.id, TopologyService.service, TopologyService.display_name,
                                   TopologyService.ip_address)
                            .where(TopologyService.tenant_id == tenant_id, production)).all()
        services = {row[0]: (row[1], row[2] or row[1], row[3]) for row in rows}
        pairs = session.exec(
            select(TopologyServiceDependency.service_id, TopologyServiceDependency.depends_on_service_id)
            .join(TopologyService, TopologyService.id == TopologyServiceDependency.service_id)
            .where(TopologyService.tenant_id == tenant_id)).all()
        members = session.exec(
            select(TopologyApplication.id, TopologyApplication.name, TopologyServiceApplication.service_id)
            .join(TopologyServiceApplication, TopologyServiceApplication.application_id == TopologyApplication.id)
            .where(TopologyApplication.tenant_id == tenant_id)).all()
    pairs = [(caller, callee) for caller, callee in pairs if caller in services and callee in services
             and caller != callee]
    names = {str(app_id): name for app_id, name, _ in members}
    in_app = _grouped((str(app_id), service_id) for app_id, _, service_id in members if service_id in services)
    return Graph(services=services, calls=_grouped(pairs), called_by=_grouped((b, a) for a, b in pairs),
                 applications={app_id: (names[app_id], ids) for app_id, ids in in_app.items()})


def find_services(graph: Graph, services: Iterable[str], hosts: Iterable[str]) -> tuple[set[int], list[str]]:
    """The topology's services the incident names, and the service names it does not have.

    A service name matches a service's name or display name; a host matches a service's name or
    IP address (a host that matches nothing is not reported: most hosts are not services)."""
    by_name: dict[str, set[int]] = {}
    by_address: dict[str, set[int]] = {}
    for service_id, (service, display, address) in graph.services.items():
        for key in {service_key(service), service_key(display)}:
            by_name.setdefault(key, set()).add(service_id)
        if address:
            by_address.setdefault(service_key(address), set()).add(service_id)
    found, unmatched = set(), []
    for name in dict.fromkeys(services):
        matched = by_name.get(service_key(name))
        if matched:
            found |= matched
        else:
            unmatched.append(name)
    for host in dict.fromkeys(hosts):
        found |= by_name.get(service_key(host), set()) | by_address.get(service_key(host), set())
    return found, unmatched


def walk(edges: dict[int, frozenset[int]], start: set[int], hops: int,
         order) -> tuple[dict[int, tuple[int, int]], Literal["hops"] | None]:
    """Breadth first from ``start``: each service reached, nearest first, with its hops and the service it
    was reached from; and "hops" when there is more beyond ``hops``."""
    reached: dict[int, tuple[int, int]] = {}
    seen, frontier = set(start), sorted(start, key=order)
    for hop in range(1, hops + 1):
        following = []
        for current in frontier:
            for other in sorted(edges.get(current, ()), key=order):
                if other not in seen:
                    seen.add(other)
                    reached[other] = (hop, current)
                    following.append(other)
        frontier = following
        if not frontier:
            return reached, None
    beyond = any(other not in seen for current in frontier for other in edges.get(current, ()))
    return reached, "hops" if beyond else None


def _path(graph: Graph, reached: dict[int, tuple[int, int]], service_id: int) -> list[str]:
    path = [service_id]
    while path[-1] in reached:
        path.append(reached[path[-1]][1])
    return [graph.name(step) for step in reversed(path)]


def _hit(graph: Graph, reached: dict, service_id: int) -> ServiceHit:
    service, display, _ = graph.services[service_id]
    return ServiceHit(id=service_id, service=service, name=display, hops=reached[service_id][0] if service_id in
                      reached else 0, path=_path(graph, reached, service_id))


def _direction(graph: Graph, reached: dict, stopped_at: Literal["hops"] | None, limit: int) -> Direction:
    nearest = list(reached)[:limit]  # breadth first: the nearest come first
    hits = sorted((_hit(graph, reached, service_id) for service_id in nearest),
                  key=lambda h: (h.hops, h.service, h.id))
    return Direction(count=len(reached), services=hits, stopped_at=stopped_at)


def _business_services(graph: Graph, start: set[int], upstream: dict) -> list[BusinessServiceHit]:
    hops = {service_id: 0 for service_id in start} | {service_id: hop for service_id, (hop, _) in upstream.items()}
    found = []
    for app_id, (name, members) in graph.applications.items():
        hit = [service_id for service_id in members if service_id in hops]
        if not hit:
            continue
        nearest = min(hit, key=lambda service_id: (hops[service_id], graph.name(service_id), service_id))
        found.append(BusinessServiceHit(id=app_id, name=name, hops=hops[nearest], through=graph.name(nearest),
                                        path=_path(graph, upstream, nearest), services_hit=len(hit),
                                        services=len(members)))
    return sorted(found, key=lambda b: (b.hops, b.name, b.id))


def blast_radius(graph: Graph, services: Iterable[str], hosts: Iterable[str] = (), hops: int | None = None,
                 limit: int | None = None) -> BlastRadius:
    hops, limit = hops or max_hops(), limit or max_services()
    start, unmatched = find_services(graph, services, hosts)
    def order(service_id: int) -> tuple[str, int]:
        return graph.name(service_id), service_id

    upstream, up_stopped = walk(graph.called_by, start, hops, order)
    downstream, down_stopped = walk(graph.calls, start, hops, order)
    own = sorted((_hit(graph, {}, service_id) for service_id in start), key=lambda h: (h.service, h.id))
    return BlastRadius(topology=bool(graph.services), incident_services=own, unmatched=unmatched,
                       upstream=_direction(graph, upstream, up_stopped, limit),
                       downstream=_direction(graph, downstream, down_stopped, limit),
                       business_services=_business_services(graph, start, upstream), max_hops=hops,
                       max_services=limit)
