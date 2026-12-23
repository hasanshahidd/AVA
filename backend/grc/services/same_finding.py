"""One finding per asset + CVE, whichever source reports it (owner rule 2026-12-22).

Every source (CAIVA's agent / agentless matchers, Nessus / Rapid7 syncs, connectors) keeps its own stable
vuln_id, but a CVE already on the asset from another source is NOT written again: the new source is added to
the existing finding's `seen_by` (first / last seen, its own id, severity, CVSS). A finding that turns up on a
second row anyway (two writers at the same moment, a host linked to its asset later, rows from before this
rule) is folded into the kept row by `merge_asset`: the folded row is closed (closed_by "DEDUP", so every
existing open / closed count already treats it right) and points at the row it went into, so its source's
next sighting lands there too (`resolve_merged`).

Closing: a source's re-scan that no longer sees a finding closes it only when no other source saw it at or
after that scan started (`others_present`); a source that stops seeing a finding it only joined releases it
(`release_unseen`) and closes it when nobody else saw it since. A sighting newer than the close reopens a
fixed-closed finding (decided states, accepted / false positive, are never reopened).

`row.last_seen` stays the owning source's own sighting (its closure math depends on it); the other sources'
sightings live only in `seen_by`.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

MERGED_BY = "DEDUP"
REOPENABLE = {"auto_closed_fixed", "remediated", "resolved", "verified", "closed"}
_CVE = re.compile(r"CVE-\d{4}-\d{4,}", re.IGNORECASE)


def norm_cve(value: Any) -> Optional[str]:
    """'cve-2023-1234 ' / 'CVE-2023-1234,CVE-...' -> 'CVE-2023-1234' (the first one); None when there is none."""
    m = _CVE.search(str(value or ""))
    return m.group(0).upper() if m else None


def norm_cves(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for v in values or ():
        for m in _CVE.findall(str(v or "")):
            c = m.upper()
            if c not in out:
                out.append(c)
    return out


def source_key(source: Any, connection_id: Any = None) -> str:
    """The source a sighting came from: 'nessus#3' (a scanner connection), 'agent:winrecon', 'connector:defender'."""
    base = str(source or "unknown")
    return f"{base}#{connection_id}" if connection_id else base


def row_key(v) -> str:
    src = getattr(v, "source", None) or ("upload" if getattr(v, "report_id", None) else "manual")
    return source_key(src, getattr(v, "connection_id", None))


def _iso(at: Optional[datetime]) -> Optional[str]:
    return at.isoformat() if isinstance(at, datetime) else None


def _when(s: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(s)) if s else None
    except ValueError:
        return None


def _put(v, key: str, *, seen_at: Optional[datetime], vuln_id: Optional[str] = None, severity: Any = None,
         cvss: Any = None, cves: Iterable[str] = ()) -> None:
    entries = dict(getattr(v, "seen_by", None) or {})
    old = dict(entries.get(key) or {})
    last = _when(old.get("last_seen"))
    if seen_at and (last is None or seen_at > last):
        last = seen_at
    entry = {**old, "first_seen": old.get("first_seen") or _iso(seen_at), "last_seen": _iso(last), "present": True}
    entry.pop("gone_at", None)
    for k, val in (("vuln_id", vuln_id), ("severity", severity), ("cvss", cvss)):
        if val not in (None, ""):
            entry[k] = val
    cl = norm_cves(cves)
    if cl:
        entry["cves"] = cl
    entries[key] = entry
    v.seen_by = entries  # a new dict, so the JSON column is marked dirty


def stamp_own(v, *, seen_at: Optional[datetime] = None, cves: Iterable[str] = ()) -> None:
    """The owning source wrote / re-saw its own row: list it in seen_by too (what the register shows)."""
    _put(v, row_key(v), seen_at=seen_at or getattr(v, "last_seen", None) or datetime.utcnow(),
         vuln_id=getattr(v, "vuln_id", None), severity=getattr(v, "severity", None),
         cvss=getattr(v, "cvss_score", None), cves=cves)


def attach(v, key: str, *, seen_at: Optional[datetime] = None, vuln_id: Optional[str] = None, severity: Any = None,
           cvss: Any = None, cves: Iterable[str] = ()) -> bool:
    """Another source sees this finding: add it to seen_by; reopen a fixed-closed finding when the sighting is
    newer than the close. Returns True when it reopened."""
    seen_at = seen_at or datetime.utcnow()
    _put(v, key, seen_at=seen_at, vuln_id=vuln_id, severity=severity, cvss=cvss, cves=cves)
    if (v.status or "").strip() not in REOPENABLE:
        return False
    decided = getattr(v, "closed_at", None) or getattr(v, "resolved_at", None)
    if decided is not None and seen_at <= decided:
        return False
    was = v.status
    v.status = "open"
    v.reopened_at = datetime.utcnow()
    v.reopen_count = (getattr(v, "reopen_count", 0) or 0) + 1
    for col in ("closed_at", "resolved_at", "closed_by", "closure_evidence"):
        setattr(v, col, None)
    v.scanner_status = "present"
    note = f"[{datetime.utcnow():%Y-%m-%d %H:%M} UTC] Reopened: {key} still reports this finding (was '{was}')."
    v.resolution_notes = f"{v.resolution_notes}\n\n{note}" if v.resolution_notes else note
    return True


def others_present(v, own_key: str, since: datetime) -> bool:
    """Did any source other than `own_key` see this finding at or after `since` (the closing scan's start)?"""
    for key, e in (getattr(v, "seen_by", None) or {}).items():
        # the row's own sighting under an earlier source name (a writer re-labelled it) is not another source
        if key == own_key or not (e or {}).get("present") or e.get("vuln_id") == getattr(v, "vuln_id", None):
            continue
        last = _when(e.get("last_seen"))
        if last is not None and last >= since:
            return True
    return False


def is_merged(v) -> bool:
    return getattr(v, "closed_by", None) == MERGED_BY


def resolve_merged(db, v):
    """A row folded into another -> the row it went into (None when that row is gone)."""
    from grc.models import Vulnerability
    seen = set()
    while v is not None and is_merged(v) and v.id not in seen:
        seen.add(v.id)
        target = (getattr(v, "closure_evidence", None) or {}).get("merged_into")
        v = db.get(Vulnerability, target) if target else None
    return v


def _asset_rows(db, tenant_id: int, asset_id: int) -> List[Any]:
    from sqlalchemy import or_
    from grc.models import Vulnerability as V, VulnerabilityAssetLink as L
    return (db.query(V).join(L, L.vulnerability_id == V.id)
            .filter(L.asset_id == asset_id, V.tenant_id == tenant_id,
                    or_(V.closed_by.is_(None), V.closed_by != MERGED_BY))
            .order_by(V.id).all())


def _open_rows(db, tenant_id: int, asset_id: int, cve: Optional[str] = None) -> List[Any]:
    """Still-open, unfolded findings of this asset that belong to it alone, oldest first. A row linked to
    several assets (a CVE-level match) is never folded: its sightings would mix machines."""
    from sqlalchemy import func, or_
    from grc.models import Vulnerability as V, VulnerabilityAssetLink as L
    from grc.modules.pentest.service import _CLOSED_STATUSES
    q = (db.query(V).join(L, L.vulnerability_id == V.id)
         .filter(L.asset_id == asset_id, V.tenant_id == tenant_id, V.cve_id.isnot(None),
                 V.status.notin_(tuple(_CLOSED_STATUSES)), or_(V.closed_by.is_(None), V.closed_by != MERGED_BY)))
    if cve:
        q = q.filter(V.cve_id.ilike(f"%{cve}%"))
    rows = q.order_by(V.id).all()
    if not rows:
        return rows
    shared = {i for i, n in db.query(L.vulnerability_id, func.count(L.id))
              .filter(L.vulnerability_id.in_([r.id for r in rows])).group_by(L.vulnerability_id).all() if n > 1}
    return [r for r in rows if r.id not in shared and (cve is None or norm_cve(r.cve_id) == cve)]


def _fold_plan(rows: List[Any]) -> List[tuple]:
    """(dup, keep) pairs: per CVE, every other source's row goes into the kept one. Two rows of ONE source
    stay apart: that is the source naming the CVE in two places (two packages), each fixed on its own."""
    groups: Dict[str, List[Any]] = {}
    for v in rows:
        groups.setdefault(norm_cve(v.cve_id), []).append(v)
    plan = []
    for cve, group in groups.items():
        if cve and len(group) > 1:
            keep, *rest = sorted(group, key=_keep_order)
            plan += [(dup, keep) for dup in rest if row_key(dup) != row_key(keep)]
    return plan


def _fold_rows(rows: List[Any]) -> int:
    plan = _fold_plan(rows)
    for dup, keep in plan:
        fold(dup, keep)
    return len(plan)


def settle(db, v, asset_id: int):
    """Right after a source wrote `v` and linked it to the asset: list the source in seen_by, then fold it with
    any other open row of the same CVE on that asset. Returns the row the finding lives on now."""
    if v is None:
        return v
    if is_merged(v):  # this source's row was folded earlier: its new sighting lands on the kept row
        target = resolve_merged(db, v)
        if target is not None:
            attach(target, row_key(v), seen_at=v.last_seen, vuln_id=v.vuln_id, severity=v.severity,
                   cvss=v.cvss_score)
        return target or v
    stamp_own(v)
    cve = norm_cve(v.cve_id)
    if not cve:
        return v
    db.flush()
    rows = _open_rows(db, v.tenant_id, asset_id, cve)
    if v not in rows or len(rows) < 2:
        return v
    _fold_rows(rows)
    db.flush()
    return v if not is_merged(v) else resolve_merged(db, v)


def _keep_order(v) -> tuple:
    """The row to keep comes first: a human is on it, then open, then the oldest."""
    worked = bool(getattr(v, "assigned_to", None)) or (v.status or "") in ("in_progress", "pending_verification")
    return (not worked, (v.status or "open") != "open", v.id)


def fold(dup, target) -> None:
    """Fold `dup` into `target`: its sources join target.seen_by, dup is closed as merged."""
    if row_key(target) not in (target.seen_by or {}):  # a row from before seen_by: list its own source first
        stamp_own(target)
    for key, e in (getattr(dup, "seen_by", None) or {}).items():
        if (e or {}).get("present"):
            attach(target, key, seen_at=_when(e.get("last_seen")), vuln_id=e.get("vuln_id"),
                   severity=e.get("severity"), cvss=e.get("cvss"), cves=e.get("cves") or ())
    attach(target, row_key(dup), seen_at=dup.last_seen or dup.discovered_at, vuln_id=dup.vuln_id,
           severity=dup.severity, cvss=dup.cvss_score, cves=(dup.seen_by or {}).get(row_key(dup), {}).get("cves") or [dup.cve_id])
    now = datetime.utcnow()
    dup.status = "closed"
    dup.closed_at = dup.resolved_at = now
    dup.closed_by = MERGED_BY
    dup.closure_evidence = {"basis": "same_asset_same_cve", "merged_into": target.id, "closed_at": _iso(now)}


def merge_asset(db, tenant_id: int, asset_id: int) -> int:
    """Fold every second open row of one CVE on this asset into the kept one (closed rows are history: left as
    they are). Returns rows folded."""
    folded = _fold_rows(_open_rows(db, tenant_id, asset_id))
    if folded:
        db.flush()
    return folded


def release_unseen(db, tenant_id: int, asset_id: int, key: str, since: datetime, *, closed_by: str,
                   basis: str, keep: Iterable[str] = ()) -> int:
    """`key` re-scanned this asset completely from `since` and did not see these findings it had joined:
    mark it gone; close a finding nobody (its owner included) saw at or after `since`. `keep` = vuln_ids of
    `key` the caller knows are still there. Returns findings closed."""
    from grc.modules.pentest.service import _CLOSED_STATUSES
    keep = set(keep or ())
    closed = 0
    now = datetime.utcnow()
    for v in _asset_rows(db, tenant_id, asset_id):
        e = (v.seen_by or {}).get(key)
        if row_key(v) == key or not e or not e.get("present") or e.get("vuln_id") in keep:
            continue
        last = _when(e.get("last_seen"))
        if last is not None and last >= since:
            continue
        entries = dict(v.seen_by)
        entries[key] = {**e, "present": False, "gone_at": _iso(now)}
        v.seen_by = entries
        owner_seen = v.last_seen is not None and v.last_seen >= since
        if (v.status or "open") in _CLOSED_STATUSES or owner_seen or others_present(v, key, since):
            continue
        v.status = "auto_closed_fixed"
        v.scanner_status = "not-detected"
        v.closed_at = v.resolved_at = now
        v.closed_by = closed_by
        v.closure_evidence = {"basis": basis, "via": key, "asset_id": asset_id, "closed_at": _iso(now)}
        closed += 1
    return closed


def merge_tenant(db, tenant_id: int, *, apply: bool = False) -> Dict[str, int]:
    """One-time clean-up of duplicates written before this rule: per asset, how many open rows would fold
    (apply=False: nothing changes) or folded (apply=True, caller commits). Never run on a customer's data
    without the owner's yes."""
    from grc.models import Vulnerability as V, VulnerabilityAssetLink as L
    asset_ids = [a for (a,) in db.query(L.asset_id).join(V, V.id == L.vulnerability_id)
                 .filter(V.tenant_id == tenant_id).distinct().all()]
    report = {"assets": len(asset_ids), "assets_with_duplicates": 0, "rows_folded": 0}
    for aid in asset_ids:
        rows = _open_rows(db, tenant_id, aid)
        n = _fold_rows(rows) if apply else len(_fold_plan(rows))
        if n:
            report["assets_with_duplicates"] += 1
            report["rows_folded"] += n
    if apply:
        db.flush()
    return report
