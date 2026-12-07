"""Tenant-scoped data behind the search engine: one loader per entity, the relation edges between
entities, and the accessors that read a declared field off a row. THE ONLY FILE THAT TOUCHES THE DB.

Security: every query filters on the caller's tenant ids (Ctx.tids) and every loader runs only when
the caller may view that module (Ctx.rows checks the entity permission). User input never reaches a
query here: free text and conditions are evaluated in Python over these rows (engine.py); the few
ILIKE lookups (SIMPLE sources) bind an escaped pattern as a parameter.

Bases (documented in SEARCH.md):
  * assets   = inventory assets, exactly GET /assets (ad-hoc pentest targets excluded);
  * findings = the dashboard basis (finding_basis.load_basis: one row per distinct finding, real
    findings only), so "findings" totals equal the Performance tiles and the findings drawer;
  * asset <-> finding links cover EVERY inventory asset, including uncredentialed sweep hosts
    (the dashboard basis drops those links; the relation layer only offers a kit drawer target
    where the two bases give the same number — engine.kit_target);
  * hosts    = discovered devices, one row per machine (same collapse as /asset-discovery/discovered-devices).

shortcut: every referenced entity is loaded whole per request and filtered in memory — exact and
simple at today's sizes (hundreds of assets, thousands of findings; measured in SEARCH.md). Past
~10k assets / ~100k findings move the spec facts into a table and push conditions into SQL.
"""
from __future__ import annotations

import ipaddress
import re
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .permissions import Grants
from .schema import ENTITIES, SEVERITIES

Row = Dict[str, Any]
Edge = Dict[Any, Set[Any]]


class Ctx:
    """One request: the session, the caller's tenants and grants, and everything loaded so far."""

    def __init__(self, db: Session, tenant_ids: List[int], grants: Grants, user_id: Optional[int] = None,
                 now: Optional[datetime] = None, store: Optional[Dict[str, Any]] = None):
        self.db, self.tids, self.grants, self.user_id = db, list(tenant_ids or []), grants, user_id
        self.now = now or datetime.utcnow()
        # `store` = what an earlier request of the same database + tenants + grants loaded (router._ctx)
        store = store if store is not None else {}
        self._rows: Dict[str, List[Row]] = store.setdefault("rows", {})
        self._index: Dict[str, Dict[Any, Row]] = store.setdefault("index", {})
        self._edges: Dict[Tuple[str, str], Edge] = store.setdefault("edges", {})
        self._memo: Dict[str, Any] = store.setdefault("memo", {})

    def can(self, permission: Optional[str]) -> bool:
        return self.grants.can(permission)

    def rows(self, key: str) -> List[Row]:
        if key not in self._rows:
            ok = bool(self.tids) and self.can(ENTITIES[key].permission)
            self._rows[key] = LOADERS[key](self) if ok else []
        return self._rows[key]

    def index(self, key: str) -> Dict[Any, Row]:
        if key not in self._index:
            self._index[key] = {r["id"]: r for r in self.rows(key)}
        return self._index[key]

    def memo(self, name: str, make: Callable[[], Any]) -> Any:
        if name not in self._memo:
            self._memo[name] = make()
        return self._memo[name]

    def edge(self, a: str, b: str) -> Edge:
        """a id -> related b ids. Declared once per pair; the reverse is derived, so a relation and its
        inverse can never disagree. Ids that are not rows of their entity are dropped."""
        if (a, b) not in self._edges:
            if (a, b) in EDGES:
                ia, ib = self.index(a), self.index(b)
                fwd: Edge = {}
                for x, ys in EDGES[(a, b)](self).items():
                    if x in ia:
                        keep = {y for y in ys if y in ib}
                        if keep:
                            fwd[x] = keep
                rev: Edge = defaultdict(set)
                for x, ys in fwd.items():
                    for y in ys:
                        rev[y].add(x)
                self._edges[(a, b)], self._edges[(b, a)] = fwd, dict(rev)
            elif (b, a) in EDGES:
                self.edge(b, a)
            else:
                raise KeyError(f"no relation {a} -> {b}")
        return self._edges[(a, b)]

    def basis(self):
        from grc.modules.vuln_management.finding_basis import load_basis
        return self.memo("basis", lambda: load_basis(self.db, self.tids))

    def rep_of(self) -> Dict[int, int]:
        """vulnerability id -> the distinct finding (basis row) that stands for it."""
        return self.memo("rep_of", lambda: {m: rep for rep, ms in self.basis().members.items() for m in ms})


# ------------------------------------------------------------------ small helpers

