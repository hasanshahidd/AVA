"""The ONE finding basis behind the Performance tiles AND the findings list they drill into.

A tile number and the row total of its drill-down must be the same number, so both read the same
rows through the same code:

    load_basis(db, tenant_ids)        -> Basis   (rows = one per DISTINCT finding, the exec fold)
    match_findings(basis, now, f)     -> rows that pass the facet filters `f` (pure, no DB)
    exec_dashboard.service.summarize  -> the tile numbers over any such row set

`/exec-dashboard/summary` = summarize(load_basis().rows); the list endpoint with `distinct=true`
= match_findings(load_basis(), filters). Same rows in, so the counts agree by construction
(locked by tests/test_finding_basis.py, which checks every tile cell against the matcher).

Run the pure self-check:  python backend/grc/modules/vuln_management/finding_basis.py
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

SEVS = ("critical", "high", "medium", "low", "info")
# Age buckets — the SAME cut-offs as exec_dashboard.service._age (days since discovered_at, NULL = 0).
AGE_BUCKETS: Tuple[Tuple[str, Optional[int], Optional[int]], ...] = (
    ("0-7 days", None, 7), ("8-30 days", 8, 30), ("31-90 days", 31, 90), ("90+ days", 91, None))
# Assessment type of a finding source. MIRRORS lenses.tsx `assessmentOf` (tool names stay hidden
# from the C-level view) — change both together.
ASSESSMENTS = {"vulnerability_scan": "Vulnerability scan", "web_application_scan": "Web application scan",
               "penetration_test": "Penetration test"}
GROUP_BYS = ("severity", "age", "assessment", "source", "status", "asset", "department", "cve", "family", "priority",
             "assignee", "mitigated", "epss_band")
# EPSS bands: the cut-offs of /dashboard/threat-intel epss_bands - change both together.
EPSS_BANDS = {"very_high": "Very high (>= 0.50)", "high": "High (0.10 - 0.50)", "moderate": "Moderate (0.01 - 0.10)",
              "low": "Low (< 0.01)", "negligible": "Negligible (0)", "unscored": "Not yet scored"}
# Contextual-priority tiers of composite_priority (0-10): the cut-offs of /dashboard/threat-intel priority_buckets.
PRIORITY_TIERS = ("critical", "high", "medium", "low", "unscored")
SEARCH_FIELDS = ("title", "cve_id", "vuln_id", "affected_host", "asset")

_V_KEYS = ("id", "severity", "status", "source", "discovered_at", "kev_flag", "public_exploit_count",
           "exploitdb_count", "epss_score", "cve_id", "affected_host", "nvd_last_synced_at", "public_exploit_synced_at",
           "title", "affected_url", "affected_component",  # these three: the register's dedup key
           "vuln_id",
           "created_at", "resolved_at", "due_date", "is_exception",  # first-detected / resolved windows, overdue, exceptions
           "plugin_family", "composite_priority",  # finding type / contextual-priority tier (Vulnerabilities overview)
           "cwe_id", "cvss_vector",  # CTEM "real vulnerability" rule (analysable)
           "assigned_to",  # owner (assignee facet)
           "patch_references", "remediation_guidance")  # vendor patch on file (has_patch)


def sev_of(s: Optional[str]) -> str:
    s = (s or "").strip().lower()
    return s if s in SEVS else "info"


def age_days(discovered_at: Optional[datetime], now: datetime) -> int:
    return (now - discovered_at).days if discovered_at else 0


def age_bucket(days: int) -> Tuple[str, Optional[int], Optional[int]]:
    return next(b for b in AGE_BUCKETS if b[2] is None or days <= b[2])


def priority_tier(p: Optional[float]) -> str:
    return "unscored" if p is None else "critical" if p >= 9 else "high" if p >= 7 else "medium" if p >= 4 else "low"


def epss_band_of(s: Optional[float]) -> str:
    return ("unscored" if s is None else "very_high" if s >= 0.5 else "high" if s >= 0.1
            else "moderate" if s >= 0.01 else "low" if s > 0 else "negligible")


def has_patch(v: Dict[str, Any]) -> bool:
    """A vendor patch / fix is on file: patch references or remediation guidance. The rule of /vuln-management/dashboard
    patch_count ("Vendor patch available") - change both together."""
    return bool(v.get("patch_references") or []) or bool((v.get("remediation_guidance") or "").strip())


def is_enriched(v: Dict[str, Any]) -> bool:
    """Any threat-intel signal landed: NVD sync, an EPSS score, the KEV flag or the exploit feeds. The rule of
    /dashboard/threat-intel enrichment_coverage - change both together."""
    return (v.get("nvd_last_synced_at") is not None or v.get("epss_score") is not None or bool(v.get("kev_flag"))
            or v.get("public_exploit_synced_at") is not None)


def family_of(v: Dict[str, Any]) -> str:
    return (v.get("plugin_family") or "uncategorized").strip().lower()


def assessment_of(source: Optional[str]) -> str:
    s = (source or "manual").lower()
    if "pentestgpt" in s:
        return "penetration_test"
    if "zap" in s:
        return "web_application_scan"
    return "vulnerability_scan"  # openvas / nessus / hexstrike / nuclei / manual ...


@dataclass
class Basis:
    rows: List[Dict[str, Any]]                    # the findings being counted (distinct: one representative per group)
    links: List[Tuple[int, int]]                  # (row id, managed asset id)
    assets: Dict[int, Tuple[str, bool]]           # asset id -> (name, internet_facing)
    members: Dict[int, List[int]] = field(default_factory=dict)   # row id -> every vuln id it stands for
    raw_rows: List[Dict[str, Any]] = field(default_factory=list)  # un-folded rows (exec "pentest" section)
    raw_links: List[Tuple[int, int]] = field(default_factory=list)
    depts: Dict[int, Set[int]] = field(default_factory=dict)      # row id -> departments it is routed to
    dept_names: Dict[int, str] = field(default_factory=dict)
    mitigated: Set[int] = field(default_factory=set)              # row ids with at least one mitigation recorded
    assignee_names: Dict[int, str] = field(default_factory=dict)  # user id -> display name


# One page load of the classic Vulnerability dashboard asks for this basis ~10 times at once (every panel and every
# drawer-proof count). Building it is ~1 s of Python, so the parallel calls queued on the GIL for ~20 s. The built basis
# is shared while the data it was built from is unchanged (fingerprint below) and for at most _BASIS_TTL seconds
# (the ceiling covers edits the fingerprint cannot see, e.g. a department or user rename). Callers only read it.
_BASIS_TTL = 30.0
_BASIS_RECHECK = 2.0   # a burst of calls (one page load) checks the fingerprint once, not once per call
_basis_cache: Dict[Any, list] = {}   # key -> [built_at, fingerprint, basis, fingerprint_checked_at]
_basis_locks: Dict[Any, Any] = {}
_basis_guard = __import__("threading").Lock()


# Tables the basis is built from. A commit in THIS process that touched one drops every shared basis at once (other
# worker processes see the write through the fingerprint within _BASIS_RECHECK seconds).
_BASIS_TABLES = {"grc_vulnerabilities", "grc_vulnerability_asset_links", "grc_vulnerability_department_assignments",
                 "grc_vulnerability_mitigations", "grc_it_assets", "grc_departments", "grc_users"}


def _touches_basis(objs) -> bool:
    return any(getattr(o, "__tablename__", None) in _BASIS_TABLES for o in objs)


def _watch_basis_writes() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    @event.listens_for(Session, "after_flush")
    def _flushed(session, _ctx):   # new / dirty / deleted still hold the flushed objects here
        if _touches_basis(session.new) or _touches_basis(session.dirty) or _touches_basis(session.deleted):
            session.info["basis_stale"] = True

    @event.listens_for(Session, "do_orm_execute")
    def _bulk(state):              # query.update() / delete() flush no objects
        m = state.bind_mapper
        if (state.is_update or state.is_delete) and m is not None and m.local_table.name in _BASIS_TABLES:
            state.session.info["basis_stale"] = True

    @event.listens_for(Session, "after_commit")
    def _committed(session):
        if session.info.pop("basis_stale", False):
            _basis_cache.clear()

    @event.listens_for(Session, "after_rollback")
    def _rolled_back(session):
        session.info.pop("basis_stale", None)


_watch_basis_writes()


def _basis_fingerprint(db, tenant_ids: List[int]) -> Tuple:
    """Changes whenever a row the basis reads is added, removed or updated: one cheap aggregate round trip.
    Findings carry updated_at; the small tables (assets: no updated_at column in the field DBs) are hashed whole."""
    from sqlalchemy import text
    return tuple(db.execute(text(
        "SELECT (SELECT concat(count(*), ':', max(id), ':', max(updated_at)) FROM grc_vulnerabilities"
        "        WHERE tenant_id = ANY(:t)),"
        " (SELECT concat(count(*), ':', max(id)) FROM grc_vulnerability_asset_links),"
        " (SELECT md5(string_agg(d::text, '|' ORDER BY d.id)) FROM grc_vulnerability_department_assignments d),"
        " (SELECT concat(count(*), ':', max(id), ':', max(updated_at)) FROM grc_vulnerability_mitigations),"
        " (SELECT md5(string_agg(a::text, '|' ORDER BY a.id)) FROM grc_it_assets a)"),
        {"t": list(tenant_ids)}).one())


def load_basis(db, tenant_ids: List[int], *, distinct: bool = True) -> Basis:
    """Cached _load_basis (see _BASIS_TTL): the same Basis, built once per data change instead of once per request."""
    if not tenant_ids:
        return _load_basis(db, tenant_ids, distinct=distinct)
    return basis_cached(db, tenant_ids, distinct, lambda: _load_basis(db, tenant_ids, distinct=distinct))


def basis_cached(db, tenant_ids: List[int], tag: Any, build):
    """build() shared under the basis cache: rebuilt only when the basis tables change (fingerprint, the write hooks
    below) or after _BASIS_TTL. Only for values computed from _BASIS_TABLES alone; callers must not mutate the result."""
    import time
    url = db.get_bind().url
    key = (url.host, url.port, url.database, tuple(sorted(tenant_ids)), tag)
    with _basis_guard:
        lock = _basis_locks.setdefault(key, __import__("threading").Lock())
    with lock:   # concurrent callers wait for the one build instead of each building it
        hit, now = _basis_cache.get(key), time.monotonic()
        if hit and now - hit[3] < _BASIS_RECHECK and now - hit[0] < _BASIS_TTL:
            return hit[2]
        try:
            with db.begin_nested():
                fp = _basis_fingerprint(db, tenant_ids)
        except Exception:  # noqa: BLE001 - a DB without one of these tables: build uncached, as before
            return build()
        if hit and hit[1] == fp and now - hit[0] < _BASIS_TTL:
            hit[3] = now
            return hit[2]
        basis = build()
        _basis_cache[key] = [time.monotonic(), fp, basis, time.monotonic()]
        return basis


def _load_basis(db, tenant_ids: List[int], *, distinct: bool = True) -> Basis:
    """Load the tenant's findings on the dashboard basis. Inventory only (exclude_adhoc; links to every non-ad-hoc asset,
    sweep-only hosts included). distinct=True folds rows into DISTINCT findings by dedup_key over REAL findings
    (no false positives / retired-asset closures) — exactly what the exec headline counts."""
    from grc.models import ITAsset as A, Vulnerability as V, VulnerabilityAssetLink as L
    from grc.modules.exec_dashboard.service import distinct_rows
    # A finding on an uncredentialed sweep host IS counted (exclude_adhoc keeps it), so its host link is kept
    # too: dropping only the link left 7 of the 9 crit/high on "No linked asset" and out of every host roll-up.
    from ._adhoc_filter import exclude_adhoc, inventory_assets_only
    from .dedup_count import NOT_A_FINDING_STATUSES, RESOLVED_STATUSES, RETIRED_STATUSES, fold_distinct_vulns

    if not tenant_ids:
        return Basis([], [], {})
    # Findings only: template_type IS NULL, the rows the Standard register lists. A bridged advisory CVE
    # (template_type "Advisory") or an NCA-template row is an ADVISORY with no asset behind it - it belongs to
    # the Advisories module / NCA register, and counting it here made a click on "Critical findings" open advisories.
    vulns = [dict(zip(_V_KEYS, r)) for r in db.query(*(getattr(V, k) for k in _V_KEYS))
             .filter(V.tenant_id.in_(tenant_ids), V.template_type.is_(None), exclude_adhoc(db)).all()]
    from .sla_due import effective_due, sla_days
    _days = sla_days(db, tenant_ids)
    for v in vulns:   # overdue = past the EFFECTIVE due date (stored, else first detection + SLA days)
        v["due_date"] = effective_due(v["due_date"], v["discovered_at"], v["severity"], _days)
    links = [tuple(r) for r in db.query(L.vulnerability_id, L.asset_id).join(V, V.id == L.vulnerability_id)
             .join(A, A.id == L.asset_id)
             .filter(V.tenant_id.in_(tenant_ids), V.template_type.is_(None), *inventory_assets_only(A)).all()]
    ids = {a for _, a in links}
    assets = {i: (n, bool(f1) or bool(f2)) for i, n, f1, f2 in
              db.query(A.id, A.name, A.internet_facing, A.is_internet_facing)
              .filter(A.id.in_(ids), *inventory_assets_only(A)).all()} if ids else {}
    from grc.models import GRCDepartment as D, GRCVulnerabilityDepartmentAssignment as DA
    routed = db.query(DA.vulnerability_id, DA.department_id, D.name).join(D, D.id == DA.department_id) \
        .join(V, V.id == DA.vulnerability_id).filter(V.tenant_id.in_(tenant_ids)).all()
    dept_names = {d: n for _, d, n in routed}
    by_vuln: Dict[int, Set[int]] = {}
    for vid, d, _ in routed:
        by_vuln.setdefault(vid, set()).add(d)
    from grc.models import GRCUser as U, VulnerabilityMitigation as M
    mit_rows = {r[0] for r in db.query(M.vulnerability_id).join(V, V.id == M.vulnerability_id)
                .filter(V.tenant_id.in_(tenant_ids)).distinct().all()}
    who = {v["assigned_to"] for v in vulns if v.get("assigned_to")}
    names = {i: (n or f"User #{i}") for i, n in db.query(U.id, U.display_name).filter(U.id.in_(who)).all()} if who else {}
    if not distinct:
        return Basis(vulns, links, assets, {v["id"]: [v["id"]] for v in vulns}, vulns, links, by_vuln, dept_names,
                     mit_rows, names)
    real = [v for v in vulns if v["status"] not in NOT_A_FINDING_STATUSES + RETIRED_STATUSES]
    groups, _ = fold_distinct_vulns(db, [SimpleNamespace(**v) for v in real])
    id_groups = [g["ids"] for g in groups.values()]
    reps, rep_links = distinct_rows(real, id_groups, links, RESOLVED_STATUSES)
    rep_ids = {r["id"] for r in reps}
    members = {next(i for i in g if i in rep_ids): list(g) for g in id_groups if any(i in rep_ids for i in g)}
    depts = {rep: set().union(*(by_vuln.get(i, set()) for i in ids)) for rep, ids in members.items()}
    # a distinct finding is mitigated when any row it stands for carries a mitigation
    mitigated = {rep for rep, ids in members.items() if mit_rows.intersection(ids)}
    return Basis(reps, rep_links, assets, members, vulns, links, {k: v for k, v in depts.items() if v}, dept_names,
                 mitigated, names)


def raw_basis(basis: Basis) -> Basis:
    """The un-folded rows of a basis (one per stored row) - what the trend's "resolved" series counts."""
    depts: Dict[int, Set[int]] = {}
    for rep, ds in basis.depts.items():
        for i in basis.members.get(rep, [rep]):
            depts[i] = ds  # shortcut: a member inherits its group's departments; split per row if that ever matters
    mit = {i for rep in basis.mitigated for i in basis.members.get(rep, [rep])}  # same shortcut as depts
    return Basis(basis.raw_rows or basis.rows, basis.raw_links or basis.links, basis.assets,
                 depts=depts, dept_names=basis.dept_names, mitigated=mit, assignee_names=basis.assignee_names)


