"""CI impact analysis across the CMDB dependency graph (Halo row 55, gap #7).

From one or more CIs, walk the typed relationship graph to everything that stops working when they do:

* an edge whose type reads "depends on / runs on / hosted on / installed on / part of / uses" points from the
  dependent CI to the one it relies on, so impact flows target -> source (shown with the inverse label, "Hosts");
* an edge whose type reads "contains / hosts / supports / serves / provides / feeds" points from the provider to
  what it carries, so impact flows source -> target (shown with its own label, "Contains");
* an edge type that says neither is not followed (an unknown relation is not a dependency);
* a reached CI that realises a business service (``business_service_id``) impacts that service ("Serves").

Every result carries the path that explains it (root -> label -> CI -> ... -> Serves -> service). The walk is
breadth-first, so each path is a shortest one; it is cycle-safe, capped at ``MAX_DEPTH`` hops and ``MAX_NODES``
CIs, and says ``truncated`` when a cap cut it short. Pure graph code plus tenant-scoped reads: no AI, no writes.
Retired CIs are neither reported nor walked through. The CMDB is Help Desk's own (grc_hd_ci*); inventory and
asset discovery are only read through the CI's synced ``attributes.ava`` mirror (cmdb_admin._inventory_derived).
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ...models import (
    HDBusinessService, HDCIRelationship, HDCIRelationshipType, HDConfigurationItem, HDTicket, HDTicketCI, get_db,
)
from . import cmdb_admin, team_scope, ticket_cis, tickets
from .common import require_settings_view, require_view, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

MAX_DEPTH = 6          # hops from the starting CIs
MAX_NODES = 200        # CIs reached (starting CIs included) before the walk stops
MAX_OPEN_INCIDENTS = 20
RETIRED = "retired"

UP, DOWN = "up", "down"
_UP_RE = re.compile(r"\b(depends? on|runs? on|runson|hosted on|installed on|part of|member of|uses|"
                    r"rel dep\w*|rel run\w*|rel installed)\b")
_DOWN_RE = re.compile(r"\b(contains|hosts|supports|serves|provides|feeds)\b")
SERVES = "Serves"
REVERSE_FALLBACK = "Supports"   # an up-edge type with no inverse name: the target supports the source

CRIT_ORDER = ("Critical", "High", "Medium", "Low", "Not set")
_TIERS = {"tier 1": "Critical", "tier 2": "High", "tier 3": "Medium", "tier 4": "Low",
          "1": "Critical", "2": "High", "3": "Medium", "4": "Low"}

Neighbours = Callable[[set], Dict[int, List[Tuple[int, str]]]]


# ─── pure ─────────────────────────────────────────────────────────────────────────────────────────────────────
def rel_direction(code: Optional[str], name: Optional[str]) -> Optional[str]:
    """UP (impact flows target -> source), DOWN (source -> target) or None (not a dependency). The forward name
    decides; the code ("REL-RUNSON") is the fallback."""
    for text in (name, code):
        t = " ".join((text or "").lower().replace("-", " ").replace("_", " ").split())
        if _UP_RE.search(t):
            return UP
        if _DOWN_RE.search(t):
            return DOWN
    return None


def criticality_label(raw: Optional[str]) -> str:
    """'Tier 1' / 'critical' / 'HIGH' -> 'Critical' / 'High'; anything else unrecognised keeps its words."""
    k = " ".join(str(raw or "").replace("_", " ").split()).lower()
    if not k:
        return "Not set"
    return _TIERS.get(k) or k.capitalize()


def rollup(values: Iterable[Optional[str]]) -> List[dict]:
    """[{criticality, count}] most critical first; labels outside the scale go after Low, before Not set."""
    counts = Counter(criticality_label(v) for v in values)
    rank = {c: i for i, c in enumerate(CRIT_ORDER)}
    keys = sorted(counts, key=lambda c: (rank.get(c, len(CRIT_ORDER) - 1.5), c))
    return [{"criticality": k, "count": counts[k]} for k in keys]


def walk(roots: Iterable[int], neighbours: Neighbours, max_depth: int = MAX_DEPTH,
         max_nodes: int = MAX_NODES) -> dict:
    """Breadth-first from ``roots``. ``neighbours(frontier)`` -> {ci: [(next ci, label), ...]}. Returns
    {"reached": {ci: (depth, parent, label)}, "truncated": bool}; roots have depth 0 and parent None. A CI is
    visited once (cycle-safe) at its smallest depth."""
    reached: Dict[int, Tuple[int, Optional[int], Optional[str]]] = {}
    for r in roots:
        if r not in reached:
            reached[r] = (0, None, None)
    truncated = len(reached) > max_nodes
    frontier, depth = set(reached), 0
    while frontier and not truncated:
        nxt = neighbours(frontier)
        new: set = set()
        for cur in sorted(frontier):
            for ci, label in nxt.get(cur, ()):
                if ci in reached:
                    continue
                if depth >= max_depth or len(reached) >= max_nodes:
                    truncated = True
                    break
                reached[ci] = (depth + 1, cur, label)
                new.add(ci)
            if truncated:
                break
        frontier, depth = new, depth + 1
    return {"reached": reached, "truncated": truncated}


def path_to(reached: dict, ci: int) -> List[Tuple[int, Optional[str]]]:
    """[(root, None), (ci, label), ...] down to ``ci``."""
    out = []
    while ci is not None:
        _, parent, label = reached[ci]
        out.append((ci, label))
        ci = parent
    return out[::-1]


# ─── tenant graph reads ───────────────────────────────────────────────────────────────────────────────────────
def _live_ci():
    return or_(HDConfigurationItem.status.is_(None), HDConfigurationItem.status != RETIRED)


def graph(db: Session, tid: int) -> Neighbours:
    """A memoised neighbours() over this tenant's directional relationship types; a neighbour must be a live CI
    of the tenant. Shared across walks (the calendar walks every change on one graph)."""
    types = db.query(HDCIRelationshipType).filter(HDCIRelationshipType.tenant_id == tid).all()
    up = {t.id: (t.inverse_name or REVERSE_FALLBACK) for t in types if rel_direction(t.code, t.name) == UP}
    down = {t.id: t.name for t in types if rel_direction(t.code, t.name) == DOWN}
    cache: Dict[int, List[Tuple[int, str]]] = {}

    def neighbours(ids: set) -> Dict[int, List[Tuple[int, str]]]:
        todo = [i for i in ids if i not in cache]
        for i in todo:
            cache[i] = []
        if todo and up:
            for s, t, rt in (db.query(HDCIRelationship.source_ci_id, HDCIRelationship.target_ci_id,
                                      HDCIRelationship.rel_type_id)
                             .join(HDConfigurationItem, HDCIRelationship.source_ci_id == HDConfigurationItem.id)
                             .filter(HDConfigurationItem.tenant_id == tid, _live_ci(),
                                     HDCIRelationship.target_ci_id.in_(todo),
                                     HDCIRelationship.rel_type_id.in_(list(up)))
                             .order_by(HDCIRelationship.id.asc()).all()):
                cache[t].append((s, up[rt]))
        if todo and down:
            for s, t, rt in (db.query(HDCIRelationship.source_ci_id, HDCIRelationship.target_ci_id,
                                      HDCIRelationship.rel_type_id)
                             .join(HDConfigurationItem, HDCIRelationship.target_ci_id == HDConfigurationItem.id)
                             .filter(HDConfigurationItem.tenant_id == tid, _live_ci(),
                                     HDCIRelationship.source_ci_id.in_(todo),
                                     HDCIRelationship.rel_type_id.in_(list(down)))
                             .order_by(HDCIRelationship.id.asc()).all()):
                cache[s].append((t, down[rt]))
        return {i: cache[i] for i in ids}

    return neighbours


def reach(db: Session, tid: int, ci_ids: Iterable[int], neighbours: Optional[Neighbours] = None) -> dict:
    """Just the walk, from the tenant's live CIs among ``ci_ids`` (others are ignored)."""
    ids = {i for i in ci_ids if i}
    roots = {i for (i,) in db.query(HDConfigurationItem.id).filter(
        HDConfigurationItem.tenant_id == tid, HDConfigurationItem.id.in_(ids), _live_ci()).all()} if ids else set()
    return walk(sorted(roots), neighbours or graph(db, tid))


