"""Advisory applicability cross-check.

Answers the question an advisory raises: *which of our assets does this
affect?* The answer comes from DETECTED FINDINGS in the vulnerability register
— the store of record for "which CVEs are on asset X" — not from the installed-
software / CPE inventory.

An asset is **affected** by an advisory CVE when a real register finding for
that exact CVE exists on it: an open ``Vulnerability`` finding row
(``template_type`` NULL, cve_id) linked to the inventory asset via
``VulnerabilityAssetLink`` — i.e. a pentest scan, a connector/Nessus sync, or a
manual entry; the same rows the asset's open-findings drill lists. The Pentest page writes into this same register, so
advisory → register is the one source of truth.

Matching is run against a **scope** of assets the operator chooses: all assets
we have scan data for (default), a saved CTEM scope, or a hand-picked set.
Match-only: the advisory records applicability against the real finding and
never writes its own rows into the register, so advisory CVEs can't inflate it.

A second, weaker basis is recorded as verdict ``possible`` ("possibly affected"):
the asset has the advisory's product installed at a version inside the stated
range, but no finding names the CVE yet. When the advisory states no usable
version range, only advisories published in the last ``RECENT_DAYS`` count, so
an old bulletin does not flag every install of a product. ``possible`` never adds
to ``asset_affected_count`` (owner decision, 30 Nov 2026).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from ...models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.vuln_management._adhoc_filter import inventory_assets_only
from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
from .models import Advisory, AdvisoryAssetApplicability, AdvisoryCve


def _still_open():
    """A closed / false-positive finding no longer makes an asset 'affected'."""
    return or_(Vulnerability.status.is_(None), Vulnerability.status.notin_(RESOLVED_STATUSES))

logger = logging.getLogger(__name__)

_CVE = re.compile(r"CVE-\d{4}-\d+", re.I)


def _cves_in(text: Optional[str]) -> Set[str]:
    """Every CVE id in a finding's cve_id field, upper-cased: tolerates case, spaces and "CVE-1, CVE-2"."""
    return {c.upper() for c in _CVE.findall(text or "")}


def _register_links(db: Session, tenant_id: int, *cols):
    """(finding, asset) links on the register's own basis: a finding row (template_type IS NULL, so
    advisory/NCA-template rows and their back-links are out) on an inventory asset (ad-hoc pentest
    targets are out) — as assets_router._open_finding_pairs + _adhoc_filter.inventory_assets_only."""
    return (db.query(*cols)
            .join(Vulnerability, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
            .filter(Vulnerability.tenant_id == tenant_id, Vulnerability.template_type.is_(None),
                    *inventory_assets_only(ITAsset)))


def _cve_like(cve_ids: Iterable[str]):
    """SQL pre-filter for fields that may hold the CVE among others; exactness is checked by _cves_in."""
    return or_(*(Vulnerability.cve_id.ilike(f"%{c}%") for c in cve_ids))


def _default_scope_ids(db: Session, tenant_id: int) -> Set[int]:
    """Inventory assets with at least one register finding — the ones we actually
    have scan/connector data for. The default match universe."""
    return {r[0] for r in _register_links(db, tenant_id, VulnerabilityAssetLink.asset_id).distinct().all()}


def _register_finding_details(
    db: Session, tenant_id: int, cve_id: str, scope_ids: Set[int]
) -> List[Dict[str, Any]]:
    """Per-asset register-finding detail for one CVE within scope: asset_id, the
    backing Vulnerability id (for the register link) and its severity. Same basis
    as ``_finding_assets_by_cve``."""
    want = (cve_id or "").strip().upper()
    if not want or not scope_ids:
        return []
    rows = (
        _register_links(db, tenant_id, VulnerabilityAssetLink.asset_id, Vulnerability.id,
                        Vulnerability.severity, Vulnerability.cve_id)
        .filter(_cve_like([want]), VulnerabilityAssetLink.asset_id.in_(scope_ids), _still_open())
        .distinct()
        .all()
    )
    return [{"asset_id": r[0], "vulnerability_id": r[1], "severity": r[2]} for r in rows if want in _cves_in(r[3])]


RECENT_DAYS = 30  # unversioned advisories older than this never make an asset "possibly affected"
# One word naming a platform or family, not a product ("Windows" alone would flag every PC):
# these match only with a version range to check.
GENERIC_PRODUCTS = frozenset({"windows", "office", "server", "linux", "kernel", "core", "framework",
                              "client", "agent", "firmware", "macos", "ios", "android"})

_CMP = re.compile(r"(<=|>=|<|>|==|=)\s*v?(\d+(?:\.\d+)*)")
_BEFORE = re.compile(r"(?:prior to|before|earlier than|below|older than)\s+v?(\d+(?:\.\d+)*)", re.I)
_UPTO = re.compile(r"v?(\d+(?:\.\d+)*)\s*(?:and|or)\s*(?:earlier|older|prior|below)|(?:through|up to)\s+v?(\d+(?:\.\d+)*)", re.I)
_LINE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)*)\.x\b", re.I)
_NUM = re.compile(r"\d+(?:\.\d+)*")