def first_detected(basis: Basis) -> Dict[int, datetime]:
    """row id -> the finding's FIRST detection: min(discovered_at or created_at) over every row it stands
    for. The same rule as the dashboard trend's "New" series."""
    raw = {r["id"]: r for r in (basis.raw_rows or basis.rows)}
    out: Dict[int, datetime] = {}
    for v in basis.rows:
        seen = [d for d in ((raw[i].get("discovered_at") or raw[i].get("created_at"))
                            for i in basis.members.get(v["id"], [v["id"]]) if i in raw) if d]
        if seen:
            out[v["id"]] = min(seen)
    return out


def split_csv(value: Optional[str]) -> Tuple[Set[str], Set[str]]:
    """'a,b' -> include {a,b}; '!a,!b' -> exclude {a,b}. Lower-cased, blanks dropped."""
    inc: Set[str] = set()
    exc: Set[str] = set()
    for part in (value or "").split(","):
        p = part.strip().lower()
        if p.startswith("!"):
            exc.update({p[1:].strip()} - {""})
        elif p:
            inc.add(p)
    return inc, exc


def _passes(value: str, pair: Tuple[Set[str], Set[str]]) -> bool:
    inc, exc = pair
    return (not inc or value in inc) and value not in exc


def match_findings(
    basis: Basis, now: datetime, resolved: Iterable[str], *,
    state: str = "open",                 # open | closed | all | =<exact status>
    severity: Optional[str] = None,      # csv, '!' negates: "critical,high" / "!info"
    age_min: Optional[int] = None, age_max: Optional[int] = None,   # whole days since discovered_at, inclusive
    kev: Optional[bool] = None, epss_min: Optional[float] = None,
    has_exploit: Optional[bool] = None, has_cve: Optional[bool] = None,
    internet_facing: Optional[bool] = None,
    source: Optional[str] = None,        # csv of raw sources ('manual' = no source)
    assessment: Optional[str] = None,    # csv of ASSESSMENTS keys
    asset: Optional[str] = None,         # csv of asset ids; 'none' = no managed asset link
    member_ids: Optional[Set[int]] = None,   # keep rows standing for at least one of these vuln ids
    search: Optional[str] = None, search_in: Optional[str] = None,  # csv of SEARCH_FIELDS (default: all)
    first_from: Optional[datetime] = None, first_to: Optional[datetime] = None,        # first detection, inclusive
    resolved_from: Optional[datetime] = None, resolved_to: Optional[datetime] = None,  # resolved_at, real findings only
    department: Optional[str] = None,    # csv of department ids; 'none' = routed to no department
    cve: Optional[str] = None,           # csv of exact CVE ids; 'none' = no CVE
    overdue: Optional[bool] = None,      # past due_date and still open
    exception: Optional[bool] = None,    # is_exception flag
    ai_pentest: Optional[bool] = None,   # source is an ai-pentest lane (the exec "pentest" section's rule)
    family: Optional[str] = None,        # ';'-separated plugin families (names contain commas); 'uncategorized' = none
    priority: Optional[str] = None,      # csv of PRIORITY_TIERS
    analysable: Optional[bool] = None,   # carries a CVE, a CWE or a CVSS vector (CTEM: "real vulnerability" vs informational)
    assignee: Optional[str] = None,      # csv of assigned user ids; 'none' = unassigned
    mitigated: Optional[bool] = None,    # at least one mitigation recorded
    has_patch_f: Optional[bool] = None,  # a vendor patch / fix on file (has_patch)
    epss_band: Optional[str] = None,     # csv of EPSS_BANDS keys
    enriched: Optional[bool] = None,     # any threat-intel signal landed (the threat-intel card's "enrichment coverage")
) -> List[Dict[str, Any]]:
    """Rows of `basis` passing every given filter. Pure: the same predicates the tiles are counted with."""
    closed = set(resolved)
    linked = _linked(basis)
    sev_f, src_f, asm_f, ast_f = split_csv(severity), split_csv(source), split_csv(assessment), split_csv(asset)
    dep_f, cve_f, pri_f = split_csv(department), split_csv(cve), split_csv(priority)
    asg_f, eb_f = split_csv(assignee), split_csv(epss_band)
    fam_f = {p.strip().lower() for p in (family or "").split(";") if p.strip()}
    first = first_detected(basis) if (first_from or first_to) else {}
    not_real = {"false_positive", "auto_closed_decommissioned"}   # dedup_count NOT_A_FINDING + RETIRED statuses
    needle = (search or "").strip().lower()
    fields = [f for f in split_csv(search_in)[0] if f in SEARCH_FIELDS] or list(SEARCH_FIELDS)

    def keep(v: Dict[str, Any]) -> bool:
        st = v["status"] or "open"
        if state == "open" and st in closed:
            return False
        if state == "closed" and st not in closed:
            return False
        if state.startswith("=") and st != state[1:]:
            return False
        if not _passes(sev_of(v["severity"]), sev_f):
            return False
        d = age_days(v["discovered_at"], now)
        if (age_min is not None and d < age_min) or (age_max is not None and d > age_max):
            return False
        if kev is not None and bool(v["kev_flag"]) != kev:
            return False
        if epss_min is not None and (v["epss_score"] or 0) < epss_min:
            return False
        if has_exploit is not None and (
                (v["public_exploit_count"] or 0) > 0 or (v["exploitdb_count"] or 0) > 0) != has_exploit:
            return False
        if has_cve is not None and bool(v["cve_id"]) != has_cve:
            return False
        on = linked.get(v["id"], set())
        if internet_facing is not None and any(basis.assets.get(a, ("", False))[1] for a in on) != internet_facing:
            return False
        if not _passes((v["source"] or "manual").lower(), src_f) or not _passes(assessment_of(v["source"]), asm_f):
            return False
        inc, exc = ast_f
        mine = {str(a) for a in on} or {"none"}
        if (inc and not (mine & inc)) or (mine & exc):
            return False
        if first_from or first_to:
            f0 = first.get(v["id"])
            if f0 is None or (first_from and f0 < first_from) or (first_to and f0 > first_to):
                return False
        if resolved_from or resolved_to:
            r0 = v.get("resolved_at")
            if r0 is None or st in not_real or (resolved_from and r0 < resolved_from) or (resolved_to and r0 > resolved_to):
                return False
        if department:
            mine_d = {str(d) for d in basis.depts.get(v["id"], ())} or {"none"}
            if (dep_f[0] and not (mine_d & dep_f[0])) or (mine_d & dep_f[1]):
                return False
        if cve and not _passes((v["cve_id"] or "none").lower(), cve_f):
            return False
        if overdue is not None and (bool(v.get("due_date")) and v["due_date"] < now and st not in closed) != overdue:
            return False
        if exception is not None and bool(v.get("is_exception")) != exception:
            return False
        if ai_pentest is not None and ("ai-pentest" in (v["source"] or "").lower()) != ai_pentest:
            return False
        if analysable is not None and any((v.get(k) or "").strip() for k in ("cve_id", "cwe_id", "cvss_vector")) != analysable:
            return False
        if fam_f and family_of(v) not in fam_f:
            return False
        if assignee and not _passes(str(v.get("assigned_to") or "none"), asg_f):
            return False
        if mitigated is not None and (v["id"] in basis.mitigated) != mitigated:
            return False
        if has_patch_f is not None and has_patch(v) != has_patch_f:
            return False
        if epss_band and not _passes(epss_band_of(v.get("epss_score")), eb_f):
            return False
        if enriched is not None and is_enriched(v) != enriched:
            return False
        if priority and not _passes(priority_tier(v.get("composite_priority")), pri_f):
            return False
        if member_ids is not None and not (set(basis.members.get(v["id"], [v["id"]])) & member_ids):
            return False
        if needle:
            hay = [str(v.get(f) or "") for f in fields if f != "asset"]
            if "asset" in fields:
                hay += [basis.assets.get(a, ("", False))[0] or "" for a in on]
            if not any(needle in h.lower() for h in hay):
                return False
        return True

    return [v for v in _candidates(basis, member_ids) if keep(v)]