def _s(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _vals(*items: Any) -> List[str]:
    out: List[str] = []
    for it in items:
        for v in (it if isinstance(it, (list, tuple, set)) else [it]):
            s = _s(v)
            if s and s not in out:
                out.append(s)
    return out


def _data(pp: Any, key: str) -> Any:
    sec = pp.get(key) if isinstance(pp, dict) else None
    return sec.get("data") if isinstance(sec, dict) else None


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> list:
    return v if isinstance(v, list) else ([v] if isinstance(v, dict) else [])


def _num(v: Any) -> Optional[float]:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def _date(d: Any) -> str:
    return d.strftime("%Y-%m-%d") if isinstance(d, datetime) else ""


def explore_href(text: str) -> str:
    return "/search?q=" + quote(text, safe=":,")


def record_href(type_alias: str, row_id: Any) -> str:
    """Explore on exactly one record. A result opens the record it names (a package opens that package,
    with its assets one click away), never a different entity."""
    quoted = str(row_id).replace("\\", "\\\\").replace('"', '\\"')
    return explore_href(f'type:{type_alias} id="{quoted}"')


# ------------------------------------------------------------------ loaders

def _assets(ctx: Ctx) -> List[Row]:
    from grc.models import ITAsset as A
    from grc.modules.vuln_management._adhoc_filter import inventory_assets_only

    cols = (A.id, A.name, A.host_name, A.fqdn, A.ip_address, A.known_ips, A.primary_mac, A.serial_number, A.owner_name,
            A.assigned_user, A.custodian, A.department, A.owning_team, A.asset_type, A.criticality, A.internet_facing,
            A.is_internet_facing, A.origin_source, A.discovery_state, A.environment, A.location, A.status, A.os_family,
            A.os_version, A.os_normalized, A.os_build, A.os_edition, A.manufacturer, A.vendor, A.model, A.cpu_cores,
            A.memory_gb, A.storage_gb, A.detected_software_json, A.platform_properties, A.last_seen_at, A.parent_asset_id)
    from grc.services.software_setup import link_children
    out: List[Row] = []
    rows = ctx.db.query(*cols).filter(A.tenant_id.in_(ctx.tids), *inventory_assets_only(A)).all()
    kids: Dict[int, list] = {}      # tracked software per host: the child assets are the truth, not the entry marker
    for r in rows:
        if r.parent_asset_id and str(r.asset_type or "").lower() == "application":
            kids.setdefault(r.parent_asset_id, []).append((r.id, r.os_normalized, r.name))
    for r in rows:
        pp = _dict(r.platform_properties)
        osd, idn, cpu, mem = _dict(_data(pp, "os")), _dict(_data(pp, "identity")), _dict(_data(pp, "cpu")), _dict(_data(pp, "memory"))
        bios = _dict(_dict(_data(pp, "firmware")).get("bios"))
        nics = [n for n in _list(_data(pp, "network")) if isinstance(n, dict)]
        scan = ("easm" if r.origin_source == "easm" else "credential" if r.discovery_state == "managed"
                else "uncredential" if r.origin_source == "network_sweep" else None)          # mirrors assets_router._scan_mode
        # one display name per asset, so the "in common" facet reads as OS names; the family is kept only
        # when the name does not already carry it (os:windows / os:linux must still match)
        os_names = _vals(r.os_version, r.os_edition, osd.get("edition"), idn.get("distribution"), r.os_normalized, r.os_family)[:1]
        if _s(r.os_family) and not any(_s(r.os_family).lower() in n.lower() for n in os_names):
            os_names.append(_s(r.os_family))
        owner = _vals(r.owner_name, r.assigned_user, r.custodian)
        ips = _vals(r.ip_address, _list(r.known_ips), [ip for n in nics for ip in _list(n.get("ipv4")) if isinstance(ip, str)])
        out.append({
            "id": r.id, "title": _s(r.name) or f"Asset #{r.id}", "subtitle": " · ".join(_vals(r.ip_address, os_names[:1])),
            "href": f"/assets/{r.id}",
            "name": _vals(r.name, r.host_name, r.fqdn), "ip": ips, "mac": _vals(r.primary_mac, [n.get("mac") for n in nics]),
            "serial": _vals(r.serial_number, idn.get("serial"), idn.get("bios_serial")), "owner": owner,
            "dept": _s(r.department), "team": _s(r.owning_team), "kind": _s(r.asset_type), "crit": _s(r.criticality).lower(),
            "exposed": bool(r.internet_facing) or bool(r.is_internet_facing), "scan": scan, "env": _s(r.environment),
            "location": _s(r.location), "status": _s(r.status), "os": os_names,
            "seen": float(max((ctx.now - r.last_seen_at).days, 0)) if r.last_seen_at else None,
            "build": _vals(osd.get("build") or r.os_build), "osver": _vals(osd.get("version"), idn.get("distro_version")),
            "kernel": _vals(idn.get("kernel"), osd.get("kernel")),
            "pkg": [(_s(p.get("name")), _s(p.get("version")), _s(p.get("publisher")))
                    for p in _list(r.detected_software_json) if isinstance(p, dict) and _s(p.get("name"))],
            # per installed entry, what "Track as asset" needs: (name lower, version, software_key or None when the
            # entry was never identified, promoted child asset id, CIS benchmark known at collection time)
            "sw": [(_s(p.get("name")).lower(), _s(p.get("version")), _s(p.get("software_key")) or None,
                    p.get("promoted_asset_id") or None, bool(p.get("benchmark_available")), bool(p.get("login_pending")))
                   for p in link_children(_list(r.detected_software_json), kids.get(r.id, []))
                   if isinstance(p, dict) and _s(p.get("name"))],
            "svc": [s for s in _list(_data(pp, "services")) if isinstance(s, dict) and _s(s.get("name"))],
            "user": _vals([u.get("name") for u in _list(_data(pp, "local_users")) if isinstance(u, dict)]),
            "vendor": _vals(r.manufacturer or idn.get("manufacturer") or r.vendor), "model": _vals(r.model or idn.get("model")),
            "cpu": _vals(cpu.get("model")), "cores": _num(r.cpu_cores), "ram": _num(r.memory_gb if r.memory_gb is not None else mem.get("total_gb")),
            "disk": _num(r.storage_gb), "bios": _vals(bios.get("version")),
            "gpu": _vals([g.get("model") for g in _list(_data(pp, "gpu")) if isinstance(g, dict)]),
            "cells": {"kind": _s(r.asset_type).replace("_", " "), "os": os_names[0] if os_names else "", "ip": _s(r.ip_address),
                      "owner": owner[0] if owner else ""},
        })
    return out


def _findings(ctx: Ctx) -> List[Row]:
    from grc.models import Vulnerability as V
    from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
    from grc.modules.vuln_management.finding_basis import age_days, sev_of

    extra = {i: (c, p, e) for i, c, p, e in ctx.db.query(V.id, V.cvss_score, V.affected_port, V.cpe).filter(V.tenant_id.in_(ctx.tids)).all()}
    closed = set(RESOLVED_STATUSES)
    out: List[Row] = []
    for v in ctx.basis().rows:
        status = v["status"] or "open"
        cve = _s(v["cve_id"]).upper()
        cvss, port, cpe = extra.get(v["id"], (None, None, None))
        sev, age = sev_of(v["severity"]), age_days(v["discovered_at"], ctx.now)
        out.append({
            "id": v["id"], "title": _s(v["title"]) or _s(v["vuln_id"]) or f"Finding #{v['id']}",
            "subtitle": " · ".join(_vals(v["vuln_id"], cve)), "href": f"/vulnerabilities/{v['id']}",
            "sev": sev, "cve": [cve] if cve else [], "kev": bool(v["kev_flag"]),
            "exploit": (v["public_exploit_count"] or 0) > 0 or (v["exploitdb_count"] or 0) > 0,
            "epss": _num(v["epss_score"]), "cvss": _num(cvss), "is": "closed" if status in closed else "open",
            "status": status, "source": (v["source"] or "manual").lower(), "age": float(age), "host": _s(v["affected_host"]),
            "component": _s(v["affected_component"]), "port": _num(port), "vuln": _s(v["vuln_id"]),
            "cpe": [c.strip().lower() for c in _s(cpe).splitlines() if c.strip()],
            "cells": {"sev": sev, "cve": cve, "cvss": "" if cvss is None else cvss, "status": status.replace("_", " "), "age": f"{age}d"},
        })
    return out


def _advisory_cves(ctx: Ctx) -> List[Tuple[int, str, str]]:
    from grc.modules.advisories.models import AdvisoryCve as C
    return ctx.memo("advisory_cves", lambda: [(a, _s(c).upper(), _s(p)) for a, c, p in ctx.db.query(
        C.advisory_id, C.cve_id, C.affected_product).filter(C.tenant_id.in_(ctx.tids)).all() if _s(c)])


def _advisories(ctx: Ctx) -> List[Row]:
    from grc.modules.advisories.models import Advisory as D

    cves: Dict[int, List[str]] = defaultdict(list)
    products: Dict[int, List[str]] = defaultdict(list)
    for aid, cve, product in _advisory_cves(ctx):
        if cve not in cves[aid]:
            cves[aid].append(cve)
        if product and product not in products[aid]:
            products[aid].append(product)
    out: List[Row] = []
    for d in ctx.db.query(D.id, D.external_id, D.title, D.severity, D.status, D.published_at).filter(D.tenant_id.in_(ctx.tids)).all():
        sev = _s(d.severity).lower()
        out.append({
            "id": d.id, "title": _s(d.title) or _s(d.external_id) or f"Advisory #{d.id}", "subtitle": " · ".join(_vals(d.external_id, cves[d.id][:2])),
            "href": f"/advisories/{d.id}", "sev": sev if sev in SEVERITIES else "info", "status": _s(d.status), "cve": cves[d.id],
            "product": products[d.id], "ref": _s(d.external_id), "published": _date(d.published_at),
            "cells": {"sev": sev if sev in SEVERITIES else "", "status": _s(d.status).replace("_", " "), "ref": _s(d.external_id), "published": _date(d.published_at)},
        })
    return out


def _cves(ctx: Ctx) -> List[Row]:
    """The CVEs this tenant knows about: carried by a finding (any state) or named by an advisory.
    There is no NVD catalogue table in the tenant database — see SEARCH.md."""
    rank = {s: i for i, s in enumerate(SEVERITIES)}
    agg: Dict[str, Row] = {}

    def slot(cve: str) -> Row:
        return agg.setdefault(cve, {"sev": None, "kev": False, "epss": None, "note": ""})

    for f in ctx.rows("findings"):
        for cve in f["cve"]:
            a = slot(cve)
            if a["sev"] is None or rank[f["sev"]] < rank[a["sev"]]:
                a["sev"] = f["sev"]
            a["kev"] = a["kev"] or f["kev"]
            if f["epss"] is not None:
                a["epss"] = max(a["epss"] or 0.0, f["epss"])
            a["note"] = a["note"] or f["title"]
    adv = ctx.index("advisories")
    for aid, cve, _product in _advisory_cves(ctx):
        a = slot(cve)
        d = adv.get(aid)
        if d:
            if a["sev"] is None and d["cells"]["sev"]:
                a["sev"] = d["sev"]
            a["note"] = a["note"] or d["title"]
    return [{
        "id": cve, "title": cve, "subtitle": a["note"], "href": explore_href(f"type:cve cve={cve}"),
        "cve": [cve], "sev": a["sev"] or "info", "kev": a["kev"], "epss": a["epss"],
        "cells": {"sev": a["sev"] or "", "kev": "Yes" if a["kev"] else "", "epss": "" if a["epss"] is None else f"{a['epss'] * 100:.1f}%"},
    } for cve, a in agg.items()]


def _hosts(ctx: Ctx) -> List[Row]:
    from grc.models import DiscoveryObservation as O
    from grc.modules.asset_discovery.services.dhcp_enrich import normalize_mac

    def ip_shaped(v: str) -> bool:
        try:
            ipaddress.ip_address(v)
            return True
        except ValueError:
            return False

    groups: Dict[str, list] = defaultdict(list)
    q = ctx.db.query(O.id, O.run_id, O.source, O.host_name, O.fqdn, O.ip_address, O.mac_address, O.raw, O.resolved_asset_id).filter(
        O.tenant_id.in_(ctx.tids), O.resolution.in_(("unclaimed", "created", "pending", "review", "merged")))
    for o in q.order_by(O.id.desc()).all():
        name = _s(o.host_name).lower()
        key = f"name:{name}" if name and not ip_shaped(name) else (normalize_mac(o.mac_address) or o.ip_address or f"obs-{o.id}")
        groups[key].append(o)
    out: List[Row] = []
    for grp in groups.values():
        latest = max((o.run_id or 0) for o in grp)
        cur = [o for o in grp if (o.run_id or 0) == latest] or grp     # only the newest sighting decides open ports
        rep = cur[0]                                                   # newest observation (ordered by id desc)
        raw = _dict(rep.raw)
        ports = sorted({int(p) for o in cur for p in _list(_dict(o.raw).get("open_ports")) if _num(p) is not None})
        ips, macs = _vals([o.ip_address for o in cur]), _vals([normalize_mac(o.mac_address) for o in cur])
        asset_ids = {o.resolved_asset_id for o in grp if o.resolved_asset_id}
        title = _s(rep.host_name) or _s(rep.fqdn) or (ips[0] if ips else f"Device #{rep.id}")
        out.append({
            "id": rep.id, "title": title, "subtitle": " · ".join(_vals(ips[:1], macs[:1], raw.get("vendor"))), "href": record_href("host", rep.id),
            "name": _vals(rep.host_name, rep.fqdn), "ip": ips, "mac": macs, "vendor": _s(raw.get("vendor")), "os": _s(raw.get("os_guess")),
            "port": [float(p) for p in ports], "kind": _s(raw.get("device_type")), "inventory": bool(asset_ids),
            "source": _s(rep.source), "asset_ids": asset_ids,
            "cells": {"ip": ips[0] if ips else "", "mac": macs[0] if macs else "", "vendor": _s(raw.get("vendor")),
                      "ports": ", ".join(str(p) for p in ports), "inventory": "Yes" if asset_ids else "No"},
        })
    return out


def _packages(ctx: Ctx) -> List[Row]:
    agg: Dict[Tuple[str, str], Row] = {}
    for a in ctx.rows("assets"):
        for name, version, publisher in a["pkg"]:
            key = (name.lower(), version)
            p = agg.setdefault(key, {"name": name, "version": version, "publisher": publisher, "asset_ids": set()})
            p["asset_ids"].add(a["id"])
    out = []
    for (lname, version), p in agg.items():
        out.append({
            "id": f"{lname}@{version}", "title": p["name"], "subtitle": " · ".join(_vals(version, p["publisher"])), "href": record_href("package", f"{lname}@{version}"),
            "pkg": [(p["name"], version, p["publisher"])], "version": _vals(version), "publisher": p["publisher"], "asset_ids": p["asset_ids"],
            "cells": {"version": version, "publisher": p["publisher"]},
        })
    return out


def _services(ctx: Ctx) -> List[Row]:
    agg: Dict[str, Row] = {}
    for a in ctx.rows("assets"):
        for s in a["svc"]:
            name = _s(s.get("name"))
            v = agg.setdefault(name.lower(), {"name": name, "display": _s(s.get("display_name")), "state": [], "start": [], "account": [], "asset_ids": set()})
            v["asset_ids"].add(a["id"])
            for k, src in (("state", "state"), ("start", "start_mode"), ("account", "account")):
                x = _s(s.get(src))
                if x and x not in v[k]:
                    v[k].append(x)
    return [{
        "id": key, "title": v["display"] or v["name"], "subtitle": v["name"], "href": record_href("service", key),
        "service": _vals(v["name"], v["display"]), "state": v["state"], "start": v["start"], "account": v["account"], "asset_ids": v["asset_ids"],
        "cells": {"state": ", ".join(v["state"]), "start": ", ".join(v["start"]), "account": ", ".join(v["account"])},
    } for key, v in agg.items()]


def _agents(ctx: Ctx) -> List[Row]:
    from grc.models import ComplianceAgent as G

    q = ctx.db.query(G.id, G.asset_id, G.agent_name, G.hostname, G.ip_address, G.status, G.os_family, G.agent_version).filter(
        G.tenant_id.in_(ctx.tids), G.revoked_at.is_(None))
    return [{
        "id": g.id, "title": _s(g.agent_name) or _s(g.hostname) or f"Agent #{g.id}", "subtitle": " · ".join(_vals(g.hostname, g.ip_address)),
        "href": record_href("agent", g.id), "name": _vals(g.agent_name, g.hostname), "ip": _vals(g.ip_address), "status": _s(g.status),
        "os": _s(g.os_family), "version": _vals(g.agent_version), "asset_ids": {g.asset_id} if g.asset_id else set(),
        "cells": {"status": _s(g.status), "os": _s(g.os_family), "version": _s(g.agent_version), "ip": _s(g.ip_address)},
    } for g in q.all()]


def _pentest_runs(ctx: Ctx) -> List[Row]:
    from grc.models import PentestRun as R

    q = ctx.db.query(R.id, R.mode, R.source, R.phase, R.status, R.created_by, R.created_at).filter(R.tenant_id.in_(ctx.tids))
    return [{
        "id": r.id, "title": f"Pentest run #{r.id}", "subtitle": " · ".join(_vals(r.mode, r.phase, r.status, r.created_by)),
        "href": f"/pentest/runs/{r.id}", "status": _s(r.status), "phase": _s(r.phase), "mode": _s(r.mode), "by": _s(r.created_by),
        "cells": {"status": _s(r.status), "phase": _s(r.phase).replace("_", " "), "mode": _s(r.mode), "by": _s(r.created_by)},
    } for r in q.all()]


def _pentest_findings(ctx: Ctx) -> List[Row]:
    """One row per (run, finding) exactly as the AI Pentest Findings tab lists them: GET /pentest/runs/{id}/findings
    (service.run_findings) over the newest 50 runs, as the tab loads them (cData.loadPentest). The raw
    grc_pentest_run_findings table is only a per-run snapshot and is empty for runs without one, so reading it
    made `type:pentestfinding` 0 while the tab listed 205. Row id = "run:finding", the tab's own row key."""
    from grc.models import PentestRun as R
    from grc.modules.pentest import service as pentest

    out = []
    for (rid,) in ctx.db.query(R.id).filter(R.tenant_id.in_(ctx.tids)).order_by(R.created_at.desc()).limit(50).all():
        for v in (pentest.run_findings(ctx.db, rid, list(ctx.tids)) or {}).get("findings") or []:
            sev = _s(v.get("severity")).lower()
            sev = sev if sev in SEVERITIES else "info"
            cve = _s(v.get("cve_id")).upper()
            status = _s(v.get("exploit_status")) or "not-exploitable"
            out.append({
                "id": f"{rid}:{v.get('finding_id')}", "title": _s(v.get("title")) or f"Pentest finding #{v.get('finding_id')}",
                "subtitle": " · ".join(_vals(cve, f"run #{rid}")), "href": f"/pentest/runs/{rid}", "sev": sev,
                "cve": [cve] if cve else [], "port": _num(v.get("port")), "exploitable": bool(v.get("exploitable")),
                "status": status, "run_id": rid, "asset_id": v.get("asset_id"),
                "cells": {"sev": sev, "cve": cve, "port": "" if v.get("port") is None else v.get("port"), "status": status.replace("-", " ")},
            })
    return out


def _tickets(ctx: Ctx) -> List[Row]:
    """Tickets raised from findings (grc_vuln_ticket_links). Free-text ticket search is NOT done here:
    the palette asks the Help Desk's own list API (its permission, its code — search-api.ts)."""
    from grc.models import VulnTicketLink as T

    q = ctx.db.query(T.id, T.vulnerability_id, T.kind, T.external_ticket_id, T.ticket_status, T.normalised_status).filter(T.tenant_id.in_(ctx.tids))
    return [{
        "id": t.id, "title": f"Ticket {_s(t.external_ticket_id) or t.id}", "subtitle": _s(t.kind), "href": "/helpdesk/tickets",
        "ref": _s(t.external_ticket_id), "status": _s(t.normalised_status) or _s(t.ticket_status), "vulnerability_id": t.vulnerability_id,
        "cells": {"status": _s(t.normalised_status) or _s(t.ticket_status), "kind": _s(t.kind)},
    } for t in q.all()]


def _ai_items(ctx: Ctx) -> List[Row]:
    """AI tools found on hosts (platform_properties.ai_items), one row per (host, catalogue key) exactly as the AI view
    lists them (present ones); a hit opens that row in the AI view."""
    from grc.modules.ai_inventory.catalogue import entry
    from grc.modules.ai_inventory.findings import approval_status
    from grc.modules.ai_inventory.service import category_label, hosts_with_ai, row_id

    out = []
    for tid in ctx.tids:
        for h in hosts_with_ai(ctx.db, tid):
            host = _s(h.host_name) or _s(h.name) or _s(h.ip_address)
            for it in h.platform_properties.get("ai_items") or []:
                if not it.get("key") or it.get("status") == "removed":
                    continue
                rid, e = row_id(h.id, it), entry(it["key"]) or {}
                cat, appr = category_label(it.get("category")), approval_status(it)
                out.append({
                    "id": rid, "title": _s(it.get("name")) or _s(e.get("name")) or it["key"], "subtitle": " · ".join(_vals(host, cat)),
                    "href": f"/assets?tab=ai&ai.pick={quote(rid)}", "name": _vals(it.get("name"), e.get("name"), it["key"]),
                    "category": cat, "approval": appr, "reachable": bool(it.get("exposed")), "running": bool(it.get("running")),
                    "provider": _s(e.get("provider")), "user": _vals(it.get("users") or []),
                    "model": _vals([m.get("name") for m in it.get("models") or [] if isinstance(m, dict)]), "asset_ids": {h.id},
                    "cells": {"category": cat, "host": host, "approval": appr.replace("_", " "), "reachable": "Yes" if it.get("exposed") else "No"},
                })
    return out


LOADERS: Dict[str, Callable[[Ctx], List[Row]]] = {
    "assets": _assets, "findings": _findings, "cves": _cves, "advisories": _advisories, "hosts": _hosts,
    "packages": _packages, "services": _services, "agents": _agents, "pentest_runs": _pentest_runs,
    "pentest_findings": _pentest_findings, "tickets": _tickets, "ai_items": _ai_items,
}


# ------------------------------------------------------------------ relation edges (declared once per pair)

def _from_rows(ctx: Ctx, entity: str, attr: str) -> Edge:
    """entity row -> the ids listed in one of its attributes, flipped: id -> {entity row ids}."""
    out: Edge = defaultdict(set)
    for r in ctx.rows(entity):
        v = r.get(attr)
        for x in (v if isinstance(v, (set, list, tuple)) else [v]):
            if x is not None and x != "":
                out[x].add(r["id"])
    return out


def _assets_findings(ctx: Ctx) -> Edge:
    from grc.models import ITAsset as A, VulnerabilityAssetLink as L
    from grc.modules.vuln_management._adhoc_filter import inventory_assets_only

    rep_of, out = ctx.rep_of(), defaultdict(set)
    q = ctx.db.query(L.asset_id, L.vulnerability_id).join(A, A.id == L.asset_id).filter(A.tenant_id.in_(ctx.tids), *inventory_assets_only(A))
    for aid, vid in q.all():
        if vid in rep_of:
            out[aid].add(rep_of[vid])
    return out


def _assets_cves(ctx: Ctx) -> Edge:
    """Assets carrying an OPEN finding of the CVE."""
    idx, out = ctx.index("findings"), defaultdict(set)
    for aid, fids in ctx.edge("assets", "findings").items():
        for fid in fids:
            if idx[fid]["is"] == "open":
                out[aid].update(idx[fid]["cve"])
    return out


def _assets_advisories(ctx: Ctx) -> Edge:
    from grc.modules.advisories.models import AdvisoryAssetApplicability as P, AdvisoryCve as C

    out: Edge = defaultdict(set)
    q = ctx.db.query(P.asset_id, C.advisory_id).join(C, C.id == P.advisory_cve_id).filter(
        P.tenant_id.in_(ctx.tids), C.tenant_id.in_(ctx.tids), P.verdict == "affected")
    for aid, adv in q.all():
        out[aid].add(adv)
    return out


def _findings_advisories(ctx: Ctx) -> Edge:
    by_cve = ctx.edge("cves", "advisories")
    return {f["id"]: set().union(*(by_cve.get(c, set()) for c in f["cve"])) for f in ctx.rows("findings") if f["cve"]}


def _findings_tickets(ctx: Ctx) -> Edge:
    rep_of, out = ctx.rep_of(), defaultdict(set)
    for t in ctx.rows("tickets"):
        if t["vulnerability_id"] in rep_of:
            out[rep_of[t["vulnerability_id"]]].add(t["id"])
    return out


def _cves_tickets(ctx: Ctx) -> Edge:
    idx, out = ctx.index("findings"), defaultdict(set)
    for fid, tids in ctx.edge("findings", "tickets").items():
        for cve in idx[fid]["cve"]:
            out[cve].update(tids)
    return out


def _assets_pentest_runs(ctx: Ctx) -> Edge:
    from grc.models import PentestRunAsset as X

    out: Edge = defaultdict(set)
    for aid, rid in ctx.db.query(X.asset_id, X.run_id).filter(X.tenant_id.in_(ctx.tids), X.asset_id.isnot(None)).all():
        out[aid].add(rid)
    return out


# ------------------------------------------------------------------ software -> the findings IN it
# A finding is "in" an installed package when (1) the finding is on an asset that has the package installed AND
# (2) the finding names the product: its title holds the product name as whole words ("Python DoS Vulnerability"
# -> Python 3.11.9), or one of its CPEs is an application CPE whose product is in the package name
# (cpe:/a:google:chrome -> Google Chrome). Nothing else links them: never the host alone (that would be every
# finding on the host), never a fuzzy match. The Software register states this basis in words.

_PKG_NOISE = re.compile(r"\([^()]*\)|\b(?:x64|x86|amd64|arm64|64-bit|32-bit)\b", re.I)
_VERSION_TOKEN = re.compile(r"v?\d+(?:[.+_-]\d+)*[a-z]?\d*", re.I)
_CPE_APP = re.compile(r"^cpe:(?:/|2\.3:)a:([^:]*):([^:]+)")


def product_of(name: str) -> str:
    """The product a package name stands for, lower case, without version, edition, locale and packaging noise:
    "Python 3.11.9 (64-bit)" -> "python", "7-Zip 19.00 (x64)" -> "7-zip", "PostgreSQL 18" -> "postgresql".
    "" when fewer than 3 characters are left (too short to name a product safely)."""
    s = _PKG_NOISE.sub(" ", _s(name).split(" - ")[0])
    out = " ".join(w for w in s.split() if not _VERSION_TOKEN.fullmatch(w)).strip().lower()
    return out if len(out) >= 3 else ""


@lru_cache(maxsize=None)
def _whole(phrase: str) -> "re.Pattern[str]":
    return re.compile(r"(?<![a-z0-9])" + r"\s+".join(re.escape(w) for w in phrase.split()) + r"(?![a-z0-9])")


@lru_cache(maxsize=None)
def _cpe_product(cpe: str) -> str:
    """The product of an application CPE ("cpe:/a:google:chrome" -> "google chrome"), "" when none or too short."""
    m = _CPE_APP.match(cpe)
    prod = m.group(2).replace("_", " ").strip() if m else ""
    return prod if len(prod) >= 3 else ""


def _cpe_products(finding: Row) -> List[str]:
    return [p for p in map(_cpe_product, finding.get("cpe") or ()) if p]


def _names(title: str, cpes: List[str], product: str, pname: str) -> Optional[str]:
    if product and _whole(product).search(title):
        return "title"
    for prod in cpes:
        if _whole(prod).search(pname):
            return "cpe"
    return None


def names_product(finding: Row, product: str, package_name: str) -> Optional[str]:
    """How a finding names the product of a package: "title", "cpe", or None when it does not."""
    return _names(_s(finding.get("title")).lower(), _cpe_products(finding), product, _s(package_name).lower())


_ALNUM = re.compile(r"[a-z0-9]+")


def _head(phrase: str) -> str:
    """The first [a-z0-9] run of a phrase: _whole(phrase) can only match text that has it as a whole run."""
    m = _ALNUM.search(phrase)
    return m.group(0) if m else ""


def match_packages(packages: List[Row], on_asset: Edge, findings: Dict[Any, Row]) -> Edge:
    """package id -> the findings IN it: on an asset that has it AND naming the product (names_product).
    Same result as checking every (package, asset, finding) - 1.6 M checks on a real estate - but a finding is only
    checked when its title holds the product's first word run, or one of its CPE products' first run is in the
    package name (inverted indexes), so the regex runs on likely hits only."""
    named = {fid: (_s(f.get("title")).lower(), _cpe_products(f)) for fid, f in findings.items()}
    by_word: Dict[str, Set[Any]] = defaultdict(set)   # title word run -> findings
    by_cpe: Dict[str, Set[Any]] = defaultdict(set)    # first run of a CPE product ("" = none) -> findings
    for fid, (title, cpes) in named.items():
        for w in set(_ALNUM.findall(title)):
            by_word[w].add(fid)
        for prod in cpes:
            by_cpe[_head(prod)].add(fid)
    out: Edge = defaultdict(set)
    for p in packages:
        product, pname = product_of(p["title"]), _s(p["title"]).lower()
        head = _head(product)
        cand = set(by_word.get(head, ())) if head else set(named) if product else set()
        for w in set(_ALNUM.findall(pname)) | {""}:
            cand |= by_cpe.get(w, set())
        if not cand:
            continue
        for aid in p["asset_ids"]:
            for fid in cand & on_asset.get(aid, set()):
                if _names(*named[fid], product, pname):
                    out[p["id"]].add(fid)
    return out


def _packages_findings(ctx: Ctx) -> Edge:
    return match_packages(ctx.rows("packages"), ctx.edge("assets", "findings"), ctx.index("findings"))


EDGES: Dict[Tuple[str, str], Callable[[Ctx], Edge]] = {
    ("assets", "findings"): _assets_findings,
    ("assets", "cves"): _assets_cves,
    ("assets", "advisories"): _assets_advisories,
    ("assets", "packages"): lambda c: _from_rows(c, "packages", "asset_ids"),
    ("packages", "findings"): _packages_findings,
    ("assets", "services"): lambda c: _from_rows(c, "services", "asset_ids"),
    ("assets", "agents"): lambda c: _from_rows(c, "agents", "asset_ids"),
    ("assets", "hosts"): lambda c: _from_rows(c, "hosts", "asset_ids"),
    ("assets", "pentest_findings"): lambda c: _from_rows(c, "pentest_findings", "asset_id"),
    ("assets", "pentest_runs"): _assets_pentest_runs,
    ("cves", "findings"): lambda c: _from_rows(c, "findings", "cve"),
    ("cves", "advisories"): lambda c: _from_rows(c, "advisories", "cve"),
    ("findings", "advisories"): _findings_advisories,
    ("findings", "tickets"): _findings_tickets,
    ("cves", "tickets"): _cves_tickets,
    ("pentest_runs", "pentest_findings"): lambda c: _from_rows(c, "pentest_findings", "run_id"),
    ("assets", "ai_items"): lambda c: _from_rows(c, "ai_items", "asset_ids"),
}


# ------------------------------------------------------------------ field accessors

def _asset_ports(ctx: Ctx, row: Row) -> List[float]:
    hosts = ctx.index("hosts")
    return sorted({p for h in ctx.edge("assets", "hosts").get(row["id"], ()) for p in hosts[h]["port"]})


ACCESSORS: Dict[Tuple[str, str], Callable[[Ctx, Row], Any]] = {
    ("assets", "port"): _asset_ports,
    ("assets", "service"): lambda c, r: _vals([s.get("name") for s in r["svc"]], [s.get("display_name") for s in r["svc"]]),
}
# Fields searched by free text, besides title and subtitle.
TEXT_FIELDS: Dict[str, Tuple[str, ...]] = {
    # cpu / gpu / bios / build: every value an asset page offers "Search everywhere" on must find that asset by plain text
    "assets": ("name", "ip", "mac", "serial", "owner", "dept", "team", "os", "vendor", "model", "cpu", "gpu", "bios", "build"),
    "findings": ("cve", "vuln", "host", "component"), "advisories": ("cve", "ref", "product"),
    "hosts": ("name", "ip", "mac", "vendor"), "packages": ("publisher",), "services": ("service",),
    "agents": ("name", "ip"), "pentest_runs": ("by",), "pentest_findings": ("cve",), "tickets": ("ref",), "cves": (),
    "ai_items": ("name", "provider", "user", "model"),
}


def values(ctx: Ctx, entity: str, field: str, row: Row) -> list:
    """The values of a declared field on a row, always as a list (multi-valued fields match on ANY)."""
    if field == "id":
        return [str(row["id"])]
    fn = ACCESSORS.get((entity, field))
    v = fn(ctx, row) if fn else row.get(field)
    if isinstance(v, list):
        return v
    return [] if v is None or v == "" else [v]


def haystack(ctx: Ctx, entity: str, row: Row) -> str:
    if "_hay" not in row:
        parts = [row["title"], row["subtitle"]]
        for f in TEXT_FIELDS.get(entity, ()):
            parts.extend(str(v) for v in values(ctx, entity, f, row))
        row["_hay"] = " \n ".join(parts).lower()
    return row["_hay"]


def _pkg_word(w: str, name: str, version: str, publisher: str) -> bool:
    """One search word against one installed package (all lower case): in its name or publisher, or, for a word
    that starts with a digit, the start of its version ("3.0" finds 3.0.16; not 13.0.1, 1.3.0 or 3.01)."""
    if w in name or w in publisher:
        return True
    return bool(version) and w[0].isdigit() and version.startswith(w) and (len(version) == len(w) or not version[len(w)].isdigit())


def text_match(ctx: Ctx, entity: str, row: Row, words: List[str]) -> bool:
    """Plain words against a row. Assets and installed packages are also found by the software installed:
    every word must be in the record's own text or in ONE package (name, publisher, start of the version), so
    "chrome 153" finds the assets with Chrome 153 and "web-01 chrome" finds web-01 when it has Chrome. A word
    starting with a digit counts against the package then ("vlc 3.0" never matches because an IP holds "3.0").
    A package row is matched on the package alone (its version by its start, never anywhere inside)."""
    hay = "" if entity == "packages" else haystack(ctx, entity, row)
    if hay and all(w in hay for w in words):
        return True
    if entity not in ("assets", "packages"):
        return False
    return any(all((w in hay and not w[0].isdigit()) or _pkg_word(w, n.lower(), v.lower(), p.lower()) for w in words)
               for n, v, p in row.get("pkg") or ())


# ------------------------------------------------------------------ simple palette sources (SQL lookups)

def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _any_like(cols, words: List[str]):
    """Every word must appear in at least one of the columns."""
    return [or_(*(c.ilike(_like(w), escape="\\") for c in cols)) for w in words]


def _cis_rules(ctx: Ctx, words: List[str], limit: int):
    """The rule catalogue is loaded once per store and matched here: three ILIKEs over ~22k rules took
    1-2 s per keystroke (measured), the in-memory scan takes a few ms."""
    from grc.models import CompliancePlugin as P

    def load():
        q = ctx.db.query(P.id, P.rule_id, P.title, P.benchmark, P.severity).filter(or_(P.tenant_id.is_(None), P.tenant_id.in_(ctx.tids)))
        return [(f"{_s(r.rule_id)} {_s(r.title)} {_s(r.benchmark)}".lower(), r) for r in q.order_by(P.benchmark, P.rule_id).all()]

    hits = [r for hay, r in ctx.memo("cis_rules", load) if all(w.lower() in hay for w in words)]
    return len(hits), [{"type": "cis_rules", "id": r.id, "title": " ".join(_vals(r.rule_id, r.title)), "subtitle": _s(r.benchmark),
                        "href": f"/compliance-plugins/{r.id}", "sev": _s(r.severity).lower() or None} for r in hits[:limit]]


def _reports(ctx: Ctx, words: List[str], limit: int):
    from grc.models import ReportDefinition as D
    from grc.modules.report_scheduler.models import ScheduledReport as S

    saved = ctx.db.query(D.id, D.name, D.dataset, D.slug).filter(
        D.tenant_id.in_(ctx.tids), or_(D.is_shared.is_(True), D.created_by == ctx.user_id), *_any_like((D.name, D.dataset), words)).all()
    sched = ctx.db.query(S.id, S.name, S.dataset, S.frequency).filter(S.tenant_id.in_(ctx.tids), *_any_like((S.name, S.dataset), words)).all()
    hits = [{"type": "reports", "id": f"saved-{r.id}", "title": _s(r.name), "subtitle": f"Saved report · {_s(r.dataset)}", "href": "/reports/saved"} for r in saved]
    hits += [{"type": "reports", "id": f"sched-{r.id}", "title": _s(r.name), "subtitle": f"Scheduled {_s(r.frequency)} · {_s(r.dataset)}", "href": "/reports"} for r in sched]
    return len(hits), hits[:limit]


def _users(ctx: Ctx, words: List[str], limit: int):
    from grc.models import GRCUser as U   # per-tenant database: every row belongs to the caller's tenant

    q = ctx.db.query(U.id, U.username, U.display_name, U.email, U.department, U.designation).filter(
        U.is_active.is_(True), *_any_like((U.username, U.display_name, U.email, U.department, U.designation), words))
    total = q.with_entities(func.count(U.id)).scalar() or 0
    return total, [{"type": "users", "id": u.id, "title": _s(u.display_name) or _s(u.username), "subtitle": " · ".join(_vals(u.email, u.department, u.designation)),
                    "href": "/admin?tab=users", "explore": f'type:asset owner:"{_s(u.display_name) or _s(u.username)}"'} for u in q.order_by(U.display_name).limit(limit).all()]


def _departments(ctx: Ctx, words: List[str], limit: int):
    from grc.models import GRCDepartment as D

    q = ctx.db.query(D.id, D.name, D.code).filter(D.tenant_id.in_(ctx.tids), D.is_active.is_(True), *_any_like((D.name, D.code), words))
    rows = q.order_by(D.name).all()
    return len(rows), [{"type": "departments", "id": d.id, "title": _s(d.name), "subtitle": " · ".join(_vals("Department", d.code)),
                        "href": "/admin?tab=departments", "explore": f'type:asset dept:"{_s(d.name)}"'} for d in rows[:limit]]


def _teams(ctx: Ctx, words: List[str], limit: int):
    from grc.models import Team as T

    rows = ctx.db.query(T.id, T.name).filter(T.tenant_id.in_(ctx.tids), T.is_active.is_(True), *_any_like((T.name,), words)).order_by(T.name).all()
    return len(rows), [{"type": "teams", "id": t.id, "title": _s(t.name), "subtitle": "Team", "href": "/admin?tab=teams",
                        "explore": f'type:asset team:"{_s(t.name)}"'} for t in rows[:limit]]


# (key, label, permission, lookup) — text-only groups of the palette; each lookup is tenant-scoped above.
SIMPLE: Tuple[Tuple[str, str, Optional[str], Callable], ...] = (
    ("cis_rules", "CIS rules", None, _cis_rules),
    ("reports", "Reports", "assets:asset_inventory:*", _reports),
    ("users", "Users", "admin:users:view", _users),
    ("departments", "Departments", "admin:users:view", _departments),
    ("teams", "Teams", "admin:users:view", _teams),
)
