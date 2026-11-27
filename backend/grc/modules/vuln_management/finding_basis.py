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
from datetime import datetime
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
GROUP_BYS = ("severity", "age", "assessment", "source", "status", "asset")
SEARCH_FIELDS = ("title", "cve_id", "vuln_id", "affected_host", "asset")

_V_KEYS = ("id", "severity", "status", "source", "discovered_at", "kev_flag", "public_exploit_count",
           "exploitdb_count", "epss_score", "cve_id", "affected_host", "nvd_last_synced_at", "public_exploit_synced_at",
           "title", "affected_url", "affected_component",  # these three: the register's dedup key
           "vuln_id")


def sev_of(s: Optional[str]) -> str:
    s = (s or "").strip().lower()
    return s if s in SEVS else "info"


def age_days(discovered_at: Optional[datetime], now: datetime) -> int:
    return (now - discovered_at).days if discovered_at else 0


def age_bucket(days: int) -> Tuple[str, Optional[int], Optional[int]]:
    return next(b for b in AGE_BUCKETS if b[2] is None or days <= b[2])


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


def load_basis(db, tenant_ids: List[int], *, distinct: bool = True) -> Basis:
    """Load the tenant's findings on the dashboard basis. Inventory only (exclude_adhoc; links to managed,
    credentialed assets). distinct=True folds rows into DISTINCT findings by dedup_key over REAL findings
    (no false positives / retired-asset closures) — exactly what the exec headline counts."""
    from grc.models import ITAsset as A, Vulnerability as V, VulnerabilityAssetLink as L
    from grc.modules.exec_dashboard.service import distinct_rows
    from ._adhoc_filter import exclude_adhoc, inventory_assets_only, not_uncredentialed
    from .dedup_count import NOT_A_FINDING_STATUSES, RESOLVED_STATUSES, RETIRED_STATUSES, fold_distinct_vulns

    if not tenant_ids:
        return Basis([], [], {})
    vulns = [dict(zip(_V_KEYS, r)) for r in db.query(*(getattr(V, k) for k in _V_KEYS))
             .filter(V.tenant_id.in_(tenant_ids), exclude_adhoc(db)).all()]
    links = [tuple(r) for r in db.query(L.vulnerability_id, L.asset_id).join(V, V.id == L.vulnerability_id)
             .join(A, A.id == L.asset_id)
             .filter(V.tenant_id.in_(tenant_ids), *inventory_assets_only(A), *not_uncredentialed(A)).all()]
    ids = {a for _, a in links}
    assets = {i: (n, bool(f1) or bool(f2)) for i, n, f1, f2 in
              db.query(A.id, A.name, A.internet_facing, A.is_internet_facing)
              .filter(A.id.in_(ids), *inventory_assets_only(A), *not_uncredentialed(A)).all()} if ids else {}
    if not distinct:
        return Basis(vulns, links, assets, {v["id"]: [v["id"]] for v in vulns}, vulns, links)
    real = [v for v in vulns if v["status"] not in NOT_A_FINDING_STATUSES + RETIRED_STATUSES]
    groups, _ = fold_distinct_vulns(db, [SimpleNamespace(**v) for v in real])
    id_groups = [g["ids"] for g in groups.values()]
    reps, rep_links = distinct_rows(real, id_groups, links, RESOLVED_STATUSES)
    rep_ids = {r["id"] for r in reps}
    members = {next(i for i in g if i in rep_ids): list(g) for g in id_groups if any(i in rep_ids for i in g)}
    return Basis(reps, rep_links, assets, members, vulns, links)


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
) -> List[Dict[str, Any]]:
    """Rows of `basis` passing every given filter. Pure: the same predicates the tiles are counted with."""
    closed = set(resolved)
    linked: Dict[int, Set[int]] = {}
    for vid, aid in basis.links:
        linked.setdefault(vid, set()).add(aid)
    sev_f, src_f, asm_f, ast_f = split_csv(severity), split_csv(source), split_csv(assessment), split_csv(asset)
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
        if member_ids is not None and not (set(basis.members.get(v["id"], [v["id"]])) & member_ids):
            return False
        if needle:
            hay = [str(v.get(f) or "") for f in fields if f != "asset"]
            if "asset" in fields:
                hay += [basis.assets.get(a, ("", False))[0] or "" for a in on]
            if not any(needle in h.lower() for h in hay):
                return False
        return True

    return [v for v in basis.rows if keep(v)]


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
        out = summarize(rows, [l for l in basis.links if l[0] in keep], basis.assets, None, now, resolved)["findings"]
        out["by_age"] = {label: sum(out["age_by_severity"][s][label] for s in SEVS) for label, _, _ in AGE_BUCKETS}
        return rows, out

    rows, out = run()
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
        else:  # asset
            on = linked.get(v["id"])
            for a in on or ():
                add(str(a), basis.assets.get(a, (f"Asset #{a}", False))[0])
            if not on:
                add("none", "No linked asset")
    if by == "severity":
        return [out[s] for s in SEVS if s in out]
    if by == "age":
        order = [f"{'' if lo is None else lo}..{'' if hi is None else hi}" for _, lo, hi in AGE_BUCKETS]
        return [out[k] for k in order if k in out]
    return sorted(out.values(), key=lambda g: (-g["count"], g["label"]))


if __name__ == "__main__":  # pure self-check — no DB
    from datetime import timedelta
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
    print("finding_basis self-check OK")