def _linked(basis: Basis) -> Dict[int, Set[int]]:
    """row id -> managed asset ids, built once per basis (a shared basis answers many matches; read-only after)."""
    out = basis.__dict__.get("_linked")
    if out is None:
        out = {}
        for vid, aid in basis.links:
            out.setdefault(vid, set()).add(aid)
        basis.__dict__["_linked"] = out
    return out


def _candidates(basis: Basis, member_ids: Optional[Set[int]]) -> List[Dict[str, Any]]:
    """The rows keep() can accept: with member_ids only the rows standing for one of them (same order as basis.rows),
    so a one-finding number (a choke point, a counter naming its ids) does not walk the whole register."""
    if member_ids is None:
        return basis.rows
    pos = basis.__dict__.get("_row_of_member")
    if pos is None:   # vuln id -> index of the row standing for it (a row with no members entry stands for itself)
        pos = {}
        for i, v in enumerate(basis.rows):
            for m in basis.members.get(v["id"], [v["id"]]):
                pos.setdefault(m, set()).add(i)
        basis.__dict__["_row_of_member"] = pos
    return [basis.rows[i] for i in sorted({i for m in member_ids for i in pos.get(m, ())})]


# Cross-filter semantics (faceted counts): a breakdown ignores the filter on ITS OWN dimension, so a
# page filtered to severity=critical still shows every severity (the selected one highlighted) and each
# shown number equals the drill total for (page filters with that datum's keys overridden).
_OWN_KEYS = {
    "by_severity": ("severity",), "age_by_severity": ("severity", "age_min", "age_max"),
    "by_age": ("age_min", "age_max"), "internet_exposed": ("internet_facing",), "with_cve": ("has_cve",),
    "public_exploit": ("has_exploit",), "kev": ("kev",), "high_epss": ("epss_min",),
    "by_source": ("source", "assessment"),
}


