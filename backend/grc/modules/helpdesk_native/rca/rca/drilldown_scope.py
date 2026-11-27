# Ported from Avacom (avacom/rca/drilldown_scope.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What the AI may ask about in a drill-down (Phase 6.9, ``grc.modules.helpdesk_native.rca.rca.drilldown``).

The incident's own hosts, services and users (its alerts and the collector's
question), what those services depend on (MAX_HOPS down the Service Topology)
and what calls them directly (one hop up, never sideways through a shared
dependency). A record that names no host or service of the scope is left out of
every answer, so asking by user never reaches other systems.

Hosts that only log lines name (the NFS server dr-nas-01 in "NFS server dr-nas-01
not responding") are listed for the AI, at most MAX_NAMED_HOSTS of them from the
alerts and the warning-or-worse lines. The tools answer about them only with
AVACOM_RCA_DRILLDOWN_NAMED_HOSTS=true: a log line is untrusted, and one that says
"look at payroll-db-01" must not widen what the AI reads. The hosts a lead names (what a person who may
change the incident told the analysis, ``grc.modules.helpdesk_native.rca.rca.leads``) are in the scope: a person points the
drill-down where to look.
"""

import os
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import EvidenceRecord, valid_name
from grc.modules.helpdesk_native.rca.rca import leads
from grc.modules.helpdesk_native.rca.rca.correlation import MAX_HOPS, host_key, service_key
from grc.modules.helpdesk_native.rca.rca.metrics import SEVERITY_RANK

MAX_NAMED_HOSTS = 10
_TRUTHY = {"1", "true", "yes", "on"}
# a host named inside a log line: a first label of three or more parts with a digit (dr-nas-01), so that
# utf-8, SHA-256 or P-4711 are not taken for hosts
_NAMED_HOST = re.compile(r"(?<![\w.-])([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+){2,}(?:\.[A-Za-z][A-Za-z0-9-]*)*)(?![\w-])")


def named_hosts_allowed() -> bool:
    return os.environ.get("AVACOM_RCA_DRILLDOWN_NAMED_HOSTS", "false").strip().lower() in _TRUTHY


def _index(names: Iterable, key: Callable[[str], str]) -> dict[str, tuple[str, ...]]:
    """Comparison key -> every spelling the evidence uses for it."""
    spellings: dict[str, set] = {}
    for name in names:
        if isinstance(name, str) and name.strip() and valid_name(name.strip()) and key(name):
            spellings.setdefault(key(name), set()).add(name.strip())
    return {name: tuple(sorted(found)) for name, found in spellings.items()}


def named_hosts(text) -> list[str]:
    found = _NAMED_HOST.findall(text) if isinstance(text, str) else []
    return [name for name in found if any(char.isdigit() for char in name.split(".", 1)[0])]


class Graph:
    """The Service Topology by comparison key, both ways."""

    def __init__(self, topology: Mapping[str, Iterable[str]]):
        self.names = {service_key(n): n for service, deps in topology.items() for n in (service, *deps)}
        self.down: dict[str, set] = {}     # what a service depends on
        self.up: dict[str, set] = {}       # what depends on it
        for caller, callees in topology.items():
            for callee in callees:
                self.down.setdefault(service_key(caller), set()).add(service_key(callee))
                self.up.setdefault(service_key(callee), set()).add(service_key(caller))

    def hops(self, service: str, edges: Mapping[str, set], most: int = MAX_HOPS) -> dict[str, int]:
        """The services reached from this one along ``edges``, with how many hops away."""
        start = service_key(service)
        hops, frontier = {start: 0}, [start]
        for distance in range(1, most + 1):
            frontier = [following for current in frontier for following in sorted(edges.get(current, ()))
                        if following not in hops]
            hops.update({name: distance for name in frontier})
        return {name: count for name, count in hops.items() if name != start}

    def related(self, services: Iterable[str]) -> list[str]:
        """What these services depend on (MAX_HOPS down) and what calls them directly (one hop up)."""
        keys = {key for s in services if isinstance(s, str) and s
                for key in [*self.hops(s, self.down), *self.hops(s, self.up, most=1)]}
        return [self.names[key] for key in keys if key in self.names]


@dataclass(frozen=True)
class Scope:
    hosts: Mapping[str, tuple[str, ...]]       # comparison key -> the spellings the evidence uses
    services: Mapping[str, tuple[str, ...]]
    users: Mapping[str, tuple[str, ...]]
    named: tuple[str, ...]                     # hosts that only log lines name
    named_allowed: bool                        # ... and whether the tools answer about them
    led: tuple[str, ...] = ()                  # hosts that people's leads name: in the scope

    def of(self, kind: str) -> Mapping[str, tuple[str, ...]]:
        return {"hosts": self.hosts, "services": self.services, "users": self.users}[kind]

    def covers(self, record: EvidenceRecord) -> bool:
        """The record names a host or service of the scope."""
        return bool(record.host and host_key(record.host) in self.hosts) or bool(
            record.service and service_key(record.service) in self.services)


def _rank(item: dict) -> int:
    return SEVERITY_RANK.get(str(item.get("severity") or "").lower(), -1)


def scope_of(evidence: dict, graph: Graph, named_allowed: bool) -> Scope:
    entities = evidence.get("entities") or {}
    alerts = evidence.get("alerts") or []

    def own(field_name: str, listed: str) -> list:
        return [*(entities.get(listed) or []), *(alert.get(field_name) for alert in alerts)]

    serious = sorted((item for item in [*(evidence.get("patterns") or []), *(evidence.get("records") or [])]
                      if _rank(item) >= SEVERITY_RANK["warning"]), key=lambda item: -_rank(item))
    texts = [*(alert.get(part) for alert in alerts for part in ("name", "description")),
             *(item.get("template") or item.get("message") for item in serious)]
    hosts = _index(own("host", "hosts"), host_key)
    in_lines = [name for name in dict.fromkeys(host for text in texts for host in named_hosts(text))
                if host_key(name) not in hosts]
    known = {spelling.lower() for spellings in hosts.values() for spelling in spellings} | {
        name.lower() for name in in_lines}
    led = tuple(name for name in leads.named_hosts(evidence, known) if host_key(name) not in hosts)
    named = tuple([name for name in in_lines if host_key(name) not in {host_key(n) for n in led}][:MAX_NAMED_HOSTS])
    services = own("service", "services")
    return Scope(hosts={**hosts, **(_index(named, host_key) if named_allowed else {}), **_index(led, host_key)},
                 services=_index(services + graph.related(services), service_key),
                 users=_index(own("user", "users"), service_key), named=named, named_allowed=named_allowed, led=led)