def _vtuple(v: str) -> Optional[Tuple[int, ...]]:
    m = _NUM.search(v or "")
    return tuple(int(x) for x in m.group(0).split(".")) if m else None


def parse_range(text: Optional[str]) -> List[Tuple[str, Tuple[int, ...]]]:
    """Free-text affected versions -> [(op, version)] all of which must hold.
    "< 4.17.21", ">= 2.0, < 2.3.1", "versions prior to 8.2.35", "7.0 and earlier".
    Release lines "22.x, 24.x" become ("~", line) and are any-of, not all-of.
    [] when nothing usable is stated."""
    t = text or ""
    out = [(op.replace("==", "="), _vtuple(v)) for op, v in _CMP.findall(t)]
    out += [("<", _vtuple(v)) for v in _BEFORE.findall(t)]
    out += [("<=", _vtuple(a or b)) for a, b in _UPTO.findall(t)]
    out += [("~", _vtuple(v)) for v in _LINE.findall(t)]
    return [(op, v) for op, v in out if v]


def _cmp(a: Tuple[int, ...], b: Tuple[int, ...]) -> int:
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a > b) - (a < b)


_OPS = {"<": lambda c: c < 0, "<=": lambda c: c <= 0, ">": lambda c: c > 0,
        ">=": lambda c: c >= 0, "=": lambda c: c == 0}


def in_range(installed: str, rng: List[Tuple[str, Tuple[int, ...]]]) -> Optional[bool]:
    """True/False when the installed version can be compared, None when it can't."""
    iv = _vtuple(installed)
    if iv is None or not rng:
        return None
    lines = [v for op, v in rng if op == "~"]  # installed is on any one of the listed release lines
    return (all(_OPS[op](_cmp(iv, v)) for op, v in rng if op != "~")
            and (not lines or any(iv[:len(v)] == v for v in lines)))


def _software_index(db: Session, tenant_id: int,
                    scope: Optional[Set[int]]) -> Dict[str, List[Tuple[int, str, str]]]:
    """product (lower, no version/arch noise) -> [(asset_id, installed name, version)].
    A package is also indexed without a leading publisher word ("Google Chrome" by
    Google -> "chrome") since feeds name the bare product."""
    from ..global_search.data import product_of

    idx: Dict[str, List[Tuple[int, str, str]]] = {}
    q = db.query(ITAsset.id, ITAsset.detected_software_json).filter(ITAsset.tenant_id == tenant_id)
    for aid, sw in q.all():
        if scope is not None and aid not in scope:
            continue
        for p in sw if isinstance(sw, list) else ():
            if not isinstance(p, dict) or not p.get("name"):
                continue
            name, ver = str(p["name"]), str(p.get("version") or "")
            prod = product_of(name)
            if not prod:
                continue
            keys = {prod}
            first, _, rest = prod.partition(" ")
            if rest and str(p.get("publisher") or "").lower().startswith(first):
                keys.add(rest)
            for k in keys:
                idx.setdefault(k, []).append((aid, name, ver))
    return idx