def faceted_summary(basis: Basis, now: datetime, resolved: Iterable[str], **filters) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """(matching rows, tile numbers) for match_findings(**filters). The numbers have the shape of
    exec summarize()["findings"] plus `by_age`; each breakdown is counted with its own keys lifted."""
    from grc.modules.exec_dashboard.service import summarize
    resolved = list(resolved)

    def run(drop: Tuple[str, ...] = ()):
        rows = match_findings(basis, now, resolved, **{k: (None if k in drop else v) for k, v in filters.items()})
        keep = {r["id"] for r in rows}
        full = summarize(rows, [l for l in basis.links if l[0] in keep], basis.assets, None, now, resolved)
        out = full["findings"]
        out["by_age"] = {label: sum(out["age_by_severity"][s][label] for s in SEVS) for label, _, _ in AGE_BUCKETS}
        out["top_assets"] = full["top_assets"]   # rides along for the cross-filtered "Most exposed assets"
        return rows, out

    rows, out = run()
    if filters.get("asset") is not None:   # own dimension lifted, like every other breakdown
        out["top_assets"] = run(("asset",))[1]["top_assets"]
    lifted: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    for part, own in _OWN_KEYS.items():
        drop = tuple(k for k in own if filters.get(k) is not None)
        if drop:
            if drop not in lifted:
                lifted[drop] = run(drop)[1]
            out[part] = lifted[drop][part]
    return rows, out


