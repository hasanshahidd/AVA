"""Inventory dashboard scoring — five sections blended into one board score, each
metric traceable to a numerator/denominator over real asset / vulnerability /
criticality-assessment records. Same shape as the ERM / Compliance / Assessments
section-overview endpoints.
"""
from datetime import datetime, timedelta

TARGET = 85

CIS_MIN_ASSESSED_SHARE = 0.10  # same threshold as the frontend (lib/cisCoverage.ts)


def low_cis_coverage(assessed, rules):
    """True when a CIS score rests on fewer than 10% of the asset's rules: a provisional score.
    Unknown rule total (0) is never flagged; the score formula itself is not touched."""
    return bool(assessed and rules and assessed / rules < CIS_MIN_ASSESSED_SHARE)


def _cm(key, label, weight, num, den, formula, inverse=False, empty=None):
    """One metric. inverse=True → score is 1-(n/d) (health). empty → score when
    the universe is empty (e.g. 100 for 'nothing bad')."""
    if den:
        pct = num / den * 100
        score = round(100 - pct, 1) if inverse else round(pct, 1)
    else:
        score = empty
    return {"key": key, "label": label, "weight": weight, "score": score,
            "numerator": round(num, 1) if isinstance(num, float) else num,
            "denominator": round(den, 1) if isinstance(den, float) else den,
            "formula": formula, "inverse": inverse, "target": TARGET}


def _sec(metrics):
    avail = [m for m in metrics if m["score"] is not None]
    tw = sum(m["weight"] for m in avail)
    return round(sum(m["score"] * m["weight"] for m in avail) / tw, 1) if avail and tw else None


def fleet_cis_rollup(per_asset_latest, assets, rules_by_id=None):
    """Fleet CIS rollup from {asset_id: {rule_id: status}} (latest result per rule). An asset's score is
    passed / (passed + failed); `scores` is every scored asset's own score, i.e. the drill membership of
    `bands` (band = band of that score) and of `scanned`. `rules_by_id` ({asset_id: applicable rules}, where
    known) adds the coverage a score rests on: `assessed` / `rules` on each worst row and `low_coverage`, the
    number of scored assets whose score rests on under 10% of their rules (low_cis_coverage). Pure - no DB."""
    rules_by_id = rules_by_id or {}
    def _band(s):
        return "excellent" if s >= 85 else "good" if s >= 70 else "fair" if s >= 50 else "poor"
    _name_by_id = {a.id: (getattr(a, "name", None) or getattr(a, "host_name", None)
                          or getattr(a, "ip_address", None) or f"Asset {a.id}") for a in assets}
    _crit_by_id = {a.id: getattr(a, "criticality", None) for a in assets}
    per_asset_cis_scores = []  # [(asset_id, score 0-100)] for assets with >=1 definitive check
    _assessed_by_id = {}       # asset_id -> checks with a pass/fail verdict (what the score rests on)
    for _aid, _pm in per_asset_latest.items():
        _p = sum(1 for _s in _pm.values() if _s == "passed")
        _f = sum(1 for _s in _pm.values() if _s == "failed")
        _den = _p + _f
        if _den:
            per_asset_cis_scores.append((_aid, round(_p / _den * 100, 1)))
            _assessed_by_id[_aid] = _den
    _scanned = len(per_asset_cis_scores)
    _avg = round(sum(s for _, s in per_asset_cis_scores) / _scanned, 1) if _scanned else None
    _bands = {"excellent": 0, "good": 0, "fair": 0, "poor": 0}
    for _, s in per_asset_cis_scores:
        _bands[_band(s)] += 1
    _worst = sorted(per_asset_cis_scores, key=lambda x: x[1])[:8]
    return {
        "avg": _avg,
        "grade": (None if _avg is None else _band(_avg)),
        "scanned": _scanned,
        "unscanned": max(0, len(assets) - _scanned),
        "bands": _bands,
        "scores": {str(_aid): s for _aid, s in per_asset_cis_scores},
        "worst": [{"id": _aid, "name": _name_by_id.get(_aid, f"Asset {_aid}"),
                   "score": s, "band": _band(s), "criticality": _crit_by_id.get(_aid),
                   "assessed": _assessed_by_id.get(_aid, 0), "rules": rules_by_id.get(_aid, 0)}
                  for _aid, s in _worst],
        "low_coverage": sum(1 for _aid, _n in _assessed_by_id.items()
                            if low_cis_coverage(_n, rules_by_id.get(_aid, 0))),
    }


