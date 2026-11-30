"""The CMDB as the RCA's fault map reads Avacom's service topology and blast radius.

Nodes are the tenant's CIs outside non-production environments; a CI depends on the CI its relationships
point to; business services group their CIs. ``blast_radius`` gives what the fault map uses: the ticket's
own CIs, the CIs one hop up and down, and the nearest business service hit.
"""
import dataclasses
from types import SimpleNamespace
from typing import Iterable

from grc.models import HDBusinessService, HDCIRelationship, HDConfigurationItem
from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.rca.correlation import NON_PRODUCTION, service_key


@dataclasses.dataclass(frozen=True)
class Graph:
    services: dict[int, tuple[str, str, str | None]]  # CI id -> (name, display name, address)
    calls: dict[int, frozenset[int]]                   # CI id -> the CIs it depends on
    called_by: dict[int, frozenset[int]]
    applications: dict[str, tuple[str, frozenset[int]]]  # business service id -> (name, its CIs)

    def name(self, service_id: int) -> str:
        return self.services[service_id][0]


def _grouped(pairs: Iterable[tuple]) -> dict:
    grouped: dict = {}
    for key, value in pairs:
        grouped.setdefault(key, set()).add(value)
    return {key: frozenset(values) for key, values in grouped.items()}


def load_graph(tenant_id, session=None) -> Graph:
    with existed_or_new_session(session) as session:
        cis = [ci for ci in session.query(HDConfigurationItem).filter(HDConfigurationItem.tenant_id == tenant_id)
               if (ci.environment or "").lower() not in NON_PRODUCTION]
        services = {ci.id: (ci.name, ci.name, None) for ci in cis}
        pairs = [(r.source_ci_id, r.target_ci_id) for r in session.query(HDCIRelationship).filter(
            HDCIRelationship.source_ci_id.in_(list(services)))] if services else []
        names = dict(session.query(HDBusinessService.id, HDBusinessService.name)
                     .filter(HDBusinessService.tenant_id == tenant_id))
    pairs = [(a, b) for a, b in pairs if a in services and b in services and a != b]
    members = _grouped((str(ci.business_service_id), ci.id) for ci in cis if ci.business_service_id in names)
    return Graph(services=services, calls=_grouped(pairs), called_by=_grouped((b, a) for a, b in pairs),
                 applications={key: (names[int(key)], ids) for key, ids in members.items()})


def _hit(graph: Graph, service_id: int, hops: int) -> SimpleNamespace:
    name = graph.name(service_id)
    return SimpleNamespace(id=service_id, service=name, name=name, hops=hops, path=[name])


def blast_radius(graph: Graph, services: Iterable[str], hosts: Iterable[str] = ()) -> SimpleNamespace:
    wanted = {service_key(n) for n in [*services, *hosts] if n}
    start = {sid for sid, (name, _, _) in graph.services.items() if service_key(name) in wanted}
    up = {o for s in start for o in graph.called_by.get(s, ())} - start
    down = {o for s in start for o in graph.calls.get(s, ())} - start
    business = sorted((name for name, members in graph.applications.values() if members & start))
    return SimpleNamespace(
        topology=bool(graph.services), incident_services=[_hit(graph, s, 0) for s in sorted(start)],
        upstream=SimpleNamespace(services=[_hit(graph, s, 1) for s in sorted(up)]),
        downstream=SimpleNamespace(services=[_hit(graph, s, 1) for s in sorted(down)]),
        business_services=[SimpleNamespace(name=name) for name in business])


BlastRadius = SimpleNamespace  # the shape blast_radius returns