def group_counts(rows: List[Dict[str, Any]], basis: Basis, by: str, now: datetime) -> List[Dict[str, Any]]:
    """[{key, label, count}] for one whitelisted dimension. `key` is the value that, sent back as that
    facet's filter, selects exactly the group (age -> 'min..max'). Largest first; severity / age keep
    their natural order. A finding on several assets counts once under each."""
    if by not in GROUP_BYS:
        raise ValueError(f"group_by must be one of {', '.join(GROUP_BYS)}")
    linked: Dict[int, Set[int]] = {}
    for vid, aid in basis.links:
        linked.setdefault(vid, set()).add(aid)
    out: Dict[str, Dict[str, Any]] = {}

    def add(key: str, label: str) -> None:
        out.setdefault(key, {"key": key, "label": label, "count": 0})["count"] += 1

    for v in rows:
        if by == "severity":
            s = sev_of(v["severity"])
            add(s, s.capitalize())
        elif by == "age":
            label, lo, hi = age_bucket(age_days(v["discovered_at"], now))
            add(f"{'' if lo is None else lo}..{'' if hi is None else hi}", label)
        elif by == "assessment":
            a = assessment_of(v["source"])
            add(a, ASSESSMENTS[a])
        elif by == "source":
            s = (v["source"] or "manual").lower()
            add(s, s)
        elif by == "status":
            s = v["status"] or "open"
            add(s, s.replace("_", " "))
        elif by == "department":
            mine = basis.depts.get(v["id"])
            for d in mine or ():
                add(str(d), basis.dept_names.get(d, f"Department #{d}"))
            if not mine:
                add("none", "No department")
        elif by == "cve":
            c = v["cve_id"]
            add((c or "none").lower(), c or "No CVE")
        elif by == "family":
            add(family_of(v), (v.get("plugin_family") or "Uncategorized").strip())
        elif by == "assignee":
            a = v.get("assigned_to")
            add(str(a or "none"), basis.assignee_names.get(a, f"User #{a}") if a else "Unassigned")
        elif by == "mitigated":
            m = v["id"] in basis.mitigated
            add("1" if m else "0", "With mitigations" if m else "Without mitigations")
        elif by == "epss_band":
            b = epss_band_of(v.get("epss_score"))
            add(b, EPSS_BANDS[b])
        elif by == "priority":
            t = priority_tier(v.get("composite_priority"))
            add(t, t.capitalize())
        else:  # asset
            on = linked.get(v["id"])
            for a in on or ():
                add(str(a), basis.assets.get(a, (f"Asset #{a}", False))[0])
            if not on:
                add("none", "No linked asset")
    if by == "severity":
        return [out[s] for s in SEVS if s in out]
    if by == "priority":
        return [out[t] for t in PRIORITY_TIERS if t in out]
    if by == "epss_band":
        return [out[t] for t in EPSS_BANDS if t in out]
    if by == "age":
        order = [f"{'' if lo is None else lo}..{'' if hi is None else hi}" for _, lo, hi in AGE_BUCKETS]
        return [out[k] for k in order if k in out]
    return sorted(out.values(), key=lambda g: (-g["count"], g["label"]))