def impact_keys(db: Session, tid: int, w: dict) -> set:
    """{"ci:<id>", "bs:<id>"} for everything a walk reached: the calendar's overlap keys."""
    ids = list(w["reached"])
    keys = {f"ci:{i}" for i in ids}
    if ids:
        keys |= {f"bs:{b}" for (b,) in db.query(HDConfigurationItem.business_service_id).filter(
            HDConfigurationItem.tenant_id == tid, HDConfigurationItem.id.in_(ids),
            HDConfigurationItem.business_service_id.isnot(None)).all()}
    return keys


def impact(db: Session, tid: int, ci_ids: Iterable[int]) -> dict:
    """The downstream CIs and business services of ``ci_ids`` with their explaining paths and criticality counts.
    ``cis`` excludes the starting CIs (they are in ``roots``); ``services`` includes the starting CIs' own."""
    w = reach(db, tid, ci_ids)
    reached = w["reached"]
    rows = {c.id: c for c in db.query(HDConfigurationItem).filter(
        HDConfigurationItem.tenant_id == tid, HDConfigurationItem.id.in_(list(reached)))} if reached else {}
    flags = {i: cmdb_admin._inventory_derived(c) for i, c in rows.items()}

    def step(i, label):
        return {"kind": "ci", "id": i, "name": rows[i].name if i in rows else f"CI #{i}", "label": label}

    def path(i):
        return [step(c, label) for c, label in path_to(reached, i)]

    order = sorted(reached, key=lambda i: (reached[i][0], i))
    cis = [{"id": i, "code": rows[i].code, "name": rows[i].name,
            "ci_type": rows[i].ci_type.name if rows[i].ci_type else None,
            "criticality": criticality_label(rows[i].criticality), "environment": rows[i].environment,
            "pci": bool(flags[i]["pci"]), "internet_facing": bool(flags[i]["internet_facing"]),
            "depth": reached[i][0], "path": path(i)}
           for i in order if reached[i][0] > 0 and i in rows]

    svc_ids = {rows[i].business_service_id for i in order if i in rows and rows[i].business_service_id}
    svcs = {s.id: s for s in db.query(HDBusinessService).filter(
        HDBusinessService.tenant_id == tid, HDBusinessService.id.in_(list(svc_ids)))} if svc_ids else {}
    services: Dict[int, dict] = {}
    for i in order:
        c = rows.get(i)
        s = svcs.get(c.business_service_id) if c is not None else None
        if s is None:
            continue
        if s.id not in services:
            services[s.id] = {"id": s.id, "code": s.code, "name": s.name,
                              "criticality": criticality_label(s.criticality), "pci": False,
                              "internet_facing": False, "direct": reached[i][0] == 0,
                              "path": path(i) + [{"kind": "service", "id": s.id, "name": s.name, "label": SERVES}]}
        services[s.id]["pci"] |= bool(flags[i]["pci"])
        services[s.id]["internet_facing"] |= bool(flags[i]["internet_facing"])
    svc_list = sorted(services.values(),
                      key=lambda s: (CRIT_ORDER.index(s["criticality"]) if s["criticality"] in CRIT_ORDER else 3.5,
                                     s["name"].lower()))
    return {
        "roots": [{"id": i, "name": rows[i].name} for i in order if reached[i][0] == 0 and i in rows],
        "cis": cis,
        "services": svc_list,
        "by_criticality": {"services": rollup(s["criticality"] for s in svc_list),
                           "cis": rollup(c["criticality"] for c in cis)},
        "pci": any(c["pci"] for c in cis), "internet_facing": any(c["internet_facing"] for c in cis),
        "truncated": w["truncated"], "max_depth": MAX_DEPTH, "max_nodes": MAX_NODES,
    }


