"""Orchestrator: NVD + EPSS + CISA KEV → writes back to a Vulnerability row.

Single entry point: `enrich_vulnerability(vuln, db)`. Reads `vuln.cve_id`,
calls each external source in turn (all best-effort), writes the result
columns plus a refreshed `composite_priority`. Always commits — caller
doesn't need to.

Returns a small summary dict the on-demand endpoint passes back to the
frontend so the UI can show what changed without a re-fetch.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from ....models import Vulnerability, VulnerabilityAssetLink, ITAsset
from .epss_client import fetch_epss, last_epss_day
from .github_poc_client import fetch_github_poc
from .kev_cache import is_kev, kev_cache_status, kev_metadata
from .nvd_client import fetch_nvd
from .priority import compute_composite_priority

logger = logging.getLogger(__name__)


def _maturity_from_exploits(vuln) -> str:
    """Exploit maturity, inferred from what we actually collected.

    We have no vendor-supplied maturity rating, so this is derived from the two
    corroborating public-exploit sources: GitHub PoC repos and the Exploit-DB
    archive. Several public exploits from either source means the flaw is
    effectively weaponised; a maintainer-*verified* Exploit-DB entry counts the
    same, because someone reproduced it. One or two means a proof of concept
    exists; KEV means it is being used in the wild. Adding the Exploit-DB source
    can only RAISE maturity, never lower it — corroboration strengthens evidence.
    """
    count = int(getattr(vuln, "public_exploit_count", 0) or 0)
    edb_count = int(getattr(vuln, "exploitdb_count", 0) or 0)
    edb_verified = int(getattr(vuln, "exploitdb_verified_count", 0) or 0)
    if getattr(vuln, "kev_flag", False):
        return "weaponized"
    if edb_verified > 0 or count > 2 or edb_count > 2:
        return "weaponized"
    if count > 0 or edb_count > 0:
        return "proof_of_concept"
    return "unproven"


def apply_exploitdb_signal(vuln) -> dict:
    """Populate the Exploit-DB corroboration fields on `vuln` from the offline
    cache, and compute the combined public-exploit provenance string.

    Extracted from `enrich_vulnerability` so the cache -> column write path is
    exercisable on its own (and against a real row), not only through the full
    enrichment flow — that write path was previously covered by unit tests only,
    and unit tests are what missed the status-vocabulary bug. Sets attributes
    only; the caller owns the commit. Absence is recorded as 0 ("checked, none
    found"), distinct from NULL ("never checked"). Pure in-memory lookup, no
    network.
    """
    from .exploitdb_cache import exploit_summary
    edb = exploit_summary(getattr(vuln, "cve_id", None))
    if edb is not None:
        vuln.exploitdb_count = edb["count"]
        vuln.exploitdb_verified_count = edb["verified"]
        vuln.exploitdb_refs = edb["refs"]
    else:
        vuln.exploitdb_count = 0
        vuln.exploitdb_verified_count = 0
        vuln.exploitdb_refs = []

    sources = []
    if int(getattr(vuln, "public_exploit_count", 0) or 0) > 0:
        sources.append("github")
    if int(getattr(vuln, "exploitdb_verified_count", 0) or 0) > 0:
        sources.append("exploit-db (verified)")
    elif int(getattr(vuln, "exploitdb_count", 0) or 0) > 0:
        sources.append("exploit-db")
    vuln.exploit_source = "; ".join(sources) or None
    return {
        "exploitdb_count": vuln.exploitdb_count,
        "exploitdb_verified_count": vuln.exploitdb_verified_count,
        "exploit_source": vuln.exploit_source,
    }


def _vector_from_cvss(vuln):
    """Pull the attack vector out of the packed CVSS vector string.

    A v3 vector looks like "CVSS:3.1/AV:N/AC:L/..." — AV is the attack vector.
    Returns None when there is no vector, which the scorer treats as
    "moderate", not "safe".
    """
    vec = getattr(vuln, "cvss_vector", None)
    if not vec:
        return None
    import re
    m = re.search(r"\bAV:([NALP])\b", str(vec))
    if not m:
        return None
    return {"N": "network", "A": "adjacent", "L": "local", "P": "physical"}[m.group(1)]


def _internet_exposed(db, vuln) -> bool:
    """True when any asset this finding affects faces the internet."""
    try:
        from ....models import ITAsset, VulnerabilityAssetLink
        rows = (
            db.query(ITAsset.internet_facing)
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.asset_id == ITAsset.id)
            .filter(VulnerabilityAssetLink.vulnerability_id == vuln.id)
            .all()
        )
        return any(bool(r[0]) for r in rows)
    except Exception:  # noqa: BLE001 — never let scoring fail on a lookup
        return False


def _resolve_asset_criticality(db: Session, vuln: Vulnerability) -> Optional[str]:
    """Return the highest-criticality asset linked to this vuln, if any.

    Order: critical > high > medium > low. We pick the highest so a vuln
    that affects one critical asset doesn't get under-prioritised when it
    also touches a low-criticality machine.
    """
    try:
        rows = (
            db.query(ITAsset.criticality)
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.asset_id == ITAsset.id)
            .filter(VulnerabilityAssetLink.vulnerability_id == vuln.id)
            .all()
        )
    except Exception:
        logger.exception("Failed to resolve asset criticality for vuln %s", vuln.id)
        return None

    order = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    best = None
    best_score = 0
    for (crit,) in rows:
        key = (crit or "").lower().strip()
        score = order.get(key, 0)
        if score > best_score:
            best = key
            best_score = score
    return best


def _resolve_asset_criticality_score(db: Session, vuln: Vulnerability) -> Optional[float]:
    """Phase 5.4 — Return the max derived criticality_score across linked assets.

    Returns None when no linked asset has the score populated; the caller
    then falls back to the text-based `_resolve_asset_criticality()` path.
    """
    try:
        rows = (
            db.query(ITAsset.criticality_score)
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.asset_id == ITAsset.id)
            .filter(
                VulnerabilityAssetLink.vulnerability_id == vuln.id,
                ITAsset.criticality_score.isnot(None),
            )
            .all()
        )
    except Exception:
        logger.exception("Failed to resolve asset criticality score for vuln %s", vuln.id)
        return None

    best: Optional[float] = None
    for (score,) in rows:
        if score is None:
            continue
        try:
            val = float(score)
        except (TypeError, ValueError):
            continue
        if best is None or val > best:
            best = val
    return best


def _criticality_from_rows(rows) -> tuple:
    """(criticality text, max criticality_score, internet_exposed) from linked-asset rows of
    (criticality, criticality_score, internet_facing) — the same reductions as the three
    per-vuln lookups above, for the batched backfill path."""
    order = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    best, best_rank, best_score, exposed = None, 0, None, False
    for crit, score, inet in rows:
        key = (crit or "").lower().strip()
        if order.get(key, 0) > best_rank:
            best, best_rank = key, order[key]
        if score is not None:
            try:
                val = float(score)
            except (TypeError, ValueError):
                val = None
            if val is not None and (best_score is None or val > best_score):
                best_score = val
        exposed = exposed or bool(inet)
    return best, best_score, exposed


def proven_finding_ids(db: Session, vuln_ids) -> set:
    """Findings with an exploit confirmed on their asset (CAIVA's pentest engine or a connected
    pentest tool), in one query. The same evidence the register's red "Exploited" tag reads."""
    ids = [str(i) for i in vuln_ids if i is not None]
    if not ids:
        return set()
    try:
        from sqlalchemy import or_
        from ....models import PentestExploitResult as R
        rows = (db.query(R.finding_id).filter(R.finding_id.in_(ids), or_(R.confirmed.is_(True), R.access_proven.is_(True)))
                .distinct().all())
        return {int(r[0]) for r in rows if str(r[0]).isdigit()}
    except Exception:  # noqa: BLE001 - the score degrades to public-exploit evidence, never breaks
        logger.warning("proven-exploit lookup failed", exc_info=True)
        return set()


def recompute_composite_priority(vuln: Vulnerability, db: Session, asset_rows=None,
                                 proven: Optional[bool] = None) -> Optional[float]:
    """Compute + store the 7-signal composite priority for one vulnerability from
    its already-stored fields and linked asset — WITHOUT fetching external feeds.

    Shared by full enrichment and by scanner sync, so a freshly-imported finding
    gets the correct score immediately rather than sitting at 0 until the next
    enrichment. (A score left at 0 is what made the Remediation plan read
    "0/100" while the Analysis tab computed the real score live.)
    """
    if asset_rows is None:
        crit, crit_score, exposed = (_resolve_asset_criticality(db, vuln),
                                     _resolve_asset_criticality_score(db, vuln),
                                     _internet_exposed(db, vuln))
    else:  # pre-fetched (criticality, criticality_score, internet_facing) rows — batched backfill
        crit, crit_score, exposed = _criticality_from_rows(asset_rows)
    priority = compute_composite_priority(
        cvss_score=vuln.cvss_score,
        epss_score=vuln.epss_score,
        kev_flag=vuln.kev_flag,
        asset_criticality=crit,
        asset_criticality_score=crit_score,
        exploit_maturity=_maturity_from_exploits(vuln),
        attack_vector=_vector_from_cvss(vuln),
        internet_exposed=exposed,
        proven=(vuln.id in proven_finding_ids(db, [vuln.id])) if proven is None else proven,
        severity=vuln.severity,
    )
    vuln.composite_priority = priority
    return priority


def composite_priority_breakdown(vuln: Vulnerability, db: Session) -> dict:
    """Itemised composite priority for one finding from the SAME inputs recompute_composite_priority
    uses (no external calls, no write). The finding page renders this so it equals the register."""
    from .priority import composite_breakdown
    return composite_breakdown(
        cvss_score=vuln.cvss_score, epss_score=vuln.epss_score, kev_flag=vuln.kev_flag,
        asset_criticality=_resolve_asset_criticality(db, vuln),
        asset_criticality_score=_resolve_asset_criticality_score(db, vuln),
        exploit_maturity=_maturity_from_exploits(vuln), attack_vector=_vector_from_cvss(vuln),
        internet_exposed=_internet_exposed(db, vuln), proven=vuln.id in proven_finding_ids(db, [vuln.id]),
        severity=vuln.severity,
    )


def backfill_composite_priorities(db: Session, tenant_ids, *, limit: int = 1000) -> int:
    """Score every finding that never got a ``composite_priority`` — from its already
    stored fields, no external calls.

    ``composite_priority`` (the register's Contextual column) is otherwise written only
    when a finding is individually opened / edited / enriched. So a freshly imported or
    seeded register shows "not scored" for every row nobody has clicked through, even
    though all the inputs (CVSS / EPSS / KEV / asset criticality …) are already present.
    This computes and persists the score for those NULL rows in one bounded pass, using
    the same :func:`recompute_composite_priority` the single-row path uses (so the value
    can never drift from it).

    Bounded + best-effort by design: mirrors the once-per-load exception-expiry sweep in
    ``list_vulnerabilities`` (no Celery worker runs in this deployment). Converges to a
    no-op once every row is scored. Returns the number of rows newly scored.
    """
    try:
        rows = (
            db.query(Vulnerability)
            .filter(
                Vulnerability.tenant_id.in_(list(tenant_ids)),
                Vulnerability.composite_priority.is_(None),
            )
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("composite backfill: query failed")
        return 0
    scored = _score_batch(db, rows)
    if len(rows) < limit:
        scored += _rescore_severity_only(db, tenant_ids, limit - len(rows))
    return scored


# Open findings with a severity but no CVSS were scored before the severity-band estimate existed (CVSS = 0 of
# 20). Re-scored once per backend process, in id order, inside the same bounded register-load pass: a restart
# re-checks them (unchanged values), no marker table needed. tenant id -> last id done; None = done.
_SEVERITY_RESCORE: dict = {}
_OPEN_EXCLUDED = ("resolved", "remediated", "verified", "closed", "accepted", "false_positive",
                  "auto_closed_decommissioned", "auto_closed_fixed")


def _rescore_severity_only(db: Session, tenant_ids, budget: int) -> int:
    from sqlalchemy import func
    from .priority import SEVERITY_CVSS_FLOOR
    scored = 0
    for tid in tenant_ids:
        after = _SEVERITY_RESCORE.get(tid, 0)
        if after is None or budget <= 0:
            continue
        try:
            rows = (db.query(Vulnerability)
                    .filter(Vulnerability.tenant_id == tid, Vulnerability.id > after,
                            Vulnerability.cvss_score.is_(None),
                            func.lower(Vulnerability.severity).in_(tuple(SEVERITY_CVSS_FLOOR)),
                            ~Vulnerability.status.in_(_OPEN_EXCLUDED))
                    .order_by(Vulnerability.id).limit(budget).all())
        except Exception:
            logger.exception("composite rescore: query failed")
            return scored
        if rows:
            scored += _score_batch(db, rows)
        budget -= len(rows)
        _SEVERITY_RESCORE[tid] = rows[-1].id if rows and budget <= 0 else None
    return scored


def _score_batch(db: Session, rows: list) -> int:
    """recompute_composite_priority for these rows with one link query and one commit."""
    # One link query for the whole batch instead of three per row (was ~3,000 queries / ~11 s
    # per register load on a tenant whose NULL rows are mostly un-scorable and so never converge).
    asset_rows: dict = {}
    if rows:
        try:
            for vid, crit, score, inet in (
                db.query(VulnerabilityAssetLink.vulnerability_id, ITAsset.criticality,
                         ITAsset.criticality_score, ITAsset.internet_facing)
                .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
                .filter(VulnerabilityAssetLink.vulnerability_id.in_([v.id for v in rows]))
                .all()
            ):
                asset_rows.setdefault(vid, []).append((crit, score, inet))
        except Exception:
            logger.exception("composite backfill: link query failed")
            return 0

    scored = 0
    proven = proven_finding_ids(db, [v.id for v in rows])
    for v in rows:
        try:
            if recompute_composite_priority(v, db, asset_rows.get(v.id, []), proven=v.id in proven) is not None:
                scored += 1
        except Exception:
            logger.exception("composite backfill: recompute failed for vuln %s", getattr(v, "id", None))
    if scored:
        try:
            db.commit()
        except Exception:
            logger.exception("composite backfill: commit failed")
            db.rollback()
            return 0
    return scored


def _stored_is_newer(vuln, copy_date: str) -> bool:
    """Was this finding's EPSS score stored from newer data (the live service or a newer copy)?"""
    synced = vuln.nvd_last_synced_at
    return bool(synced and synced.strftime("%Y-%m-%d") > copy_date and last_epss_day() > copy_date)


def enrich_vulnerability(vuln: Vulnerability, db: Session) -> dict:
    """Pull NVD + EPSS + KEV for `vuln.cve_id`, write back, commit.

    Returns a summary dict:
        {
            "cve_id": str | None,
            "kev_flag": bool,
            "epss_score": float | None,
            "epss_percentile": float | None,
            "composite_priority": float | None,
            "nvd_synced": bool,
            "errors": [str, ...]   # for fields that failed to fetch
        }
    """
    summary: dict = {
        "cve_id": vuln.cve_id,
        "kev_flag": bool(vuln.kev_flag),
        "epss_score": vuln.epss_score,
        "epss_percentile": vuln.epss_percentile,
        "composite_priority": vuln.composite_priority,
        "nvd_synced": False,
        "errors": [],
    }

    cve_id = (vuln.cve_id or "").strip()
    if not cve_id.upper().startswith("CVE-"):
        # No CVE → nothing to enrich. We still recompute composite_priority
        # so a vuln with only CVSS + asset criticality still benefits from
        # the new column without anyone having to click anything.
        priority = compute_composite_priority(
            cvss_score=vuln.cvss_score,
            epss_score=None,
            kev_flag=False,
            asset_criticality=_resolve_asset_criticality(db, vuln),
            asset_criticality_score=_resolve_asset_criticality_score(db, vuln),
            exploit_maturity=_maturity_from_exploits(vuln),
            attack_vector=_vector_from_cvss(vuln),
            internet_exposed=_internet_exposed(db, vuln),
            proven=vuln.id in proven_finding_ids(db, [vuln.id]),
            severity=vuln.severity,
        )
        vuln.composite_priority = priority
        summary["composite_priority"] = priority
        summary["errors"].append("no_cve_id")
        db.commit()
        return summary

    cve_id = cve_id.upper()

    # ---- NVD canonical metadata --------------------------------------------
    try:
        nvd = fetch_nvd(cve_id)
    except Exception:
        nvd = None
        summary["errors"].append("nvd_exception")
    if nvd is not None:
        vuln.nvd_published_at = nvd.published_at or vuln.nvd_published_at
        vuln.nvd_last_modified_at = nvd.last_modified_at or vuln.nvd_last_modified_at

        # Backfill the CVSS vector when we don't already hold one. Scanner
        # imports supply it; manual entries never did, which left the attack
        # vector unknown — and "unknown" is not neutral here. Scoring falls back
        # to a 0.5 guess worth 10% of the total, and the exploitability page
        # cannot say whether the flaw is reachable over the network.
        #
        # Never overwrite an existing vector: a scanner observed this finding on
        # a real host, NVD only describes the CVE in general.
        if not (vuln.cvss_vector or "").strip() and nvd.cvss_vector:
            vuln.cvss_vector = nvd.cvss_vector
            if vuln.cvss_score is None and nvd.cvss_score is not None:
                vuln.cvss_score = nvd.cvss_score
        # Always record NVD's own CVSS for the labelled CVE, kept SEPARATE from
        # the scanner's cvss_score (never overwrites it). Lets the finding show
        # "scanner X · NVD (this CVE) Y" — the two legitimately differ when the
        # scanner plugin bundles several CVEs and reports the worst one.
        if getattr(nvd, "cvss_score", None) is not None:
            vuln.nvd_cvss_score = nvd.cvss_score
        if getattr(nvd, "cvss_vector", None):
            vuln.nvd_cvss_vector = nvd.cvss_vector
        # CWE backfill — the engine's core input, and the gap that made every real
        # tenant map generically. Never overwrite a CWE a scanner already recorded;
        # fill the single Primary (cwe_id, back-compat) and the full list (cwe_ids,
        # which the technique selector reads).
        if nvd.cwe_ids:
            if not (vuln.cwe_id or "").strip():
                vuln.cwe_id = nvd.cwe_ids[0]
            if not (getattr(vuln, "cwe_ids", None) or []):
                vuln.cwe_ids = list(nvd.cwe_ids)
            summary["cwe_ids"] = list(nvd.cwe_ids)
        if nvd.references:
            vuln.exploit_references = nvd.references
        summary["nvd_synced"] = True
        # ---- CPE matcher (Phase 4) -----------------------------------------
        # Walk this CVE's NVD `affected_configurations` against the tenant's
        # SoftwareIdentifier inventory; auto-link any matching assets — but ONLY
        # when auto-linking is enabled (default OFF: findings link to assets
        # manually). Best-effort: a failure here doesn't poison enrichment.
        try:
            from ....services.cpe_matcher import (
                match_cve_to_asset_ids, write_auto_links, auto_link_enabled,
            )
            if auto_link_enabled():
                asset_ids = match_cve_to_asset_ids(
                    db,
                    tenant_id=vuln.tenant_id,
                    cve_id=cve_id,
                    configurations=nvd.configurations or [],
                )
                if asset_ids:
                    added = write_auto_links(
                        db,
                        vuln_id=vuln.id,
                        tenant_id=vuln.tenant_id,
                        asset_ids=asset_ids,
                    )
                    summary["cpe_matches_added"] = added
        except Exception:
            logger.exception("CPE matcher failed for vuln %s", vuln.id)
            summary["errors"].append("cpe_matcher_exception")
    else:
        summary["errors"].append("nvd_unavailable")

    # ---- CVSS spec version (record/display only) ---------------------------
    # Which spec the vector is written in (3.1 / 4.0). Derived from the vector's
    # own prefix, so it covers a scanner-supplied vector as well as an NVD one.
    # Record-only: the reachability rules are unchanged (v4 Attack-Requirements /
    # Automatable are deliberately out of scope here).
    vec = (getattr(vuln, "cvss_vector", None) or "").strip()
    if vec and not (getattr(vuln, "cvss_version", None) or "").strip() and vec.upper().startswith("CVSS:"):
        vuln.cvss_version = vec.split("/", 1)[0].split(":", 1)[1]

    # ---- EPSS exploit probability ------------------------------------------
    try:
        epss = fetch_epss(cve_id)
    except Exception:
        epss = None
        summary["errors"].append("epss_exception")
    if epss is not None and epss.copy_date and vuln.epss_score is not None and _stored_is_newer(vuln, epss.copy_date):
        summary["errors"].append("epss_unavailable")       # the stored score is fresher than the copy
    elif epss is not None:
        vuln.epss_score = epss.score
        vuln.epss_percentile = epss.percentile
        summary["epss_score"] = epss.score
        summary["epss_percentile"] = epss.percentile
    else:
        summary["errors"].append("epss_unavailable")

    # ---- CISA KEV flag -----------------------------------------------------
    try:
        kev_match = is_kev(cve_id)
    except Exception:
        kev_match = False
        summary["errors"].append("kev_exception")
    kev = kev_cache_status()
    if kev_match:
        vuln.kev_flag = True
        meta = kev_metadata(cve_id)
        if meta and meta.get("date_added"):
            vuln.kev_date_added = meta["date_added"]
        # CISA KEV ships a "known ransomware campaign use" sub-flag — sharper than
        # bare KEV membership. The cache already parses it; just record it.
        known = bool(meta and meta.get("known_ransomware_campaign_use") == "Known")
        vuln.kev_ransomware_flag = known or bool(kev["copy_date"] and vuln.kev_ransomware_flag)   # a copy may be older
        summary["kev_ransomware"] = vuln.kev_ransomware_flag
    elif not kev["loaded"]:
        # Unknown is not "not exploited": keep what an earlier check found.
        summary["errors"].append("kev_unavailable")
        if vuln.nvd_last_synced_at is None and not vuln.kev_flag:
            vuln.kev_flag = None
    elif kev["copy_date"] and vuln.kev_flag:
        summary["errors"].append("kev_unavailable")        # the copy may be older than the list that set the flag
    else:
        vuln.kev_flag = False
        # Explicitly clear stale KEV metadata when the CVE has been removed
        # from the catalogue (rare but happens during CISA cleanups).
        vuln.kev_date_added = None
        vuln.kev_ransomware_flag = False
    summary["kev_flag"] = bool(vuln.kev_flag)

    vuln.nvd_last_synced_at = datetime.utcnow()

    # ---- Public-exploit detection (GitHub PoC) -----------------------------
    # Search for clone-and-run exploit repos. A non-zero count means the
    # vuln is no longer theoretically exploitable — any unskilled attacker
    # can run the published code. Best-effort: rate limit / network failures
    # leave the columns untouched so the daily refresh retries.
    try:
        poc = fetch_github_poc(cve_id)
    except Exception:
        poc = None
        summary["errors"].append("github_poc_exception")
    if poc is not None:
        vuln.public_exploit_count = poc.repo_count
        vuln.public_exploit_refs = poc.refs_as_dicts()
        vuln.public_exploit_synced_at = datetime.utcnow()
        summary["public_exploit_count"] = poc.repo_count
        summary["public_exploit_found"] = bool(poc.found)
    else:
        summary["errors"].append("github_poc_unavailable")

    # ---- Public-exploit corroboration (Exploit-DB) -------------------------
    # A second, independent source alongside the GitHub PoC search above; the two
    # corroborate. Delegated to apply_exploitdb_signal() so the cache -> column
    # write path is testable on its own. Best-effort: never fail enrichment on it.
    try:
        edb_result = apply_exploitdb_signal(vuln)
        summary["exploitdb_count"] = edb_result["exploitdb_count"]
        summary["exploitdb_verified_count"] = edb_result["exploitdb_verified_count"]
        summary["exploit_source"] = edb_result["exploit_source"]
    except Exception:
        summary["errors"].append("exploitdb_exception")

    # ---- Composite priority ------------------------------------------------
    # Shared with scanner sync via recompute_composite_priority() so every path
    # that touches a finding stores the identical 7-signal score.
    priority = recompute_composite_priority(vuln, db)
    summary["composite_priority"] = priority

    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to commit enrichment for vuln %s", vuln.id)
        summary["errors"].append("commit_failed")

    # NOTE: the CWE → framework-control rule crosswalk that used to run here was
    # removed — it produced zero links on live data. Control mapping is now the AI
    # mapper's job, run explicitly from the CTEM Validate stage
    # (grc.services.ai_control_proposals.generate_proposals), not per-ingest.

    return summary


def ensure_cve_enriched(db: Session, vuln) -> bool:
    """LAZY, SELF-HEALING enrichment for a single row on a READ path. Any CVE finding whose run was never
    (re-)classified has CVSS/EPSS/KEV/CWE still NULL — enrich_vulnerability only ran inside classify_run.
    Call this at a detail/intel read chokepoint: if the row is a real CVE and has never been synced, run
    the SAME enrich_vulnerability once, so opening ANY finding heals it (no script, no re-scan).

    Gated strictly on nvd_last_synced_at IS NULL, so an already-enriched row is NEVER re-fetched (the
    7-day Redis cache covers repeats anyway). Non-CVE rows (GHSA/secret/SAST/no cve_id) are skipped —
    honest empty, never fabricated. Best-effort: wrapped so an NVD/EPSS outage or rate-limit never 500s
    or slow-fails the page — on failure the row returns as-is (un-enriched, retried next open).
    Returns True when enrichment actually ran. ponytail: one guarded helper for every read path."""
    try:
        if vuln is None or getattr(vuln, "nvd_last_synced_at", None) is not None:
            return False
        if not str(getattr(vuln, "cve_id", "") or "").strip().upper().startswith("CVE-"):
            return False
        enrich_vulnerability(vuln, db)  # commits internally; each external call is best-effort within
        return True
    except Exception:  # noqa: BLE001 — a detail/intel GET must never 500 on an enrichment hiccup
        logger.warning("lazy CVE enrich failed for vuln %s", getattr(vuln, "id", None), exc_info=True)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False