def _possible_assets(cve: AdvisoryCve, published: Optional[datetime], now: datetime,
                     sw_index: Dict[str, List[Tuple[int, str, str]]]) -> Dict[int, Dict[str, Any]]:
    """asset_id -> evidence for the product+version basis."""
    from ..global_search.data import product_of

    want = product_of(cve.affected_product or "")
    rng = parse_range(cve.affected_versions)
    # "RARLAB WinRAR" (KEV names the vendor) also matches an install called just "WinRAR"
    bare = want.partition(" ")[2]
    keys = [k for k in dict.fromkeys((want, bare))
            if len(k) >= 3 and k in sw_index and (rng or k not in GENERIC_PRODUCTS)]
    if not keys:
        return {}
    recent = published is not None and published >= now - timedelta(days=RECENT_DAYS)
    out: Dict[int, Dict[str, Any]] = {}
    for aid, name, ver in (row for k in keys for row in sw_index[k]):
        if aid in out:
            continue
        hit = in_range(ver, rng)
        if hit is False or (hit is None and not recent):
            continue
        installed = f"{name} {ver}".strip()
        reason = (f"{installed} is installed, inside the affected range {cve.affected_versions}" if hit
                  else f"{installed} is installed; the advisory states no version range we can check")
        out[aid] = {"cve": cve.cve_id, "basis": "product+version" if hit else "product",
                    "product": cve.affected_product, "installed": installed,
                    "range": cve.affected_versions, "reason": reason}
    return out


def _finding_assets_by_cve(db: Session, tenant_id: int, scope: Set[int],
                           cve_ids: Optional[Iterable[str]] = None) -> Dict[str, Set[int]]:
    """CVE (upper) -> in-scope assets with an open
    real finding for it. One query for every advisory instead of one per CVE."""
    want = None if cve_ids is None else {c.strip().upper() for c in cve_ids if c and c.strip()}
    if not scope or want == set():
        return {}
    q = (_register_links(db, tenant_id, Vulnerability.cve_id, VulnerabilityAssetLink.asset_id)
         .filter(Vulnerability.cve_id.isnot(None), _still_open()))
    if want is not None:
        q = q.filter(_cve_like(want))
    out: Dict[str, Set[int]] = {}
    for field, aid in q.distinct().all():
        if aid in scope:
            for cve in _cves_in(field):
                if want is None or cve in want:
                    out.setdefault(cve, set()).add(aid)
    return out


def _apply(db: Session, advisory: Advisory, scope: Set[int], hits: Dict[str, Set[int]],
           sw_index, now: datetime, existing: Dict[int, Set[Tuple[int, str]]]) -> Dict[str, Any]:
    """Write this advisory's verdict rows (only where they changed) and its rollup."""
    affected_all: Set[int] = set()
    rewrote = False
    possible_all: Set[int] = set()
    per_cve: List[Dict[str, Any]] = []
    for cve in advisory.cves:
        found = hits.get((cve.cve_id or "").strip().upper(), set())
        maybe = {a: ev for a, ev in _possible_assets(cve, advisory.published_at, now, sw_index).items()
                 if a not in found}
        want = {(a, "affected") for a in found} | {(a, "possible") for a in maybe}
        if want != existing.get(cve.id, set()):
            rewrote = True
            (db.query(AdvisoryAssetApplicability)
             .filter(AdvisoryAssetApplicability.advisory_cve_id == cve.id)
             .delete(synchronize_session=False))
            for a in found:
                db.add(AdvisoryAssetApplicability(
                    tenant_id=advisory.tenant_id, advisory_cve_id=cve.id, asset_id=a, verdict="affected",
                    evidence={"cve": cve.cve_id, "matched": True, "source": "register-finding",
                              "basis": "cve-finding", "reason": f"An open finding for {cve.cve_id} is on this asset"},
                    checked_at=now))
            for a, ev in maybe.items():
                db.add(AdvisoryAssetApplicability(
                    tenant_id=advisory.tenant_id, advisory_cve_id=cve.id, asset_id=a, verdict="possible",
                    evidence=ev, checked_at=now))
        affected_all |= found
        possible_all |= set(maybe)
        per_cve.append({"cve_id": cve.cve_id, "evaluated": True, "affected": len(found),
                        "possible": len(maybe), "not_affected": len(scope) - len(found)})

    possible_all -= affected_all
    before = (advisory.asset_affected_count or 0, advisory.asset_possible_count or 0)
    advisory.asset_affected_count = len(affected_all)
    advisory.asset_possible_count = len(possible_all)
    advisory.asset_total_count = len(scope)  # assets checked
    # Only move an auto/neutral status: never override a manual 'resolved', and never a
    # 'pending' one, which waits for a person to confirm it (guardrail #10).
    if advisory.status in ("open", "not_applicable"):
        advisory.status = "open" if (affected_all or possible_all) else "not_applicable"
    return {
        "advisory_id": advisory.id,
        "status": advisory.status,
        "asset_affected_count": advisory.asset_affected_count,
        "asset_possible_count": advisory.asset_possible_count,
        "asset_total_count": advisory.asset_total_count,
        "evaluated_any": True,
        "per_cve": per_cve,
        # which assets, not only how many: A fixed + B newly hit keeps the count but is a change
        "changed": rewrote or before != (advisory.asset_affected_count, advisory.asset_possible_count),
        "newly_affected": before[0] == 0 and advisory.asset_affected_count > 0,
    }