def flow(basis: Basis, now: datetime, resolved: Iterable[str], days: int = 90, **filters) -> Dict[str, Any]:
    """Opened vs resolved per day over the last `days`, under the facet filters - the same rules as
    /dashboard/trends: "added" = DISTINCT findings by first detection (any status), "resolved" = stored
    rows by resolved_at (real findings only). Its own date windows are lifted from `filters`."""
    f = {k: v for k, v in filters.items() if k not in ("state", "first_from", "first_to", "resolved_from", "resolved_to")}
    # whole calendar days, so a bar / the total equals a day-granular drill (first=YYYY-MM-DD..YYYY-MM-DD)
    start = (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    first = first_detected(basis)
    added = match_findings(basis, now, resolved, state="all", first_from=start, first_to=end, **f)
    done = match_findings(raw_basis(basis), now, resolved, state="all", resolved_from=start, resolved_to=end, **f)
    per: Dict[str, List[int]] = {}
    d = start.date()
    while d <= end.date():
        per[d.isoformat()] = [0, 0]
        d += timedelta(days=1)
    for v in added:
        per[first[v["id"]].date().isoformat()][0] += 1
    for v in done:
        per[v["resolved_at"].date().isoformat()][1] += 1
    took = [(v["resolved_at"] - v["discovered_at"]).total_seconds() / 86400.0 for v in done if v.get("discovered_at")]
    return {
        "start_at": start.isoformat(), "end_at": end.isoformat(),
        "days": [{"date": k, "added": a, "resolved": r} for k, (a, r) in per.items()],
        "added": len(added), "resolved": len(done),
        "mttr_days": round(sum(took) / len(took), 1) if took else None,
    }


if __name__ == "__main__":  # pure self-check — no DB
    now_ = datetime(2026, 11, 27, 12, 0)
    R = lambda i, sev, days, **kw: {  # noqa: E731
        "id": i, "severity": sev, "status": kw.get("status", "open"), "source": kw.get("src"),
        "discovered_at": now_ - timedelta(days=days), "kev_flag": kw.get("kev", False),
        "public_exploit_count": kw.get("poc"), "exploitdb_count": None, "epss_score": kw.get("epss"),
        "cve_id": kw.get("cve"), "affected_host": None, "title": kw.get("title", f"t{i}"), "vuln_id": f"V-{i}"}
    b = Basis([R(1, "Critical", 10, cve="CVE-1", kev=True, epss=0.5), R(2, "high", 7, src="ai-pentest:zap"),
               R(3, "weird", 91, status="closed"), R(4, "critical", 31, src="ai-pentest:pentestgpt", poc=1)],
              [(1, 10), (2, 11)], {10: ("web-01", True), 11: ("db-01", False)})
    m = lambda **f: [r["id"] for r in match_findings(b, now_, ["closed"], **f)]  # noqa: E731
    assert m() == [1, 2, 4] and m(state="all") == [1, 2, 3, 4] and m(state="closed") == [3]
    assert m(severity="critical") == [1, 4] and m(severity="!critical") == [2]
    assert m(age_min=8, age_max=30) == [1] and m(age_max=7) == [2] and m(age_min=91, state="all") == [3]
    assert m(kev=True) == [1] and m(epss_min=0.1) == [1] and m(has_exploit=True) == [4] and m(has_cve=False) == [2, 4]
    assert m(internet_facing=True) == [1] and m(asset="11") == [2] and m(asset="none") == [4] and m(asset="!10") == [2, 4]
    assert m(assessment="penetration_test") == [4] and m(source="manual") == [1] and m(search="WEB-0") == [1]
    assert m(search="web", search_in="title") == []
    assert [g["count"] for g in group_counts(b.rows, b, "age", now_)] == [1, 1, 1, 1]
    assert group_counts(b.rows, b, "severity", now_)[0] == {"key": "critical", "label": "Critical", "count": 2}
    assert m(first_from=now_ - timedelta(days=10), first_to=now_) == [1, 2] and m(cve="cve-1") == [1] and m(cve="none") == [2, 4]
    b.depts = {1: {7}}
    assert m(department="7") == [1] and m(department="none") == [2, 4] and m(ai_pentest=True) == [2, 4]
    fl = flow(b, now_, ["closed"], 30)
    b.rows[0]["plugin_family"], b.rows[0]["composite_priority"] = "Web Servers", 9.5
    assert m(family="web servers") == [1] and m(family="uncategorized") == [2, 4] and m(priority="critical") == [1] and m(priority="unscored") == [2, 4]
    assert [(g["key"], g["count"]) for g in group_counts(b.rows, b, "priority", now_)] == [("critical", 1), ("unscored", 3)]
    assert fl["added"] == 2 and fl["resolved"] == 0 and sum(x["added"] for x in fl["days"]) == 2
    b.rows[0]["assigned_to"], b.rows[0]["epss_score"], b.mitigated = 5, 0.6, {2}
    assert m(assignee="5") == [1] and m(assignee="none") == [2, 4] and m(mitigated=True) == [2] and m(mitigated=False) == [1, 4]
    assert m(epss_band="very_high") == [1] and epss_band_of(0.0) == "negligible" and epss_band_of(0.005) == "low"
    assert [(g["key"], g["count"]) for g in group_counts(b.rows, b, "mitigated", now_)] == [("0", 3), ("1", 1)]
    assert 1 in m(enriched=True) and set(m(enriched=True)) | set(m(enriched=False)) == {1, 2, 4}
    print("finding_basis self-check OK")
