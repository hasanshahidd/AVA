# Ported from Avacom (avacom/rca/fault_map/answer.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What GET /incidents/{id}/fault-map answers (``grc.modules.helpdesk_native.rca.rca.fault_map``)."""

from typing import Literal

from pydantic import BaseModel

from grc.modules.helpdesk_native.rca.rca.fault_map.signals import FaultKind, ModuleName

State = Literal["root_cause", "affected", "ruled_out", "uninvolved"]
STATES: tuple[State, ...] = ("root_cause", "affected", "ruled_out", "uninvolved")
# root_cause: the RCA names a component; no_fault and undetermined: it says there is none or it cannot tell;
# unplaced: it names a cause the map could not put on a component; not_analyzed: there is no RCA yet
Outcome = Literal["root_cause", "no_fault", "undetermined", "unplaced", "not_analyzed"]
Confidence = Literal["high", "medium", "low"]


class MapAlert(BaseModel):
    id: str | None = None           # its id in the analysis (A..), when the analysis saw it
    fingerprint: str | None = None
    name: str
    severity: str | None = None
    status: str | None = None


class MapFault(BaseModel):
    kind: FaultKind
    name: str                       # the kind in words: "Threshold exceeded"
    label: str                      # what shows it: "cpu.utilization_pct 97% > 90%"
    evidence: list[str]             # the ids it was read from


class Verdict(BaseModel):
    hypothesis: str                 # H1...
    status: str                     # confirmed, likely or ruled_out
    statement: str
    evidence_for: list[str]
    evidence_against: list[str]


class SeriesBrief(BaseModel):
    id: str
    metric: str
    unit: str | None = None
    trend: list[float]
    threshold: float | None = None
    max: float | None = None
    crossed_at: str | None = None
    label: str


class Component(BaseModel):
    id: str                         # "host:wan-rtr-south-01" or "service:atm-switch"
    name: str
    kind: Literal["host", "service"]
    service: str | None = None      # the service a host runs
    module: ModuleName
    placed_by: Literal["topology", "tool", "category", "name"]
    state: State
    reason: str                     # why it is in that state, in words
    fault: MapFault | None = None
    alerts: list[MapAlert]          # the first MAX_ALERTS_SHOWN
    alerts_count: int
    evidence: list[str]             # the evidence about it that the RCA cites
    verdicts: list[Verdict]         # the hypotheses about it
    series: SeriesBrief | None = None  # its series that moved most


class Module(BaseModel):
    name: ModuleName
    state: State                    # its worst component's
    components: list[Component]


class Edge(BaseModel):
    source: str                     # the component that depends on the target
    target: str
    kind: Literal["depends_on", "named_in_evidence"]


class System(BaseModel):
    name: str
    kind: Literal["business_service", "service", "incident"]


class BriefEvidence(BaseModel):
    id: str
    kind: Literal["alert", "pattern", "record", "metric"]
    title: str
    host: str | None = None


class BriefFix(BaseModel):
    action: str
    kind: str
    risk: str
    host: str


class Owner(BaseModel):
    team: str
    reason: str


class Brief(BaseModel):
    component: str                  # the root's id
    what: str
    why: list[str]                  # the cause chain, from the cause to the symptoms
    cause: str
    hypothesis: str | None = None
    confidence: Confidence
    claimed_confidence: str | None = None
    reason: str                     # the AI's reason for its confidence
    held_back: list[str]            # why code graded it no higher
    evidence: list[BriefEvidence]
    fix: list[BriefFix]
    fix_steps: int                  # how many steps the fix has in all
    owner: Owner


class FaultMap(BaseModel):
    analysis_id: str | None = None
    outcome: Outcome
    topology: bool                  # whether the tenant has a production topology at all
    system: System
    modules: list[Module]
    edges: list[Edge]
    root: str | None = None         # the root's component id
    confidence: Confidence | None = None
    suspected: bool = False         # low confidence: the root is a suspect
    hidden_components: int = 0      # parts left off the map past MAX_COMPONENTS, the least involved first
    brief: Brief | None = None