def _existing_rows(db: Session, cve_pks: List[int]) -> Dict[int, Set[Tuple[int, str]]]:
    out: Dict[int, Set[Tuple[int, str]]] = {}
    for i in range(0, len(cve_pks), 5000):
        rows = (db.query(AdvisoryAssetApplicability.advisory_cve_id, AdvisoryAssetApplicability.asset_id,
                         AdvisoryAssetApplicability.verdict)
                .filter(AdvisoryAssetApplicability.advisory_cve_id.in_(cve_pks[i:i + 5000])).all())
        for cid, aid, verdict in rows:
            out.setdefault(cid, set()).add((aid, verdict))
    return out


def recheck_advisory(
    advisory: Advisory, db: Session, scope_ids: Optional[Set[int]] = None
) -> Dict[str, Any]:
    """Recompute which assets this advisory affects (open finding for the CVE) and
    which it possibly affects (product+version installed), refresh the rollup, and
    return a summary. Caller commits.

    ``scope_ids`` None -> the default scope (every asset with a real finding) for
    findings, and every asset for installed software. The match always runs (no NVD
    gate), so an advisory with no match honestly resolves to not_applicable.
    """
    scope = scope_ids if scope_ids is not None else _default_scope_ids(db, advisory.tenant_id)
    now = datetime.utcnow()
    hits = _finding_assets_by_cve(db, advisory.tenant_id, scope, [c.cve_id for c in advisory.cves if c.cve_id])
    sw = _software_index(db, advisory.tenant_id, scope_ids)
    out = _apply(db, advisory, scope, hits, sw, now, _existing_rows(db, [c.id for c in advisory.cves]))
    db.flush()
    return out


def recheck_all(db: Session, tenant_id: int) -> Dict[str, Any]:
    """Re-check every confirmed advisory of a tenant in bulk (pending ones wait for a
    person). Three estate queries, then per-advisory writes only where the answer
    changed. Caller commits."""
    now = datetime.utcnow()
    scope = _default_scope_ids(db, tenant_id)
    hits = _finding_assets_by_cve(db, tenant_id, scope)
    sw = _software_index(db, tenant_id, None)
    advisories = (db.query(Advisory).options(selectinload(Advisory.cves))
                  .filter(Advisory.tenant_id == tenant_id,
                          or_(Advisory.status.is_(None), Advisory.status != "pending")).all())
    existing = _existing_rows(db, [c.id for a in advisories for c in a.cves])
    changed: List[Dict[str, Any]] = []
    affected = 0
    for a in advisories:
        r = _apply(db, a, scope, hits, sw, now, existing)
        affected += 1 if a.asset_affected_count else 0
        if r["changed"]:
            changed.append(r)
    db.flush()
    return {"advisories": len(advisories), "affected": affected, "changed": changed,
            "newly_affected": [r["advisory_id"] for r in changed if r["newly_affected"]]}