def score_inventory(db, tids, now=None, only_ids=None):
    """Compute the scored inventory overview for the given tenant ids."""
    from ...models import (
        ITAsset, Vulnerability, VulnerabilityAssetLink,
        InfoSystemCriticalityItem, InfraAssetCriticalityItem,
    )
    # CompliancePluginRun (CIS scanner results) is imported lazily inside the CIS
    # section below so a missing model/table never breaks the whole scorecard.
    now = now or datetime.utcnow()
    # INVENTORY ONLY: transient AI-pentest ad-hoc targets (status='adhoc' / source 'pentest-adhoc')
    # are not inventory. Every section below derives from this list / asset_ids (vuln links, CIS
    # runs, assessments, lifecycle), so filtering once here scopes the whole scorecard.
    from sqlalchemy import func
    all_assets = db.query(ITAsset).filter(
        ITAsset.tenant_id.in_(tids),
        func.coalesce(ITAsset.status, "") != "adhoc",
        func.coalesce(ITAsset.last_seen_source, "") != "pentest-adhoc",
        *([ITAsset.id.in_(only_ids)] if only_ids is not None else []),   # a page filter's asset set
    ).all()
    # Sweep hosts never connected are not inventory. Only the fleet CIS rollup counts them, on the same
    # every-row basis as the CIS page (such a host can still be CIS-scanned).
    from ..vuln_management._adhoc_filter import is_uncredentialed_sweep
    assets = [a for a in all_assets if not is_uncredentialed_sweep(a)]
    N = len(assets)
    asset_ids = {a.id for a in assets}
    all_ids = {a.id for a in all_assets}

    def has_owner(a):
        return bool(getattr(a, "owner_id", None) or getattr(a, "primary_owner_id", None))

    def cia(a):
        return bool(getattr(a, "confidentiality_rating", None) and getattr(a, "integrity_rating", None)
                    and getattr(a, "availability_rating", None))

    def stale(a):
        ls = getattr(a, "last_seen_at", None)
        return (ls is None) or (ls < now - timedelta(days=30))
    severe_crit = {"high", "critical"}

    # ---------- 1) Inventory hygiene ----------
    # ("Asset type set" folds in the old By-Asset-Type card as a scored coverage
    # metric — a typed inventory is the basis of good hygiene.)
    hygiene = [
        _cm("owner", "Owner assigned", 0.20, sum(1 for a in assets if has_owner(a)), N,
            "assets with an owner / all assets"),
        _cm("type_set", "Asset type set", 0.10, sum(1 for a in assets if getattr(a, "asset_type", None)), N,
            "assets with an asset type set / all"),
        _cm("criticality_set", "Criticality set", 0.15, sum(1 for a in assets if getattr(a, "criticality", None)), N,
            "assets with a criticality / all"),
        _cm("classification", "Data classification set", 0.20, sum(1 for a in assets if getattr(a, "data_classification", None)), N,
            "assets with a data classification / all"),
        _cm("cia", "C/I/A rated", 0.20, sum(1 for a in assets if cia(a)), N,
            "assets with all three C/I/A ratings / all"),
        _cm("business_function", "Business function set", 0.15, sum(1 for a in assets if getattr(a, "business_function", None)), N,
            "assets mapped to a business function / all"),
    ]

    # ---------- 2) Criticality coverage ----------
    assessed_ids = set()
    approved_assessments = []  # approved criticality-assessment rows linked to a real asset
    for Mdl in (InfoSystemCriticalityItem, InfraAssetCriticalityItem):
        for it in db.query(Mdl).filter(Mdl.tenant_id.in_(tids)).all():
            if getattr(it, "linked_asset_id", None) and (getattr(it, "approval_status", None) in (None, "approved") and getattr(it, "linked_asset_id") in asset_ids):
                if getattr(it, "approval_status", None) == "approved":
                    assessed_ids.add(it.linked_asset_id)
                    approved_assessments.append(it)
    high_assets = [a for a in assets if (getattr(a, "criticality", "") or "").lower() in severe_crit]
    # Quality/freshness of the approved assessments themselves: a rubber-stamped
    # row with no computed score/band, or a years-old one, should not count the
    # same as a real, current assessment.
    n_approved = len(approved_assessments)
    quality_scored = sum(1 for it in approved_assessments
                         if getattr(it, "total_score", None) is not None and getattr(it, "criticality_level", None))
    fresh_cutoff = (now - timedelta(days=365)).date()
    fresh_scored = sum(1 for it in approved_assessments
                       if getattr(it, "date_of_assessment", None) and it.date_of_assessment >= fresh_cutoff)
    # ("Criticality tiered" folds in the old By-Criticality card as a scored
    # coverage metric — you can't cover what hasn't been placed in a tier.)
    crit = [
        _cm("tiered", "Criticality tiered", 0.12, sum(1 for a in assets if getattr(a, "criticality", None)), N,
            "assets placed in a criticality tier (critical/high/medium/low) / all"),
        _cm("assessed", "Formally assessed", 0.30, len(assessed_ids & asset_ids), N,
            "assets with an approved criticality assessment / all"),
        _cm("score_derived", "Criticality score derived", 0.18, sum(1 for a in assets if getattr(a, "criticality_score", None) is not None), N,
            "assets with a derived criticality score / all"),
        # Vacuously-true only if criticality has actually been rated somewhere.
        # With every asset unrated, "there are no high/critical assets" is
        # ignorance, not a clean bill of health — and this metric alone was
        # lifting an otherwise-0 section to 20.
        _cm("high_assessed", "High/critical assessed", 0.15, sum(1 for a in high_assets if a.id in assessed_ids), len(high_assets),
            "high/critical assets formally assessed / all high-critical assets",
            empty=(100 if any(getattr(a, "criticality", None) for a in assets) else None)),
        _cm("assessment_quality", "Assessments scored", 0.15, quality_scored, n_approved,
            "approved assessments with a computed total score + criticality band / all approved assessments", empty=None),
        _cm("assessment_freshness", "Assessments current", 0.10, fresh_scored, n_approved,
            "approved assessments dated within the last 365 days / all approved assessments", empty=None),
    ]

    # ---------- 3) Vulnerability exposure ----------
    # Scoped to THIS inventory. Querying every vulnerability in the tenant made
    # the inventory board report the vuln module's backlog instead of its own
    # posture — with zero assets it still showed 205 open vulns and scored the
    # sections off them. A vulnerability only belongs on this board if it is
    # linked to an asset we actually hold.
    #
    # The link query was also unfiltered (every tenant's links), so restricting
    # it to this tenant's asset ids closes a cross-tenant read at the same time.
    links = db.query(VulnerabilityAssetLink).filter(
        VulnerabilityAssetLink.asset_id.in_(asset_ids)
    ).all() if asset_ids else []
    inventory_vuln_ids = {l.vulnerability_id for l in links}
    # Only the columns this function reads (full rows decode every JSON column: seconds on 15k findings). A column
    # read below but missing here would lazy-load once per row, so add it here when a new metric needs one.
    from sqlalchemy.orm import load_only
    vulns = db.query(Vulnerability).options(load_only(
        Vulnerability.id, Vulnerability.status, Vulnerability.severity, Vulnerability.due_date, Vulnerability.resolved_at,
        Vulnerability.kev_flag, Vulnerability.public_exploit_count, Vulnerability.epss_score,
        Vulnerability.exception_status, Vulnerability.exception_expires_at, Vulnerability.exception_approved_at,
    )).filter(
        Vulnerability.tenant_id.in_(tids),
        Vulnerability.id.in_(inventory_vuln_ids),
    ).all() if inventory_vuln_ids else []
    open_states = {None, "open", "in_progress"}
    open_vulns = [v for v in vulns if getattr(v, "status", None) in open_states]
    severe_open = [v for v in open_vulns if str(getattr(v, "severity", "") or "").lower() in severe_crit]
    vuln_to_assets = {}
    for l in links:
        vuln_to_assets.setdefault(l.vulnerability_id, set()).add(l.asset_id)
    severe_ids = {v.id for v in severe_open}
    assets_with_severe = {aid for vid in severe_ids for aid in vuln_to_assets.get(vid, set()) if aid in asset_ids}
    overdue_open = sum(1 for v in open_vulns if getattr(v, "due_date", None) and v.due_date < now)
    kev = [v for v in vulns if getattr(v, "kev_flag", None)]
    kev_resolved = sum(1 for v in kev if getattr(v, "status", None) in ("resolved", "closed", "verified", "accepted"))
    # Actively-dangerous open vulns: known-exploited (KEV), a public PoC exists,
    # or EPSS puts real-world exploitation at >=50%. Still open = unresolved
    # weaponised risk, which the plain critical/high count alone understates.
    dangerous_open = sum(1 for v in open_vulns
                         if getattr(v, "kev_flag", None)
                         or (getattr(v, "public_exploit_count", 0) or 0) > 0
                         or (getattr(v, "epss_score", 0) or 0) >= 0.5)
    # `empty=100` is only honest when the universe is empty as a MEASURED
    # fact. With no vulnerability data at all — nothing scanned, nothing
    # imported — an empty universe means "we never looked", and scoring that
    # 100 told an operator their exposure was perfect on a machine that had
    # never been assessed. When there is no data the metrics report n/a and
    # drop out of the weighting instead.
    _vuln_measured = len(vulns) > 0
    _v_empty = 100 if _vuln_measured else None
    vuln = [
        _cm("clean", "Clean of critical/high", 0.30,
            (N - len(assets_with_severe)) if _vuln_measured else 0, N if _vuln_measured else 0,
            "assets with no open critical/high vulnerability / all", empty=None),
        _cm("not_overdue", "Remediation on time", 0.25, overdue_open, len(open_vulns),
            "1 - (overdue open vulnerabilities / open vulnerabilities)", inverse=True, empty=_v_empty),
        _cm("kev_handled", "Known-exploited handled", 0.20, kev_resolved, len(kev),
            "CISA known-exploited vulnerabilities resolved / all known-exploited", empty=_v_empty),
        _cm("exploit_exposure", "Actively-exploited resolved", 0.25, dangerous_open, len(open_vulns),
            "1 - (open KEV / public-exploit / EPSS>=0.5 vulnerabilities / all open vulnerabilities)", inverse=True, empty=_v_empty),
    ]

    # ---------- 4) Scan & monitoring coverage ----------
    scan = [
        _cm("scanned_recent", "Scanned recently", 0.50, sum(1 for a in assets if not stale(a)), N,
            "assets seen by a scan in the last 30 days / all"),
        _cm("os_profiled", "OS profiled", 0.25, sum(1 for a in assets if getattr(a, "os_family", None) or getattr(a, "os_normalized", None)), N,
            "assets with an OS profile (for benchmark matching) / all"),
        _cm("monitored", "Monitoring source", 0.25, sum(1 for a in assets if getattr(a, "last_seen_source", None)), N,
            "assets reporting from a scanner/agent source / all"),
    ]

    # ---------- 5) Lifecycle & exposure ----------
    inet = [a for a in assets if getattr(a, "internet_facing", None)]
    inet_governed = sum(1 for a in inet if has_owner(a) and (getattr(a, "criticality", None)) and a.id in assessed_ids)
    cde = [a for a in assets if getattr(a, "cde_environment", None)]
    cde_governed = sum(1 for a in cde if cia(a) and a.id in assessed_ids)
    lifecycle = [
        _cm("managed", "Actively managed", 0.40, sum(1 for a in assets if (getattr(a, "status", None) == "active" or getattr(a, "lifecycle_state", None) in ("active", "maintenance"))), N,
            "assets active / in maintenance (not inactive limbo) / all"),
        _cm("exposure_governed", "Internet-facing governed", 0.40, inet_governed, len(inet),
            "internet-facing assets with owner + criticality + assessment / all internet-facing", empty=100),
        _cm("cde_controlled", "CDE assets controlled", 0.20, cde_governed, len(cde),
            "PCI CDE assets rated + assessed / all CDE assets", empty=100),
    ]

    # ---------- 6) Vulnerability remediation health (register performance) ----------
    # The "Vulnerability Exposure" section above asks "are assets clean?". This
    # asks "how well is the vuln register actually being worked?" — remediation
    # throughput, SLA adherence and severe-backlog burn-down, which the crude
    # asset-level flags miss entirely.
    _VULN_DEAD = ("false_positive",)
    _VULN_DONE = ("resolved", "accepted")
    actionable = [v for v in vulns if (getattr(v, "status", None) or "open") not in _VULN_DEAD]
    remediated = [v for v in actionable if (getattr(v, "status", None) or "") in _VULN_DONE]
    severe_actionable = [v for v in actionable if str(getattr(v, "severity", "") or "").lower() in severe_crit]
    severe_remediated = [v for v in severe_actionable if (getattr(v, "status", None) or "") in _VULN_DONE]
    sla_dated = [v for v in remediated if getattr(v, "resolved_at", None) and getattr(v, "due_date", None)]
    sla_met = sum(1 for v in sla_dated if v.resolved_at <= v.due_date)
    open_dated = [v for v in open_vulns if getattr(v, "due_date", None)]
    open_overdue = sum(1 for v in open_dated if v.due_date < now)
    # Exception governance: an exception is only legitimate while it is granted
    # (approved), on-record (has an approval timestamp) and unexpired. A granted
    # exception past its expiry, or one with no approval on file, is risk being
    # carried without cover.
    def _has_exception(v):
        return (getattr(v, "exception_status", None) or "none") not in ("none",)

    def _bad_exception(v):
        st = getattr(v, "exception_status", None)
        if st == "expired":
            return True
        if st == "approved":
            exp = getattr(v, "exception_expires_at", None)
            if exp and exp < now:
                return True
            if getattr(v, "exception_approved_at", None) is None:
                return True
        return False
    excepted = [v for v in vulns if _has_exception(v)]
    bad_exceptions = sum(1 for v in excepted if _bad_exception(v))
    vuln_health = [
        _cm("remediation_rate", "Vulnerabilities remediated", 0.22, len(remediated), len(actionable),
            "resolved or accepted vulnerabilities / all actionable vulnerabilities", empty=_v_empty),
        _cm("severe_remediation", "Critical/high remediated", 0.26, len(severe_remediated), len(severe_actionable),
            "critical/high vulnerabilities remediated / all critical/high vulnerabilities", empty=_v_empty),
        _cm("sla_adherence", "Remediated within SLA", 0.22, sla_met, len(sla_dated),
            "vulnerabilities remediated on/before their SLA due date / remediated vulns with an SLA date", empty=_v_empty),
        _cm("backlog_currency", "Open backlog on time", 0.15, open_overdue, len(open_dated),
            "1 - (overdue open vulnerabilities / open vulnerabilities with a due date)", inverse=True, empty=_v_empty),
        _cm("exception_hygiene", "Exceptions in good standing", 0.15, bad_exceptions, len(excepted),
            "1 - (expired / unapproved granted exceptions / all vulnerabilities with an exception)", inverse=True, empty=_v_empty),
    ]

    # ---------- 7) CIS benchmark compliance ----------
    # Technical configuration compliance from the CIS-benchmark scanner
    # (CompliancePluginRun). If nothing has been scanned the section is n/a and
    # drops out — we do not claim a compliance level we never measured.
    # Fully self-contained: a missing model OR a missing table just yields an
    # empty result (n/a) instead of breaking the whole inventory scorecard —
    # this is exactly what happens on a fresh deploy before any CIS scan runs.
    cis_runs = []
    try:
        from ...models import CompliancePluginRun
        try:  # ensure the table exists so a fresh DB doesn't raise "relation does not exist"
            CompliancePluginRun.__table__.create(bind=db.get_bind(), checkfirst=True)
        except Exception:  # noqa: BLE001
            pass
        cis_runs = db.query(
            CompliancePluginRun.id, CompliancePluginRun.asset_id,
            CompliancePluginRun.plugin_id, CompliancePluginRun.status,
        ).filter(CompliancePluginRun.tenant_id.in_(tids),
                 CompliancePluginRun.is_leaked.is_(False),
                 # Scoped to assets CURRENTLY in inventory — same rule as the
                 # vulnerability sections. Runs detached from a deleted asset
                 # (asset_id NULL) are history, not evidence about this
                 # inventory: 2,590 orphaned runs made `has_cis` true, so the
                 # section reported "0% scanned" for a tenant that had never
                 # scanned anything, instead of n/a.
                 CompliancePluginRun.asset_id.in_(all_ids) if all_ids
                 else CompliancePluginRun.asset_id.is_(None) & False,
                 ).order_by(
                     CompliancePluginRun.started_at.desc().nullslast(),
                     CompliancePluginRun.id.desc()).all()
    except Exception:  # noqa: BLE001 — missing model/table/column → treat as no CIS data
        db.rollback()
        cis_runs = []
    # Fold to the latest status per (asset, plugin) so each rule counts once.
    per_asset_latest = {}
    for r in cis_runs:
        if r.asset_id is None:
            continue
        bucket = per_asset_latest.setdefault(r.asset_id, {})
        if r.plugin_id not in bucket:
            bucket[r.plugin_id] = r.status
    # Current posture only, the SAME rule as the CIS page (compliance_plugins assets-overview):
    # results from a benchmark the asset is no longer matched to are dropped, so an asset whose only
    # results belong to a superseded benchmark reads 'awaiting scan' on both screens.
    try:
        from grc.modules.compliance_plugins.services.strict_matcher import (
            applicable_plugins_for_asset, manual_plugin_ids_for_asset)
        _by_id = {a.id: a for a in all_assets}
        _os_by_id = {a.id: (a.os_normalized, a.tenant_id) for a in all_assets if getattr(a, 'os_normalized', None)}
        _appl_cache = {}
        _appl_by_id = {}
        for _aid in list(per_asset_latest):
            if _aid not in _os_by_id:
                continue  # no OS mapping: kept as-is, as the CIS page does
            if _os_by_id[_aid] not in _appl_cache:
                _pl, _ = applicable_plugins_for_asset(db, _os_by_id[_aid][1], _os_by_id[_aid][0])
                _appl_cache[_os_by_id[_aid]] = {p.id for p in _pl}
            _appl = _appl_cache[_os_by_id[_aid]]
            if _appl:  # manual attestations are verdicts too (one combined score)
                _appl = _appl | manual_plugin_ids_for_asset(db, _os_by_id[_aid][1], _by_id[_aid])
            _appl_by_id[_aid] = _appl
            if _appl:
                _kept = {pid: st for pid, st in per_asset_latest[_aid].items() if pid in _appl}
                if _kept:
                    per_asset_latest[_aid] = _kept
                else:
                    del per_asset_latest[_aid]
    except Exception:  # noqa: BLE001 — never break the inventory score over the CIS filter
        db.rollback()
    fleet_latest = per_asset_latest   # every row, sweep hosts included (the CIS page basis)
    per_asset_latest = {k: v for k, v in fleet_latest.items() if k in asset_ids}   # managed: the CIS section
    cis_passed = cis_failed = cis_error = 0
    for _pm in per_asset_latest.values():
        for _st in _pm.values():
            if _st == "passed":
                cis_passed += 1
            elif _st == "failed":
                cis_failed += 1
            elif _st == "error":
                cis_error += 1
    cis_scanned_assets = len(per_asset_latest)
    cis_definitive = cis_passed + cis_failed
    cis_total_checks = cis_passed + cis_failed + cis_error
    has_cis = any(r.asset_id in asset_ids for r in cis_runs)   # managed runs only (cis_runs spans sweep hosts too)
    cis = [
        _cm("benchmark_pass_rate", "Benchmark checks passing", 0.55, cis_passed, cis_definitive,
            "CIS benchmark checks passed / checks with a definitive pass or fail"),
        # Denominator 0 when no CIS scan has ever run, so the metric is n/a and
        # the whole section drops out. It previously scored 0/N = 0, which reads
        # as "you FAILED the benchmark" when the truth is "you have not run it".
        _cm("scan_coverage", "Assets scanned", 0.30, cis_scanned_assets, (N if has_cis else 0),
            "assets with a CIS benchmark scan / all assets", empty=None),
        _cm("scan_reliability", "Scans without errors", 0.15, cis_error, cis_total_checks,
            "1 - (errored checks / all checks run)", inverse=True),
    ]

    # ---------- Fleet CIS score rollup ----------
    # Each asset's own CIS score (passed / definitive checks) — the SAME number the
    # asset-detail score donut shows — rolled up across the fleet so the top-level
    # inventory dashboard answers "how do our assets score" without opening each one.
    # Reuses per_asset_latest (already in memory above); no extra query.
    # Coverage beside the score (the score formula is unchanged): rules applicable to the asset, where known.
    _rules_by_id = {}
    try:
        for _aid in fleet_latest:
            if _appl_by_id.get(_aid):
                _rules_by_id[_aid] = len(_appl_by_id[_aid])
    except NameError:  # the applicable-rule lookup above did not run
        pass
    fleet_cis = fleet_cis_rollup(fleet_latest, all_assets, _rules_by_id)

    sections = {
        "hygiene": {"key": "hygiene", "label": "Inventory Hygiene", "weight": 0.18, "score": _sec(hygiene), "metrics": hygiene},
        "criticality": {"key": "criticality", "label": "Criticality Coverage", "weight": 0.15, "score": _sec(crit), "metrics": crit},
        "vulnerability": {"key": "vulnerability", "label": "Vulnerability Exposure", "weight": 0.18, "score": _sec(vuln), "metrics": vuln},
        "vuln_health": {"key": "vuln_health", "label": "Remediation Health", "weight": 0.16, "score": _sec(vuln_health), "metrics": vuln_health},
        "cis": {"key": "cis", "label": "CIS Benchmark", "weight": 0.13, "score": _sec(cis), "metrics": cis,
                "counts": {"scanned_assets": cis_scanned_assets, "passed": cis_passed,
                           "failed": cis_failed, "errored": cis_error}},
        "scan": {"key": "scan", "label": "Scan & Monitoring", "weight": 0.10, "score": _sec(scan), "metrics": scan},
        "lifecycle": {"key": "lifecycle", "label": "Lifecycle & Exposure", "weight": 0.10, "score": _sec(lifecycle), "metrics": lifecycle},
    }
    # Per-tenant fine-tuning: apply saved section + metric weight (and target)
    # overrides, recomputing section scores + the inventory score.
    from ...services import scorecard_config as sc_cfg
    _cfg = sc_cfg.get_config(db, tids[0], "assets") if tids else {}
    _target = _cfg.get("target", TARGET)
    sc_cfg.apply_overrides(list(sections.values()), _cfg)
    # No inventory → no score. Several metrics carry empty=100 ("nothing bad
    # found"), which is right when a universe is legitimately empty (no
    # internet-facing assets) but wrong when there is no inventory at all: it
    # turned an empty tenant into 78/100 "good", so deleting every asset RAISED
    # the score. Absence of evidence is not evidence of health — report n/a and
    # let the UI say "no assets" instead of inventing a grade.
    if N == 0:
        for s in sections.values():
            s["score"] = None
            for m in s.get("metrics", []):
                m["score"] = None

    from ..vuln_management.dedup_count import RESOLVED_STATUSES as _RES
    from ..vuln_management.finding_basis import load_basis, sev_of
    _fb = load_basis(db, tids)
    _linked = {v for v, a in _fb.links if only_ids is None or a in asset_ids}
    _severe_distinct = sum(1 for r in _fb.rows if r["id"] in _linked and (r["status"] or "open") not in _RES
                           and sev_of(r["severity"]) in ("critical", "high"))

    # ── Records behind each section score (the drawer of a dimension row) ─────
    from .inventory_gaps import build_gaps

    def _assets_of(vs):
        return {aid for v in vs for aid in vuln_to_assets.get(v.id, set()) if aid in asset_ids}
    _overdue_a = _assets_of([v for v in open_vulns if getattr(v, "due_date", None) and v.due_date < now])
    _kev_open_a = _assets_of([v for v in kev if getattr(v, "status", None) not in ("resolved", "closed", "verified", "accepted")])
    _danger_a = _assets_of([v for v in open_vulns if getattr(v, "kev_flag", None) or (getattr(v, "public_exploit_count", 0) or 0) > 0
                            or (getattr(v, "epss_score", 0) or 0) >= 0.5])
    _severe_unrem_a = _assets_of([v for v in severe_actionable if (getattr(v, "status", None) or "") not in _VULN_DONE])
    _unrem_a = _assets_of([v for v in actionable if (getattr(v, "status", None) or "") not in _VULN_DONE])
    _sla_missed_a = _assets_of([v for v in sla_dated if v.resolved_at > v.due_date])
    _bad_exc_a = _assets_of([v for v in excepted if _bad_exception(v)])
    _cis_fail = {aid: sum(1 for st in pm.values() if st == "failed") for aid, pm in per_asset_latest.items()}
    _cis_err = {aid: sum(1 for st in pm.values() if st == "error") for aid, pm in per_asset_latest.items()}
    _high_ids = {a.id for a in high_assets}
    _managed = lambda a: getattr(a, "status", None) == "active" or getattr(a, "lifecycle_state", None) in ("active", "maintenance")
    gaps = build_gaps(assets, {
        "hygiene": [("No owner", lambda a: not has_owner(a)), ("No asset type", lambda a: not getattr(a, "asset_type", None)),
                    ("No criticality", lambda a: not getattr(a, "criticality", None)),
                    ("No data classification", lambda a: not getattr(a, "data_classification", None)),
                    ("C/I/A not rated", lambda a: not cia(a)), ("No business function", lambda a: not getattr(a, "business_function", None))],
        "criticality": [("Not in a criticality tier", lambda a: not getattr(a, "criticality", None)),
                        ("No approved criticality assessment", lambda a: a.id not in assessed_ids),
                        ("No derived criticality score", lambda a: getattr(a, "criticality_score", None) is None),
                        ("High/critical but not assessed", lambda a: a.id in _high_ids and a.id not in assessed_ids)],
        "vulnerability": [("Open critical/high finding", lambda a: a.id in assets_with_severe),
                          ("Overdue open finding", lambda a: a.id in _overdue_a),
                          ("Known-exploited (KEV) finding not resolved", lambda a: a.id in _kev_open_a),
                          ("Open finding with a public exploit, KEV or EPSS >= 0.5", lambda a: a.id in _danger_a)],
        "vuln_health": [("Findings not remediated", lambda a: a.id in _unrem_a),
                        ("Critical/high not remediated", lambda a: a.id in _severe_unrem_a),
                        ("Remediated after its SLA date", lambda a: a.id in _sla_missed_a),
                        ("Expired or unapproved exception", lambda a: a.id in _bad_exc_a)],
        "cis": [("Not CIS-scanned", lambda a: has_cis and a.id not in per_asset_latest),
                ("CIS checks failing", lambda a: _cis_fail.get(a.id, 0) > 0),
                ("CIS checks errored", lambda a: _cis_err.get(a.id, 0) > 0)],
        "scan": [("Not seen by a scan in 30 days", stale),
                 ("No OS profile", lambda a: not (getattr(a, "os_family", None) or getattr(a, "os_normalized", None))),
                 ("No monitoring source", lambda a: not getattr(a, "last_seen_source", None))],
        "lifecycle": [("Not actively managed", lambda a: not _managed(a)),
                      ("Internet-facing without owner + criticality + assessment",
                       lambda a: bool(getattr(a, "internet_facing", None)) and not (has_owner(a) and getattr(a, "criticality", None) and a.id in assessed_ids)),
                      ("CDE asset not rated + assessed", lambda a: bool(getattr(a, "cde_environment", None)) and not (cia(a) and a.id in assessed_ids))],
    })

    # ── Rolled-up ASSET BASIS for the headline governance counts ──────────────
    # One registrable (apex) domain = ONE managed asset (its subdomains fold in);
    # internal assets stay flat. This is the basis the Performance dashboard and the
    # register reconcile against, so "assets under management", PCI-scoped, owner and
    # criticality coverage are all counted per asset — a domain's 200 subdomains are
    # one asset, not 200. (The scored SECTION metrics above keep their per-host
    # denominators; those feed the 0-100 score, not a displayed "X of Y" total.)
    from .asset_rollup import is_external as _is_external, unit_key_for as _unit_key
    _units: dict = {}
    for a in assets:
        u = _units.get(_unit_key(a))
        if u is None:
            u = {"owner": False, "assessed": False, "cde": False, "stale": True, "external": _is_external(a), "rep": a.id}
            _units[_unit_key(a)] = u
        if has_owner(a):
            u["owner"] = True
        if a.id in assessed_ids:
            u["assessed"] = True
        if getattr(a, "cde_environment", None):
            u["cde"] = True
        if not stale(a):           # a domain is "stale" only if every one of its names is stale
            u["stale"] = False
    rolled_n = len(_units)
    rolled_without_owner = sum(1 for u in _units.values() if not u["owner"])
    rolled_unassessed = sum(1 for u in _units.values() if not u["assessed"])
    rolled_cde = sum(1 for u in _units.values() if u["cde"])
    rolled_stale = sum(1 for u in _units.values() if u["stale"])
    rolled_inet_unassessed = sum(1 for u in _units.values() if u["external"] and not u["assessed"])
    rolled_external = sum(1 for u in _units.values() if u["external"])
    rolled_internal = rolled_n - rolled_external

    comps = [{"key": s["key"], "label": s["label"], "score": s["score"], "weight": s["weight"], "target": _target}
             for s in sections.values()]
    scored = [c for c in comps if c["score"] is not None]
    wsum = sum(c["weight"] for c in scored)
    perf = round(sum(c["score"] * c["weight"] for c in scored) / wsum, 1) if scored and wsum else None
    grade = (None if perf is None else "excellent" if perf >= 85 else "good" if perf >= 70
             else "fair" if perf >= 50 else "poor")

    # Headline vuln counts use the SHARED deduped-distinct helper, so the inventory's
    # "open vulns / Needs attention" reconciles exactly with the register Overview and the
    # AI Pentest dashboard (one dedup truth, inventory-scoped, ad-hoc excluded). The per-metric
    # ratios above intentionally keep their raw open_vulns inputs.
    from ..vuln_management.dedup_count import distinct_vuln_counts
    _distinct_total, _distinct_open = distinct_vuln_counts(db, tids, inventory_only=True)

    return {
        "as_of": now.isoformat(),
        # True when there is no inventory to score at all — the UI should show
        # "No assets yet", never a number.
        "no_data": N == 0,
        # counts.assets is the ROLLED-UP managed-asset count (apex domain = 1 asset).
        # `hosts` keeps the flat per-name count so a scanning/attack-surface card can
        # still show "N domains · M hosts" without hiding the host figure.
        "counts": {"assets": rolled_n, "hosts": N, "external": rolled_external, "internal": rolled_internal,
                   "vulnerabilities": _distinct_total, "open_vulnerabilities": _distinct_open, "cde_scoped": rolled_cde},
        "performance": {"score": perf, "grade": grade, "components": comps},
        "fleet_cis": fleet_cis,
        "sections": sections,
        # the assets behind each section score, with the reason per asset (build_gaps)
        "gaps": gaps,
        # one asset id per rolled-up unit behind the attention counts (a drawer of exactly that many)
        "attention_ids": {
            "without_owner": [u["rep"] for u in _units.values() if not u["owner"]],
            "unassessed": [u["rep"] for u in _units.values() if not u["assessed"]],
            "stale": [u["rep"] for u in _units.values() if u["stale"]],
        },
        "attention_queue": {
            # Rolled to the same managed-asset basis as counts.assets (one apex = one asset).
            # Open critical/high = DISTINCT findings on the drawer's basis (finding_basis: findings only, deduped,
            # linked to an inventory asset), not raw rows: the drawer behind it lists exactly these.
            "assets_without_owner": rolled_without_owner,
            "assets_unassessed": rolled_unassessed,
            "open_critical_high_vulns": _severe_distinct,
            "stale_assets": rolled_stale,
            "internet_facing_unassessed": rolled_inet_unassessed,
            "total": rolled_without_owner + _severe_distinct + rolled_stale,
        },
    }