def open_incidents(db: Session, tid: int, ci_ids: Iterable[int], exclude_id: Optional[int] = None) -> dict:
    """Open incidents (primary CI or impacted-CI link) on ``ci_ids`` the caller may see (team scope)."""
    ids = list({i for i in ci_ids if i})
    if not ids:
        return {"count": 0, "items": []}
    linked = select(HDTicketCI.ticket_id).where(HDTicketCI.tenant_id == tid, HDTicketCI.ci_id.in_(ids))
    q = (db.query(HDTicket)
         .filter(HDTicket.tenant_id == tid, or_(HDTicket.process.is_(None), HDTicket.process == "incident"),
                 or_(HDTicket.status_category.is_(None), HDTicket.status_category != tickets.RESOLVED),
                 or_(HDTicket.ci_id.in_(ids), HDTicket.id.in_(linked)), *team_scope.where(db)))
    if exclude_id is not None:
        q = q.filter(HDTicket.id != exclude_id)
    rows = q.order_by(HDTicket.id.desc()).all()
    return {"count": len(rows), "items": [{
        "name": str(t.id), "subject": t.subject, "ci_id": t.ci_id,
        "priority": (t.priority.name or t.priority.level) if t.priority else None,
        "status": t.status.label_agent if t.status else t.status_category,
    } for t in rows[:MAX_OPEN_INCIDENTS]]}


# ─── routes ─────────────────────────────────────────────────────────────────────────────────────────────────────
@router.get("/tickets/{name}/impact")
def ticket_impact(name: str, db: Session = Depends(get_db), _: bool = Depends(require_view)):
    """What else the ticket's CIs (primary + impacted) take down, and the open incidents already on them. The
    team scope is enforced by team_scope.bind_request on the /helpdesk/tickets/{id}/ path."""
    tid = tenant_id(db)
    t = tickets._get_ticket(db, tid, name)
    if t is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    out = impact(db, tid, ticket_cis.impacted_ci_ids(db, tid, t))
    ids = [r["id"] for r in out["roots"]] + [c["id"] for c in out["cis"]]
    out["open_incidents"] = open_incidents(db, tid, ids, exclude_id=t.id)
    return out


@router.get("/admin/cmdb/cis/{ci_id}/impact")
def ci_impact(ci_id: int, db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    """Impact if this CI fails (CMDB page)."""
    tid = tenant_id(db)
    cmdb_admin._get_or_404(db, HDConfigurationItem, tid, ci_id)
    return impact(db, tid, [ci_id])
