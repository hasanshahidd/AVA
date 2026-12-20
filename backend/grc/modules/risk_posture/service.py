"""Unified Risk Posture scoring — composite score per asset combining
five dimensions: CIS pass rate, open vulnerabilities, CIA criticality,
control coverage, and linked-risk residual score.

Scores are computed on-the-fly from existing tables. No separate cache
in v1 — recompute is cheap (a handful of indexed joins) and freshness
matters more than read cost.

The score is 0-100, **higher = worse**. Internally each sub-score is
0-1, weighted, summed, and ×100. When a dimension has NO data (e.g.
asset never scanned for CIS, no CIA ratings set), that dimension is
marked `unknown` and **its weight is removed from the denominator**
— so a brand-new asset doesn't get penalized for a missing baseline.
The frontend renders unknown components with a clear badge so the
operator can fill them in.

Weights (default — tunable later via tenant settings):
    w_cis    = 0.25   CIS compliance gap
    w_vuln   = 0.30   Vulnerability burden
    w_cia    = 0.15   Asset's own CIA value
    w_ctrl   = 0.15   Inverse control coverage
    w_risk   = 0.15   Linked open-risk residual score
"""
from __future__ import annotations

from collections import namedtuple
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import func, or_, cast, String
from sqlalchemy.orm import Session

from grc.models import (
    ITAsset,
    CompliancePlugin,
    CompliancePluginRun,
    Vulnerability,
    VulnerabilityAssetLink,
    AssetControlLink,
    AssetInternalControlLink,
    AssetFrameworkControlLink,
    Risk,
    RiskAssetLink,
)
from grc.modules.it_assets.asset_rollup import (
    is_external as _rollup_is_external,
    unit_key_for as _rollup_unit_key,
)
from grc.modules.vuln_management._adhoc_filter import is_uncredentialed_sweep

# ─── Tunables ───────────────────────────────────────────────────────────────

DEFAULT_WEIGHTS = {
    "cis":  0.25,
    "vuln": 0.30,
    "cia":  0.15,
    "ctrl": 0.15,
    "risk": 0.15,
}

# Module-level mutable so existing code paths reading `WEIGHTS` keep
# working without a sweep. Per-tenant overrides come via
# `resolve_weights_for_tenant()` (see below).
WEIGHTS = dict(DEFAULT_WEIGHTS)

# EASM (external asset) default weights. External assets are graded by the
# outside-in model in `_compute_easm_risk`, which uses these four dimensions
# instead of the internal CIS/CIA/ctrl/risk ones. Per-tenant overrides come via
# `resolve_easm_weights_for_tenant()`. (The `subdomains` rollup component keeps
# its own fixed structural weight — it's present only for parent domains and is
# not a tunable dimension.)
DEFAULT_EASM_WEIGHTS = {
    "hygiene":        0.30,
    "exploitability": 0.35,
    "exposure":       0.20,
    "business":       0.15,
}


def _session_cache(db) -> dict:
    """Request-scoped memo bag living on the Session (one SQLAlchemy
    Session == one HTTP request here).

    The dashboard sweep calls `compute_asset_risk` once per asset, and
    several of the sub-score queries are tenant-wide and identical for
    every asset (the whole CIS plugin library, the tenant weights). Left
    un-memoised they run N times (and the plugin-library scan runs
    N×peers times). Caching them on the Session collapses that to one
    query per tenant per request with zero change to the numbers.

    ponytail: Session attribute, not an external cache — scope is exactly
    one request, nothing to invalidate. Falls back to an ephemeral dict if
    the Session rejects the attribute so callers never break.
    """
    c = getattr(db, "_risk_posture_cache", None)
    if c is None:
        c = {}
        try:
            db._risk_posture_cache = c
        except Exception:  # noqa: BLE001
            pass
    return c


_PREFETCH = "tenant_prefetch"


def _prefetched(db, asset_id: int) -> Optional[Dict[str, Any]]:
    """The tenant-wide inputs compute_tenant_posture read once, when they cover this asset; else None (the
    single-asset paths: asset page, preview) and the helpers query for the one asset as before."""
    pre = _session_cache(db).get(_PREFETCH)
    return pre if pre is not None and asset_id in pre["ids"] else None


_VULN_SCORE_COLS = tuple(getattr(Vulnerability, c) for c in (
    "id", "status", "severity", "cvss_score", "epss_score", "kev_flag", "cve_id", "title",
    "affected_url", "affected_component", "source"))
_VulnRow = namedtuple("_VulnRow", [c.key for c in _VULN_SCORE_COLS])
_PREFETCH_CHUNK = 100   # assets whose inputs are held at once: a tenant's vulns as ORM rows would not fit


def _prefetch_tenant(db: Session, tenant_id: int) -> Dict[str, Any]:
    """The small tenant-wide inputs: assets by IP (the CIS room blend) and control-link counts per asset."""
    from collections import defaultdict
    by_ip: Dict[str, list] = defaultdict(list)
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id):
        by_ip[a.ip_address].append(a)
    controls: Dict[int, int] = defaultdict(int)
    for model in (AssetControlLink, AssetFrameworkControlLink, AssetInternalControlLink):
        for aid, n in db.query(model.asset_id, func.count(model.id)).group_by(model.asset_id):
            controls[aid] += n
    return {"by_ip": by_ip, "controls": controls}


def _prefetch_chunk(db: Session, tenant_id: int, chunk: list, base: Dict[str, Any]) -> None:
    """Read the per-asset inputs of a chunk of assets (and their same-IP peers, which the room blend scores
    too) in one query each instead of one per asset (2,000 assets: 22,000 queries, 165 s). Same rows, filters and
    order as the per-asset queries, grouped by asset, so every score is unchanged. Replaces the previous chunk."""
    from collections import Counter, defaultdict
    ids = {a.id for a in chunk}
    for a in chunk:
        if _is_groupable_ip(a.ip_address):
            ids.update(p.id for p in base["by_ip"].get(a.ip_address, []))
    bench: Dict[int, Counter] = defaultdict(Counter)
    for aid, b, n in (db.query(CompliancePluginRun.asset_id, CompliancePlugin.benchmark, func.count())
                      .join(CompliancePlugin, CompliancePluginRun.plugin_id == CompliancePlugin.id)
                      .filter(CompliancePluginRun.tenant_id == tenant_id, CompliancePluginRun.is_leaked.is_(False),
                              CompliancePluginRun.asset_id.in_(ids))
                      .group_by(CompliancePluginRun.asset_id, CompliancePlugin.benchmark)):
        if b:
            bench[aid][b] += n
    latest: Dict[int, Dict[int, str]] = defaultdict(dict)
    # newest run per (asset, rule): the order the per-asset query walks, first one wins (Postgres DISTINCT ON)
    for aid, pid, st in (db.query(CompliancePluginRun.asset_id, CompliancePluginRun.plugin_id, CompliancePluginRun.status)
                         .filter(CompliancePluginRun.tenant_id == tenant_id, CompliancePluginRun.is_leaked.is_(False),
                                 CompliancePluginRun.asset_id.in_(ids))
                         .distinct(CompliancePluginRun.asset_id, CompliancePluginRun.plugin_id)
                         .order_by(CompliancePluginRun.asset_id, CompliancePluginRun.plugin_id,
                                   CompliancePluginRun.started_at.desc().nullslast(), CompliancePluginRun.id.desc())):
        latest[aid][pid] = st
    vulns: Dict[int, list] = defaultdict(list)
    # Only the columns the read-only score reads: full rows parse a dozen JSON columns each (2,000 assets x 300
    # findings: 80 of 185 s). Rows answer v.<column> like the model; nothing is written through them.
    for aid, *cols in (db.query(VulnerabilityAssetLink.asset_id, *_VULN_SCORE_COLS)
                   .join(Vulnerability, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
                   .filter(Vulnerability.tenant_id == tenant_id, VulnerabilityAssetLink.asset_id.in_(ids))):
        vulns[aid].append(_VulnRow(*cols))
    risks: Dict[int, list] = defaultdict(list)
    for aid, r in (db.query(RiskAssetLink.asset_id, Risk).join(Risk, RiskAssetLink.risk_id == Risk.id)
                   .filter(Risk.tenant_id == tenant_id, RiskAssetLink.asset_id.in_(ids))):
        risks[aid].append(r)
    _session_cache(db)[_PREFETCH] = {**base, "ids": ids, "bench": bench, "latest": latest,
                                     "vulns": vulns, "risks": risks}


def resolve_weights_for_tenant(db, tenant_id: int) -> dict:
    """Return the weight map this tenant should use for risk scoring.

    Checks `grc_tenant_risk_weights` first; falls back to module defaults
    if no row exists. Senior's "har bank apne hisaab se" requirement —
    we honour per-tenant tuning without forcing a row for tenants that
    haven't customised anything.
    """
    # Memoised per request: the tenant sweep calls this once per asset,
    # but the row never changes mid-request (writes go through a separate
    # session). One indexed lookup instead of N.
    cache = _session_cache(db)
    ck = ("weights", tenant_id)
    if ck in cache:
        return dict(cache[ck])

    try:
        # Lazy import to avoid circular dependency with grc.models
        from grc.models import TenantRiskWeights
        row = db.query(TenantRiskWeights).filter(
            TenantRiskWeights.tenant_id == tenant_id,
        ).first()
    except Exception:
        # If the table doesn't exist yet (e.g. running against an older
        # schema during migration), silently fall back to defaults so
        # Risk Posture keeps rendering instead of 500-ing. Not cached — a
        # transient error shouldn't pin defaults for the rest of the request.
        return dict(DEFAULT_WEIGHTS)
    if not row:
        resolved = dict(DEFAULT_WEIGHTS)
    else:
        resolved = {
            "cis":  float(row.weight_cis)  / 100.0,
            "vuln": float(row.weight_vuln) / 100.0,
            "cia":  float(row.weight_cia)  / 100.0,
            "ctrl": float(row.weight_ctrl) / 100.0,
            "risk": float(row.weight_risk) / 100.0,
        }
    cache[ck] = resolved
    return dict(resolved)


def resolve_easm_weights_for_tenant(db, tenant_id: int) -> dict:
    """Return the EASM (external asset) weight map for this tenant.

    Mirrors `resolve_weights_for_tenant` but for the four outside-in
    dimensions. Falls back to `DEFAULT_EASM_WEIGHTS` unless the tenant has
    tuned all four (the four columns are nullable and move together — a
    partial set can't happen through the PUT, which validates the whole set).
    """
    if db is None:
        return dict(DEFAULT_EASM_WEIGHTS)
    cache = _session_cache(db)
    ck = ("easm_weights", tenant_id)
    if ck in cache:
        return dict(cache[ck])
    try:
        from grc.models import TenantRiskWeights
        row = db.query(TenantRiskWeights).filter(
            TenantRiskWeights.tenant_id == tenant_id,
        ).first()
    except Exception:
        return dict(DEFAULT_EASM_WEIGHTS)
    vals = None if not row else (
        row.weight_easm_hygiene, row.weight_easm_exploit,
        row.weight_easm_exposure, row.weight_easm_business,
    )
    if not vals or any(v is None for v in vals):
        resolved = dict(DEFAULT_EASM_WEIGHTS)
    else:
        h, e, x, b = (float(v) / 100.0 for v in vals)
        resolved = {"hygiene": h, "exploitability": e, "exposure": x, "business": b}
    cache[ck] = resolved
    return dict(resolved)


VULN_SEVERITY_POINTS = {
    "critical": 10.0,
    "high":      5.0,
    "medium":    2.0,
    "low":       1.0,
    "info":      0.2,
}
VULN_POINTS_CAP = 50.0

# CVSS floor per severity band, for findings that carry a severity but NO numeric
# cvss_score. The effective-risk formula (effective_risk.py) is driven by cvss/epss/
# kev — a pentest finding ingested with severity="high" but cvss_score=NULL scored
# 0.0, so scanner findings never raised the asset risk even though they DID show on
# the Vulnerabilities subpage. Representative midpoints of the CVSS v3 bands (critical
# 9.0-10, high 7.0-8.9, medium 4.0-6.9, low 0.1-3.9); info carries no numeric risk.
# Used ONLY as a fallback — a real cvss_score always wins.
_SEVERITY_CVSS_FLOOR = {
    "critical": 9.5, "high": 8.0, "medium": 5.5, "low": 2.5, "info": 0.0,
}
CONTROL_COVERAGE_TARGET = 12

# Cap for residual_score sum — most platforms use 1-25 (5x5 likelihood×impact),
# so a handful of medium-residual risks (~10-15 each) maxes the dimension.
RISK_SCORE_CAP = 50.0

# A risk/vuln is "active" (counts toward score) unless its status is in
# one of these terminal states. Previously we hard-locked to status=="open"
# which silently dropped real signal (e.g. a risk being mitigated is still
# pending, a vuln in_progress is still a problem).
TERMINAL_RISK_STATUSES = {"closed", "resolved", "accepted", "transferred"}
TERMINAL_VULN_STATUSES = {
    "resolved", "remediated", "verified", "closed",
    "accepted", "false_positive", "auto_closed_decommissioned",
    "auto_closed_fixed",
}


def _is_active_risk(status: Optional[str]) -> bool:
    return (status or "open").lower() not in TERMINAL_RISK_STATUSES


def _is_active_vuln(status: Optional[str]) -> bool:
    return (status or "open").lower() not in TERMINAL_VULN_STATUSES

# Risk bands deliberately do NOT reuse the criticality vocabulary
# (low / medium / high / critical). They used to, and the result was a screen
# where a box read "CRITICAL 0" directly above a table listing assets tagged
# CRITICAL — two different concepts wearing the same word. An asset's
# criticality is how much it MATTERS; its risk band is how much danger it is
# IN. Distinct scales, distinct words.
RISK_BANDS = [
    (0,   25, "contained", "Healthy posture"),
    (25,  50, "watch",     "Watch list"),
    (50,  75, "elevated",  "Remediate soon"),
    (75, 101, "severe",    "Immediate action"),
]


def _band_for(score: float) -> Dict[str, str]:
    for lo, hi, label, blurb in RISK_BANDS:
        if lo <= score < hi:
            return {"label": label, "description": blurb}
    return {"label": "severe", "description": "Immediate action"}


# ─── Sub-score computations ─────────────────────────────────────────────────
# Each returns a dict with at minimum {score: float 0-1, known: bool}.

def _cis_gap_self(db: Session, tenant_id: int, asset_id: int) -> Dict[str, Any]:
    """Self-only CIS gap (0-1, 1 = worst) for one asset, ignoring peers.

    Internal helper. Use `_cis_gap()` for the room-aware wrapper that blends
    in co-located peer scores weighted by criticality.

    Bug fix: total used to be the WHOLE library count (e.g. 4855), which
    made a Windows host's pass-rate be 63/4855=1.3% instead of the real
    63/538=12% against rules actually applicable to it. Now `total` is
    the count of rules whose os_keys family-walk matches the asset's
    os_normalized — i.e. the same Stage 1 set the matcher uses at scan
    time. Stage 2 narrowing is not used here because we want coverage
    to be conservative (any rule that could apply counts as expected).
    """
    # ─── Applicable rule count for THIS asset (Stage 1 family-walk) ─────
    # Fetch the asset's os_normalized; if unset, fall back to whole-library
    # count (preserving previous behavior for unprofiled assets).
    asset = db.get(ITAsset, asset_id)
    asset_os = (asset.os_normalized or "").strip() if asset else ""

    def _stage1_ok(plugin_os_keys, asset_key):
        if not asset_key:
            return True  # no OS data → all rules are "candidates"
        if not plugin_os_keys:
            return False
        if asset_key in plugin_os_keys:
            return True
        if "-" in asset_key:
            parts = asset_key.split("-")
            for i in range(len(parts) - 1, 0, -1):
                if "-".join(parts[:i]) in plugin_os_keys:
                    return True
        return False

    # Tenant-wide and asset-independent: a full scan of the plugin library
    # with four unindexable ILIKE-on-JSON filters. The dashboard sweep would
    # otherwise re-run this once per asset AND once per co-located peer — the
    # single biggest cost on the Risk Posture page. Memoise per request; the
    # result is identical for every asset in the tenant.
    _plugin_cache = _session_cache(db)
    _pk = ("all_plugins", tenant_id)
    all_plugins = _plugin_cache.get(_pk)
    if all_plugins is None:
        all_plugins = (
            db.query(CompliancePlugin.id, CompliancePlugin.os_keys, CompliancePlugin.benchmark)
            .filter(
                (CompliancePlugin.tenant_id.is_(None)) | (CompliancePlugin.tenant_id == tenant_id),
                CompliancePlugin.review_status.in_(["approved", "auto_approved"]),
                CompliancePlugin.enabled.is_(True),
                # Match the scanner's eligibility EXACTLY (compliance_plugins scan_all):
                # exclude TODO placeholders and unauthored auto-pass stubs so the
                # posture denominator equals the rules the scanner actually runs.
                # Without this the posture counted the full benchmark (incl. never-
                # runnable rules) -> phantom "never-scanned" + stale errors, so its
                # pass% disagreed with the CIS card.
                ~cast(CompliancePlugin.check_definition, String).ilike("%TODO%"),
                ~cast(CompliancePlugin.check_definition, String).ilike('%"kind": "any"%'),
                ~cast(CompliancePlugin.check_definition, String).ilike('%"kind":"any"%'),
                # Manual / attestation rules are never auto pass/fail — the scanner
                # skips them, so counting them here only added stale-errored ghosts
                # (497 rules incl. manual vs the 408 the scanner runs).
                CompliancePlugin.runner_type != "manual",
            )
            .all()
        )
        _plugin_cache[_pk] = all_plugins

    # Prefer Stage-2 narrowing: if the asset has been scanned, the SPECIFIC
    # benchmark its (non-leaked) runs hit IS the applicable benchmark. That
    # gives the correct denominator (538 for Win11 25H2 Enterprise v5.0.1)
    # instead of the broader Stage 1 family count (962, which includes the
    # archived Stand-alone v2.0.0). Fall back to Stage 1 family-walk when no
    # runs exist yet.
    from collections import Counter
    # Column-only selects here and below: full ORM rows decoded every run's JSON (~2 s per dashboard).
    pre = _prefetched(db, asset_id)
    bench_counter = pre["bench"].get(asset_id, Counter()) if pre else Counter(
        bench for (bench,) in
        db.query(CompliancePlugin.benchmark)
        .join(CompliancePluginRun, CompliancePluginRun.plugin_id == CompliancePlugin.id)
        .filter(
            CompliancePluginRun.asset_id == asset_id,
            CompliancePluginRun.tenant_id == tenant_id,
            CompliancePluginRun.is_leaked.is_(False),
        ).all()
        if bench
    )
    picked_benchmark = bench_counter.most_common(1)[0][0] if bench_counter else None

    if picked_benchmark:
        applicable_plugin_ids = {p.id for p in all_plugins if p.benchmark == picked_benchmark}
    elif asset_os:
        # ── STRICT MATCHER FALLBACK ──
        # Asset has OS but no runs yet → use the operator-owned mapping
        # table, not the legacy Stage 1 family-walk. Keeps _cis_gap()
        # consistent with /jobs, /scan-all, and /match-preview which all
        # use the strict matcher. If no mapping row exists for this OS,
        # the dimension stays "unknown" rather than falling back to a
        # broader (potentially over-counted) candidate set.
        from grc.modules.compliance_plugins.services.strict_matcher import pick_benchmark_for_os
        _mk = ("benchmark_for_os", tenant_id, asset_os)
        if _mk not in _plugin_cache:
            _plugin_cache[_mk] = pick_benchmark_for_os(db, tenant_id, asset_os)
        mapping = _plugin_cache[_mk]
        if mapping:
            applicable_plugin_ids = {
                p.id for p in all_plugins if p.benchmark == mapping.benchmark_name
            }
        else:
            applicable_plugin_ids = set()
    else:
        applicable_plugin_ids = {p.id for p in all_plugins}
    total = len(applicable_plugin_ids)

    runs = [] if pre else (
        db.query(CompliancePluginRun.plugin_id, CompliancePluginRun.status)
        .filter(
            CompliancePluginRun.tenant_id == tenant_id,
            CompliancePluginRun.asset_id == asset_id,
            CompliancePluginRun.is_leaked.is_(False),
        )
        .order_by(
            CompliancePluginRun.started_at.desc().nullslast(),
            CompliancePluginRun.id.desc(),
        )
        .all()
    )
    # Only count runs against applicable plugins. (A run whose plugin isn't
    # in the Stage 1 applicable set is treated as not-counting — that's a
    # leftover from before the matcher fix and should not poison coverage.)
    latest: Dict[int, str] = (
        {pid: st for pid, st in pre["latest"].get(asset_id, {}).items() if pid in applicable_plugin_ids} if pre else {})
    for r in runs:
        if r.plugin_id not in latest and r.plugin_id in applicable_plugin_ids:
            latest[r.plugin_id] = r.status

    if not latest or total == 0:
        return {
            "score": 0.0, "known": False,
            "passed": 0, "failed": 0, "errored": 0, "never_scanned": total, "total": total,
            "pass_rate": None,
        }

    passed = sum(1 for s in latest.values() if s == "passed")
    failed = sum(1 for s in latest.values() if s == "failed")
    # Rules that ran but returned neither pass nor fail (status "error" — the check
    # couldn't be evaluated). They ARE in `latest`, so they're not never_scanned, but
    # they're not a pass or a fail either. Surfaced so the card's breakdown reconciles
    # (passed + failed + errored + never_scanned == total) instead of silently going
    # missing, and folded into the coverage gap below so they aren't dropped from the
    # score.
    errored = sum(1 for s in latest.values() if s == "error")
    # skipped / running / pending etc. are NOT pass, fail, or a hard error — they
    # are not-applicable (oscap "notapplicable" for rules that don't apply to this
    # host, e.g. desktop rules on a headless server) or not-yet-evaluated. They
    # must drop out entirely, NOT be lumped into `errored`. The old
    # `errored = len(latest) - passed - failed` counted 60 skipped + 10 orphaned
    # "running" rows as errors ("70 errored" when only 2 rules truly errored).
    skipped = len(latest) - passed - failed - errored
    never_scanned = total - len(latest)
    scanned = passed + failed
    # Pass rate = passed / evaluated (passed+failed) — the standard CIS score,
    # excluding never-scanned/errored/not-applicable. Same basis as the CIS card.
    pass_rate = round(passed / scanned * 100, 1) if scanned else None
    if scanned == 0:
        # Rules exist and runs exist, but every one errored / was n/a — nothing
        # passed and nothing failed. score = 0.0 would read as a flawless asset
        # at full weight; instead treat it as maximum uncertainty.
        score = 1.0
    else:
        scanned_gap = failed / scanned
        # Coverage gap = rules we couldn't measure (errored + never-run) over the
        # measurable universe. Not-applicable (skipped) rules are excluded — they
        # can't be hardened, so they neither help nor hurt.
        measurable = passed + failed + errored + never_scanned
        coverage_penalty = (never_scanned + errored) / measurable if measurable else 0.0
        score = 0.8 * scanned_gap + 0.2 * coverage_penalty

    return {
        "score": round(score, 4), "known": True,
        "passed": passed, "failed": failed, "errored": errored, "skipped": skipped,
        "never_scanned": never_scanned, "total": total, "pass_rate": pass_rate,
    }


# Hard-coded defaults — mirror assets_router._CRIT_WEIGHT / _COMPOSITE_W_*.
# Kept inline to avoid a cross-module import dependency from risk_posture to
# assets_router (which would create a circular-import risk through the models).
_RP_CRIT_WEIGHT = {"low": 1.0, "medium": 2.0, "high": 3.0, "critical": 4.0}
_RP_COMPOSITE_W_SELF = 0.6
_RP_COMPOSITE_W_PEERS = 0.4


def _resolve_crit_weights(db: Session, tenant_id: int) -> Dict[str, float]:
    """Resolve the per-tenant criticality weights for the room-scan blend.

    Mirrors assets_router._get_tenant_crit_weights so the risk-posture blend
    tracks whatever weights the operator set via the Configure-Weights
    editor in the Host-Applications panel.
    """
    from grc.models import Tenant
    cache, ck = _session_cache(db), ("crit_weights", tenant_id)
    if ck not in cache:
        tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
        settings = (tenant.settings or {}) if tenant else {}
        cache[ck] = settings.get("composite_weights", _RP_CRIT_WEIGHT)
    return cache[ck]


# Addresses that are NOT a host identity. Loopback in particular is what every
# locally-discovered asset ends up with, so grouping on it silently merges
# unrelated assets into one "host" — and then shares their CIS compliance.
#
# Observed: three unrelated assets (a Windows host, a Postgres instance and an
# MSRPC service) all recorded 127.0.0.1 and were treated as co-located. The
# MSRPC asset, which has zero scan runs of its own, inherited a CIS score from
# a peer's 470 runs and reported it as `known`, while the UI beside it said
# "not scanned".
def _is_groupable_ip(ip: Optional[str]) -> bool:
    """Can this address be used to say two assets share a host?"""
    if not ip:
        return False
    ip = ip.strip()
    if not ip:
        return False
    try:
        import ipaddress
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False  # hostname or malformed — not a reliable identity
    return not (
        addr.is_loopback        # 127.0.0.0/8, ::1
        or addr.is_unspecified  # 0.0.0.0, ::
        or addr.is_link_local   # 169.254.0.0/16, fe80::/10
        or addr.is_multicast
    )


def _cis_gap(db: Session, tenant_id: int, asset_id: int) -> Dict[str, Any]:
    """Room-aware CIS gap (0-1, 1 = worst) for one asset.

    "The room and the chairs" mental model:
      - Compute the opened asset's own CIS gap via `_cis_gap_self()`.
      - Find every co-located peer (same ip_address) with its own CIS gap.
      - Blend self (60%) with the criticality-weighted average of peer gaps
        (40%) — the same formula `/assets/{id}/ip-peers` returns as
        `composite.effective_score`, in gap space (1 - pass_rate fraction).
      - If the opened asset is standalone (no IP or no scanned peers) the
        legacy self-only behaviour is preserved exactly.

    Why the blend belongs in risk posture (and not in a separate "room
    score" endpoint): a peer with 0% compliance on the same physical host
    is a real risk to this asset — its presence raises the host's effective
    risk. Room-scan results are the data the operator already has; risk
    posture should consume them automatically without requiring another
    explicit action. Criticality weights make sure a Critical SQL Server
    drags the dimension harder than a Low-criticality Tomcat — matching
    the per-tenant Configure-Weights setting.

    Symmetric for any asset in the group — host or peer — so opening any
    member of the room reports the same combined CIS posture.
    """
    self_gap = _cis_gap_self(db, tenant_id, asset_id)

    asset = db.get(ITAsset, asset_id)
    if asset is None or not _is_groupable_ip(asset.ip_address):
        # No usable address, or a loopback/link-local one. Either way this asset
        # is scored on its own evidence — never on a stranger's.
        return self_gap

    pre = _prefetched(db, asset_id)
    peers = [p for p in pre["by_ip"].get(asset.ip_address, []) if p.id != asset.id] if pre else (
        db.query(ITAsset)
        .filter(
            ITAsset.tenant_id == tenant_id,
            ITAsset.ip_address == asset.ip_address,
            ITAsset.id != asset.id,
        )
        .all()
    )
    if not peers:
        return self_gap  # no co-located peers — legacy behaviour

    # Collect peers whose CIS dimension is `known` (have runs). Peers that
    # were never scanned don't contribute (they're neither penalising nor
    # helping). The chip the panel renders as "Not scanned" is exactly the
    # case we skip here.
    peer_contributions: list = []
    crit_weights = _resolve_crit_weights(db, tenant_id)
    sum_weight = 0.0
    sum_weighted_gap = 0.0
    for p in peers:
        pg = _cis_gap_self(db, tenant_id, p.id)
        if not pg.get("known"):
            continue
        w = float(crit_weights.get((p.criticality or "medium").lower(), 2.0))
        peer_contributions.append({
            "peer_id": p.id,
            "name": p.name,
            "criticality": p.criticality or "medium",
            "weight": w,
            "gap": pg["score"],
            "pass_rate": pg.get("pass_rate"),
        })
        sum_weight += w
        sum_weighted_gap += pg["score"] * w

    if sum_weight == 0:
        # Peers exist but none has been scanned — no signal to blend in.
        return self_gap

    weighted_peer_gap = sum_weighted_gap / sum_weight

    if self_gap.get("known"):
        own_gap = self_gap["score"]
        augmented = (
            _RP_COMPOSITE_W_SELF * own_gap
            + _RP_COMPOSITE_W_PEERS * weighted_peer_gap
        )
    else:
        # This asset itself never scanned but peers were — treat peers as
        # the sole signal. The asset is in a connected room and the room's
        # CIS posture is a defensible signal for THIS asset's risk too.
        own_gap = None
        augmented = weighted_peer_gap

    return {
        **self_gap,
        "score": round(augmented, 4),
        "known": True,  # peers' data is enough to make this dimension known
        # `**self_gap` carries this asset's own pass_rate — which is None when it
        # was never scanned. The asset page derives its "CIS gap" row as
        # `1 - (pass_rate ?? 0)/100`, so a None became 1.000: the WORST possible
        # gap displayed for an asset whose actual scored gap is the peer average.
        # Expose the blended figure explicitly so the UI has a real number to
        # show and can label it as borrowed.
        "pass_rate": round((1.0 - augmented) * 100, 1),
        "pass_rate_is_borrowed": own_gap is None,
        "ip_group_augmented": True,
        "self_gap": own_gap,
        "weighted_peer_gap": round(weighted_peer_gap, 4),
        "peer_contributions": peer_contributions,
        "blend_weights": {
            "self": _RP_COMPOSITE_W_SELF,
            "peers": _RP_COMPOSITE_W_PEERS,
        },
        "criticality_weights": crit_weights,
    }


def _counted_links(db: Session, tenant_id: int, links: list) -> list:
    """The findings the vuln dimension counts: all of them, except the AI findings AI usage re-scores on the PC while
    it counts in connector data (owner's option A, 2026-12-14). identity/repo/cloud/eval AI findings sit on other
    assets or have no AI usage check, so they stay counted here."""
    from .telemetry import AI_RESCORED_SOURCES, ai_counts, resolve_config
    if not links or not ai_counts(resolve_config(db, tenant_id)):
        return links
    return [v for v in links if getattr(v, "source", None) not in AI_RESCORED_SOURCES]


def _vuln_score(
    db: Session, tenant_id: int, asset_id: int,
    *, persist: bool = True,
) -> Dict[str, Any]:
    """Compute the vulnerability dimension for one asset.

    `persist=True` (default): writes the computed per-vuln effective_risk
    fields back to grc_vulnerabilities + commits. Used by the dashboard
    and asset detail endpoints — caching the result for subsequent reads.

    `persist=False`: pure read. Used by the live-preview endpoint so
    toggling Business Context sliders in the UI doesn't keep mutating
    grc_vulnerabilities + ticking effective_risk_computed_at on every
    keystroke. The preview was supposed to be no-write — the original
    code lied about it. This flag actually makes it true.
    """
    """0-1. `known` only if at least one vulnerability is linked to this
    asset. Otherwise treat as unknown (operator hasn't run a vuln scan
    or imported a report yet). This matches the same gate-on-evidence
    rule used by CIS, CIA, and Risk — every dimension is consistent.
    """
    pre = None if persist else _prefetched(db, asset_id)   # prefetched rows are read-only; persist writes to models
    links = list(pre["vulns"].get(asset_id, [])) if pre else (
        db.query(Vulnerability)
        .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
        .filter(
            VulnerabilityAssetLink.asset_id == asset_id,
            Vulnerability.tenant_id == tenant_id,
        )
        .all()
    )
    links = _counted_links(db, tenant_id, links)
    if not links:
        return {
            "score": 0.0, "known": False,
            "raw_points": 0.0,
            "open_count": 0, "active_count": 0, "total_linked": 0,
            "by_severity": {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0},
            "by_status": {},
        }
    active = [v for v in links if _is_active_vuln(v.status)]
    breakdown: Dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    by_status: Dict[str, int] = {}
    for v in active:
        sev = (v.severity or "low").lower()
        if sev in breakdown:
            breakdown[sev] += 1
    for v in links:
        st = (v.status or "open").lower()
        by_status[st] = by_status.get(st, 0) + 1

    # ── Effective-risk path (Risk Posture v2, plan §2 + §4) ─────────────
    # Replaces the old severity-bucket points sum (10/7/3/1) with the
    # weighted formula combining CVSS + EPSS + KEV + asset CIA +
    # business_impact. The formula module owns the math and the
    # explanation; we just feed it typed inputs.
    #
    # We compute one RiskOutput per active vuln, then take the MAX
    # across the asset's open vulns as the dimension score. MAX is the
    # honest aggregation: one weaponised KEV-listed RCE on this asset
    # should dominate the dimension, not be diluted by 50 low-severity
    # findings. The legacy raw_points figure is kept for backward
    # compat with the existing UI strip and audit log, derived from the
    # same severity bucket counts.
    from grc.models import ITAsset
    from grc.modules.risk_posture.effective_risk import (
        RiskInputs, compute_effective_risk,
    )

    asset = db.get(ITAsset, asset_id)
    asset_cia_max = None
    if asset is not None:
        cia_vals = [
            asset.confidentiality_rating,
            asset.integrity_rating,
            asset.availability_rating,
        ]
        cia_vals = [v for v in cia_vals if v is not None]
        if cia_vals:
            asset_cia_max = max(cia_vals)

    best_score = 0.0
    best_breakdown: Optional[dict] = None
    best_reason: Optional[str] = None
    per_vuln_scores: list = []
    for v in active:
        # Severity→CVSS fallback so a finding with a severity but no numeric CVSS
        # (the common shape of pentest/scanner findings) still contributes to the
        # score instead of evaluating to 0.0. A real cvss_score always takes priority.
        _cvss = v.cvss_score
        if _cvss is None:
            _cvss = _SEVERITY_CVSS_FLOOR.get((v.severity or "").lower())
        inp = RiskInputs(
            cvss_score=_cvss,
            epss_score=v.epss_score,
            kev_flag=bool(v.kev_flag),
            asset_cia_max=asset_cia_max,
            is_customer_facing=bool(getattr(asset, "is_customer_facing", False)) if asset else False,
            # Read the canonical `internet_facing` column (the RiskInputs field keeps its
            # v2 name). The old `is_internet_facing` column is retired.
            is_internet_facing=bool(getattr(asset, "internet_facing", False)) if asset else False,
            regulated_data_type=(getattr(asset, "regulated_data_type", "none") if asset else "none"),
            # Renamed from the v2 plan's `operational_dependency` because
            # we already have a column with that name on ITAsset (Integer
            # 1-4 — the Criticality Assessment scoring field, untouched).
            # The v2 business-impact field uses the new name + varchar enum.
            op_dep_business_impact=(getattr(asset, "op_dep_business_impact", "medium") if asset else "medium"),
        )
        out = compute_effective_risk(inp)
        per_vuln_scores.append({
            "vuln_id": v.id,
            "cve_id": v.cve_id,
            "title": v.title,
            "severity": v.severity,
            "cvss_score": v.cvss_score,
            "epss_score": v.epss_score,
            "kev_flag": bool(v.kev_flag),
            "score": out.score,
            "band": out.band,
            "escalated": out.escalated,
            "contributions": out.contributions,
            "business_impact_factor": out.business_impact_factor,
            "reason": out.reason,
        })
        # Persist the per-vuln effective risk back so the per-vuln UI can
        # cite numbers without recomputing. Best-effort — a malformed row
        # shouldn't break the dimension score. Gated on `persist` so the
        # preview endpoint can compute without writing.
        if persist:
            try:
                from datetime import datetime as _dt
                v.effective_risk_score = out.score
                v.effective_risk_reason = out.reason
                v.effective_risk_computed_at = _dt.utcnow()
            except Exception:  # noqa: BLE001
                pass
        if out.score > best_score:
            best_score = out.score
            best_breakdown = out.contributions
            best_reason = out.reason
    # Commit the effective_risk writes (best-effort — caller's transaction
    # boundary owns rollback semantics). Skipped for preview-mode reads.
    if persist:
        try:
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()

    # ── Legacy raw_points kept for the existing UI strip ────────────
    legacy_points = sum(
        VULN_SEVERITY_POINTS.get((v.severity or "low").lower(), 0) for v in active
    )

    # Dedup active findings by dedup_key so open_count matches the distinct truth (787),
    # not raw link instances (863) - consistent with the tab badge / Overview Open Findings.
    try:
        from grc.modules.pentest.service import _fold_distinct as _fd
        _arows = [{"id": v.id, "cve_id": getattr(v, "cve_id", None), "title": getattr(v, "title", None),
                   "severity": getattr(v, "severity", None),
                   "affected_url": getattr(v, "affected_url", None),
                   "affected_component": getattr(v, "affected_component", None)} for v in active]
        _adist = _fd(_arows, getattr(asset, "asset_type", None))
        _open_distinct = len(_adist)
        _sev_distinct = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
        for _r in _adist:
            _s = (_r.get("severity") or "low").lower()
            if _s in _sev_distinct:
                _sev_distinct[_s] += 1
    except Exception:  # noqa: BLE001
        _open_distinct = len(active)
        _sev_distinct = breakdown
    return {
        "score": round(best_score, 4), "known": True,
        "raw_points": round(legacy_points, 2),
        "open_count": _open_distinct,
        "active_count": _open_distinct,
        "total_linked": len(links),
        "by_severity": _sev_distinct,
        "by_status": by_status,
        # NEW (Risk Posture v2): explainable breakdown of the dimension.
        # Surfaces in the asset detail page's "Why this score" callout
        # and on the per-vuln breakdown in the Vulnerabilities tab.
        "effective_risk": {
            "method": "weighted_cvss_epss_kev_cia_biz",
            "best_score": round(best_score, 4),
            "best_contributions": best_breakdown,
            "best_reason": best_reason,
            "per_vuln": per_vuln_scores,
        },
    }


def _cia_value(asset: ITAsset) -> Dict[str, Any]:
    """0-1. `known` only when at least one of C/I/A is set, OR when we
    can derive sensible defaults from the asset's criticality.

    Banks set criticality on every asset (low/medium/high/critical) but
    rarely fill in C/I/A individually until a formal classification
    exercise — which delays risk-posture scoring forever. We provide a
    safe default: critical→5, high→4, medium→3, low→2, unknown→3
    (mid-scale). The flag `auto_derived` makes it clear the operator
    hasn't yet provided explicit ratings, so they can override.
    """
    explicit = [
        asset.confidentiality_rating,
        asset.integrity_rating,
        asset.availability_rating,
    ]
    has_any_explicit = any(v is not None for v in explicit)

    # Default ladder keyed by criticality. Mid-scale neutral when
    # criticality itself is unknown.
    crit = (asset.criticality or "").lower()
    DEFAULTS = {
        "critical": 5, "high": 4, "medium": 3, "low": 2,
    }
    default_val = DEFAULTS.get(crit, 3)

    c = asset.confidentiality_rating if asset.confidentiality_rating is not None else default_val
    i = asset.integrity_rating       if asset.integrity_rating       is not None else default_val
    a = asset.availability_rating    if asset.availability_rating    is not None else default_val

    avg = (c + i + a) / 3.0
    # Normalize 1..5 → 0..1. Higher CIA value → higher risk weight.
    norm = max(0.0, (avg - 1) / 4)

    # `known` was hardcoded True, so CIA's 15% was ALWAYS in the denominator
    # even when all three ratings were guessed from criticality. Two
    # consequences: data-quality could never fall below 15% and honestly
    # reported an assumption as evidence, and because `known_keys` was never
    # empty the "no data at all" branch (composite=None, band="unknown") became
    # unreachable — along with every piece of frontend handling written for it.
    #
    # Known when a human set at least one rating, or when criticality gives us a
    # real basis to derive from. An asset with neither is genuinely unmeasured.
    # Known ONLY when a human actually rated something. Deriving C/I/A from
    # `criticality` was laundering an assumption into evidence: a discovered
    # asset is created with criticality='medium' by default, which produced
    # 3/3/3, which scored 0.5, which — as the only "known" dimension — became
    # 100% of the asset's risk score and printed "elevated · remediate soon"
    # over a machine nobody had assessed. An asset with no ratings is
    # unmeasured, and the honest output is that the dimension drops out of the
    # weighting exactly like cis/vuln/ctrl already do.
    # Owner decision (Sep 2026): CIA counts in every asset's score. When a
    # human hasn't rated it, we count the criticality-derived value (flagged
    # auto_derived/missing so the UI labels it "auto · unconfirmed"), rather
    # than dropping the dimension out of the weighting.
    _cia_known = True
    return {
        "score": round(norm, 4), "known": _cia_known,
        "confidentiality": c,
        "integrity": i,
        "availability": a,
        "missing": not has_any_explicit,
        "auto_derived": not has_any_explicit,
        "derived_from": f"criticality={crit!r}" if not has_any_explicit else None,
    }


def _control_coverage(db: Session, asset_id: int) -> Dict[str, Any]:
    """0-1 (1 = no controls linked). `known` only when at least one
    control is linked to the asset. Otherwise treat as unknown — same
    gate-on-evidence rule used by all other dimensions.
    """
    # Asset-control links live in THREE tables — UI presents them under
    # the same "Controls" tab so users (and operators) treat them as
    # interchangeable. We aggregate all three counts.
    pre = _prefetched(db, asset_id)
    norm_count = pre["controls"].get(asset_id, 0) if pre else (
        db.query(func.count(AssetControlLink.id))
        .filter(AssetControlLink.asset_id == asset_id)
        .scalar() or 0
    )
    fw_count = 0 if pre else (
        db.query(func.count(AssetFrameworkControlLink.id))
        .filter(AssetFrameworkControlLink.asset_id == asset_id)
        .scalar() or 0
    )
    internal_count = 0 if pre else (
        db.query(func.count(AssetInternalControlLink.id))
        .filter(AssetInternalControlLink.asset_id == asset_id)
        .scalar() or 0
    )
    linked = norm_count + fw_count + internal_count
    if linked == 0:
        # Owner decision (Sep 2026): count control coverage in every score.
        # 0 controls linked = full coverage gap = maximum control-gap risk
        # (score 1.0), not an excluded/unknown dimension.
        return {
            "score": 1.0, "known": True,
            "coverage_pct": 0.0,
            "linked_count": 0,
            "target": CONTROL_COVERAGE_TARGET,
        }
    coverage = min(1.0, linked / CONTROL_COVERAGE_TARGET)
    return {
        "score": round(1 - coverage, 4), "known": True,
        "coverage_pct": round(coverage * 100, 1),
        "linked_count": linked,
        "target": CONTROL_COVERAGE_TARGET,
    }


def _risk_score(db: Session, tenant_id: int, asset_id: int) -> Dict[str, Any]:
    """0-1. `known` only when at least one risk is linked to this asset.

    Counts ALL ACTIVE risks toward the score (anything not closed/resolved/
    accepted/transferred) — previously was hard-locked to status=="open",
    which dropped legitimate signals like "mitigating", "in_review", etc.

    Sums residual_score (falls back to inherent_score), normalized against
    RISK_SCORE_CAP. Surfaces by_status breakdown so operators see the
    full inventory, not just the "open" subset.
    """
    pre = _prefetched(db, asset_id)
    risks = list(pre["risks"].get(asset_id, [])) if pre else (
        db.query(Risk)
        .join(RiskAssetLink, RiskAssetLink.risk_id == Risk.id)
        .filter(
            RiskAssetLink.asset_id == asset_id,
            Risk.tenant_id == tenant_id,
        )
        .all()
    )
    if not risks:
        # Owner decision (Sep 2026): count linked-risk exposure in every score.
        # 0 linked risks = 0 added risk from the register (score 0.0), counted
        # rather than excluded, so all five dimensions always appear.
        return {
            "score": 0.0, "known": True,
            "open_count": 0, "active_count": 0, "total_linked": 0,
            "raw_points": 0.0, "by_status": {},
        }

    active = [r for r in risks if _is_active_risk(r.status)]
    open_only = [r for r in risks if (r.status or "open").lower() == "open"]
    by_status: Dict[str, int] = {}
    for r in risks:
        st = (r.status or "open").lower()
        by_status[st] = by_status.get(st, 0) + 1

    points = 0.0
    for r in active:
        s = r.residual_score if r.residual_score is not None else r.inherent_score
        if s is not None:
            points += float(s)
    normalized = min(1.0, points / RISK_SCORE_CAP)
    return {
        "score": round(normalized, 4), "known": True,
        "open_count": len(open_only),    # strictly "open"
        "active_count": len(active),     # broader "active" (counts in score)
        "total_linked": len(risks),
        "raw_points": round(points, 2),
        "by_status": by_status,
    }


# ─── EASM (external / outside-in) risk model ────────────────────────────────
# Health (hygiene) and risk are SEPARATE. Health is how well the host is
# configured (TLS, headers, HTTPS, cookies, email auth, …). Risk is
# likelihood × impact: inverted hygiene is ONE input, plus exploitability
# (linked CVEs / CISA KEV), exposure (live + internet-facing), and business
# criticality / data sensitivity. Risk is NOT 100 − health.
_EASM_RISK_LABELS = {
    "hygiene": "Exposure hygiene (inverted health)",
    "exploitability": "Exploitability (CVE / KEV)",
    "exposure": "Internet exposure",
    "business": "Business impact",
}
_CRIT_RISK = {"critical": 1.0, "high": 0.75, "medium": 0.45, "low": 0.2}
_CLASS_RISK = {"restricted": 1.0, "confidential": 0.75, "internal": 0.4, "public": 0.15}


def _easm_cve_counts(asset: ITAsset, ep: Dict[str, Any], db=None) -> Tuple[int, int]:
    cve = int(ep.get("cve_count") or 0)
    kev = int(ep.get("kev_count") or 0)
    if db is None:
        return cve, kev
    try:
        # DISTINCT OPEN findings (dedup_key fold, resolved statuses out): the same basis as the asset's
        # open-findings list (GET /assets/{id}/open-findings) and the register's open_findings number.
        # It used to count every raw link row, resolved and duplicate ones included.
        from sqlalchemy import or_
        from grc.models import Vulnerability, VulnerabilityAssetLink
        from grc.modules.pentest.service import _fold_distinct
        from grc.modules.vuln_management.dedup_count import RESOLVED_STATUSES
        cols = ("id", "cve_id", "title", "severity", "affected_url", "affected_component", "kev_flag")
        rows = (
            db.query(*(getattr(Vulnerability, c) for c in cols))
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(
                VulnerabilityAssetLink.asset_id == asset.id,
                or_(Vulnerability.status.is_(None), Vulnerability.status.notin_(RESOLVED_STATUSES)),
                Vulnerability.template_type.is_(None),  # findings only: advisory / NCA-template rows are not findings
            )
            .all()
        )
        dicts =[dict(zip(cols, r)) for r in rows]
        cve = len(_fold_distinct(dicts, getattr(asset, "asset_type", None)))
        kev = len(_fold_distinct([d for d in dicts if d.get("kev_flag")], getattr(asset, "asset_type", None)))
        return cve, kev
    except Exception:
        return cve, kev


def _compute_easm_risk(asset: ITAsset, ep: Dict[str, Any], db=None, sub_rollup: Optional[Dict[str, Any]] = None, tenant_id: Optional[int] = None) -> Dict[str, Any]:
    """Risk posture for an EXTERNAL asset. Health is an input, not the inverse."""
    from grc.modules.asset_discovery.services.external_probe import fresh_tls
    ep = fresh_tls(ep)
    health = ep.get("health") or {}
    hscore = health.get("score")
    cve_n, kev_n = _easm_cve_counts(asset, ep, db=db)

    # Per-tenant EASM weights (falls back to DEFAULT_EASM_WEIGHTS when the tenant
    # hasn't tuned them, or when called without a db — e.g. the subdomain rollup).
    ew = resolve_easm_weights_for_tenant(db, tenant_id) if tenant_id is not None else dict(DEFAULT_EASM_WEIGHTS)

    components: Dict[str, Any] = {}

    if isinstance(hscore, (int, float)):
        components["hygiene"] = {
            "score": round(1.0 - (float(hscore) / 100.0), 4),
            "weight": ew["hygiene"], "known": True,
            "label": _EASM_RISK_LABELS["hygiene"],
            "detail": f"health {health.get('grade') or '—'} · {int(hscore)}/100",
        }

    if kev_n:
        expl, expl_d = 1.0, f"{kev_n} CISA KEV finding(s) on this host"
    elif cve_n:
        expl, expl_d = min(1.0, 0.2 * cve_n), f"{cve_n} linked finding(s)"
    else:
        expl, expl_d = 0.0, "no linked CVEs (banner CPE is a heuristic — see note)"
    components["exploitability"] = {
        "score": round(expl, 4), "weight": ew["exploitability"], "known": True,
        "label": _EASM_RISK_LABELS["exploitability"], "detail": expl_d,
    }

    live = bool(ep.get("live"))
    https = bool(ep.get("https_available") or ep.get("scheme") == "https")
    exp = 0.4 if getattr(asset, "internet_facing", None) else 0.15
    if live:
        exp += 0.35
    if live and not https:
        exp += 0.25
    components["exposure"] = {
        "score": round(min(1.0, exp), 4), "weight": ew["exposure"], "known": True,
        "label": _EASM_RISK_LABELS["exposure"],
        "detail": (
            f"{'internet-facing' if getattr(asset, 'internet_facing', None) else 'not marked facing'}"
            f" · {'live' if live else 'not responding'}"
            f" · {'HTTPS' if https else 'no HTTPS'}"
        ),
    }

    crit = (getattr(asset, "criticality", None) or "").lower()
    klass = (getattr(asset, "data_classification", None) or "").lower()
    if crit in _CRIT_RISK or klass in _CLASS_RISK:
        c_s = _CRIT_RISK.get(crit, 0.45)
        k_s = _CLASS_RISK.get(klass)
        biz = c_s if k_s is None else max(c_s, k_s)
        detail = ", ".join(x for x in (crit or None, klass or None) if x) or "set"
        components["business"] = {
            "score": round(biz, 4), "weight": ew["business"], "known": True,
            "label": _EASM_RISK_LABELS["business"], "detail": detail,
        }

    if sub_rollup and sub_rollup.get("weakest_score") is not None:
        # Subdomains as a REAL weighted component — the ring, the rows and the
        # total all reconcile, and the domain's children visibly move the score.
        components["subdomains"] = {
            "score": round(float(sub_rollup["weakest_score"]) / 100.0, 4),
            "weight": 0.25, "known": True,
            "label": "Subdomain exposure",
            "detail": (
                f"{sub_rollup['count']} subdomains · worst {sub_rollup['weakest']} "
                f"({sub_rollup['weakest_score']}) · {sub_rollup['total_cve']} findings across the domain"
            ),
        }

    weights = {k: c["weight"] for k, c in components.items()}
    known_keys = list(components.keys())
    wsum = sum(weights.values())
    if not known_keys or wsum == 0:
        composite: Optional[float] = None
        band = {"label": "unknown",
                "description": "Not probed yet — run an external scan to grade exposure"}
        contributions: Dict[str, float] = {}
        data_quality = 0.0
    else:
        for k, c in components.items():
            c["weight_pct"] = round(c["weight"] / wsum * 100)
        composite = round(sum(weights[k] * components[k]["score"] for k in known_keys) / wsum * 100, 1)
        band = _band_for(composite)
        contributions = {k: round(weights[k] / wsum * components[k]["score"] * 100, 1) for k in known_keys}
        data_quality = round(wsum * 100, 1)

    hcomps = health.get("components") or {}
    return {
        "mode": "easm",
        "asset": {
            "id": asset.id, "name": asset.name, "host_name": asset.host_name,
            "ip_address": asset.ip_address, "fqdn": getattr(asset, "fqdn", None),
            "asset_type": asset.asset_type, "criticality": asset.criticality,
            "owner_name": getattr(asset, "owner_name", None),
            "is_internet_facing": getattr(asset, "internet_facing", None),
        },
        "is_internet_facing": getattr(asset, "internet_facing", None),
        "criticality": asset.criticality,
        "score": composite,
        "band": band,
        "weights": weights,
        "data_quality": data_quality,
        "known_dimensions": known_keys,
        "components": components,
        "contributions": contributions,
        "health": {
            "score": health.get("score"), "grade": health.get("grade"),
            "reason": health.get("reason"),
            "components": hcomps,
            "weights": health.get("weights") or {k: c.get("weight") for k, c in hcomps.items()},
        },
        "open_findings": cve_n,  # distinct open findings linked to this host (dashboard "open findings" pill)
        "cve_detection": ep.get("cve_detection") or {
            "method": "banner_cpe_plus_linked_findings",
            "linked_findings": cve_n, "kev_findings": kev_n,
            "limits": (
                "Server-banner → CPE is a heuristic (self-reported, often stripped). "
                "Linked Nessus findings are counted. This is not an active exploit test."
            ),
        },
        "probe": {k: ep.get(k) for k in (
            "live", "server", "response_time_ms", "tls_not_after",
            "tls_days_to_expiry", "tls_expired", "https_available",
            "security_headers", "spf", "dmarc", "dkim", "dns_mx",
            "cdn_waf", "set_cookies", "cve_count", "kev_count", "probed_at")},
    }


def _external_subdomain_ids(db, tenant_id: int, parent_id: int) -> List[int]:
    """IDs of the assets linked to this parent by a DNS `subdomain_of` edge."""
    from grc.models import AssetRelationship
    rows = (
        db.query(AssetRelationship.source_asset_id)
        .filter(
            AssetRelationship.tenant_id == tenant_id,
            AssetRelationship.target_asset_id == parent_id,
            AssetRelationship.relationship_type == "subdomain_of",
        )
        .all()
    )
    return [r[0] for r in rows]


def _external_subdomain_rollup(db, tenant_id: int, parent: ITAsset) -> Optional[Dict[str, Any]]:
    """Domain rollup for a parent domain (e.g. liztek.ca): worst subdomain score
    + findings summed across the whole domain (parent + subs).

    Fed into _compute_easm_risk as a real weighted component ("Subdomain
    exposure"), so the parent's ring, breakdown rows and total all reconcile —
    subdomains visibly move the score instead of overriding it. Each subdomain
    keeps its own score. Cost is flat regardless of subdomain count: subs are
    loaded once, finding-counts come from two grouped queries, and each sub's
    score is computed with db=None (no per-subdomain query).
    """
    if db is None:
        return None
    sub_ids = _external_subdomain_ids(db, tenant_id, parent.id)
    if not sub_ids:
        return None  # leaf asset / no children

    subs = db.query(ITAsset).filter(
        ITAsset.id.in_(sub_ids), ITAsset.tenant_id == tenant_id,
    ).all()
    all_ids = [parent.id] + [s.id for s in subs]

    from grc.models import Vulnerability, VulnerabilityAssetLink
    cve_by = dict(
        db.query(VulnerabilityAssetLink.asset_id, func.count())
        .filter(VulnerabilityAssetLink.asset_id.in_(all_ids))
        .group_by(VulnerabilityAssetLink.asset_id).all()
    )
    kev_by = dict(
        db.query(VulnerabilityAssetLink.asset_id, func.count())
        .join(Vulnerability, Vulnerability.id == VulnerabilityAssetLink.vulnerability_id)
        .filter(
            VulnerabilityAssetLink.asset_id.in_(all_ids),
            Vulnerability.kev_flag.is_(True),
        )
        .group_by(VulnerabilityAssetLink.asset_id).all()
    )

    worst_score, worst_name, probed = -1.0, None, 0
    total_cve = int(cve_by.get(parent.id, 0))
    total_kev = int(kev_by.get(parent.id, 0))

    for s in subs:
        pp = getattr(s, "platform_properties", None)
        ep = dict((pp.get("external_probe") or {}) if isinstance(pp, dict) else {})
        ep["cve_count"] = int(cve_by.get(s.id, 0))
        ep["kev_count"] = int(kev_by.get(s.id, 0))
        total_cve += ep["cve_count"]
        total_kev += ep["kev_count"]
        sc = _compute_easm_risk(s, ep, db=None).get("score")
        if isinstance(sc, (int, float)):
            probed += 1
            if sc > worst_score:
                worst_score, worst_name = float(sc), s.name

    return {
        "count": len(subs), "probed": probed,
        "weakest": worst_name,
        "weakest_score": round(worst_score, 1) if worst_score >= 0 else None,
        "total_cve": total_cve, "total_kev": total_kev,
    }


# ─── Public API ─────────────────────────────────────────────────────────────

def compute_asset_risk(
    db: Session, tenant_id: int, asset: ITAsset,
    *, persist: bool = True,
) -> Dict[str, Any]:
    """Full breakdown + composite score for one asset.

    Components with `known=False` are excluded from the weighted sum and
    their weight is REMOVED from the denominator — so a brand-new asset
    isn't penalized for what we haven't measured yet.

    `persist=False` propagates to `_vuln_score()` so the live-preview
    endpoint can compute without writing back to grc_vulnerabilities.
    The original code violated its own "no data is written" promise
    on every preview tick.
    """
    # External (EASM) assets are graded outside-in — the internal CIA/CIS/control
    # model is structurally blank for them, so route to the exposure-hygiene model.
    _pp = getattr(asset, "platform_properties", None)
    _ep = _pp.get("external_probe") if isinstance(_pp, dict) else None
    if getattr(asset, "last_seen_source", None) == "external" or (isinstance(_ep, dict) and _ep.get("health")):
        # Subdomains feed the parent as a weighted "Subdomain exposure" component.
        roll = _external_subdomain_rollup(db, tenant_id, asset)
        res = _compute_easm_risk(asset, _ep or {}, db=db, sub_rollup=roll, tenant_id=tenant_id)
        if roll:
            res["subdomain_rollup"] = roll
        return res

    components = {
        "cis":  _cis_gap(db, tenant_id, asset.id),
        "vuln": _vuln_score(db, tenant_id, asset.id, persist=persist),
        "cia":  _cia_value(asset),
        "ctrl": _control_coverage(db, asset.id),
        "risk": _risk_score(db, tenant_id, asset.id),
    }

    # Resolve per-tenant weights (falls back to DEFAULT_WEIGHTS if no override row).
    # Senior's "har bank apne hisaab se" — score reflects this tenant's policy.
    weights = resolve_weights_for_tenant(db, tenant_id)

    known_keys = [k for k, c in components.items() if c.get("known")]
    effective_weight_sum = sum(weights[k] for k in known_keys)

    if not known_keys or effective_weight_sum == 0:
        # No data at all → score is unknowable. Don't lie with a number.
        composite: Optional[float] = None
        composite_band = {"label": "unknown", "description": "No data yet — onboard or scan to measure"}
        contributions: Dict[str, float] = {k: 0.0 for k in components}
        data_quality = 0.0
    else:
        composite_unit = sum(
            weights[k] * components[k]["score"] for k in known_keys
        ) / effective_weight_sum
        composite = round(composite_unit * 100, 1)
        composite_band = _band_for(composite)
        # Contributions are reported relative to the renormalized weighting
        contributions = {
            k: round(weights[k] / effective_weight_sum * components[k]["score"] * 100, 1)
            if components[k].get("known") else 0.0
            for k in components
        }
        data_quality = round(effective_weight_sum * 100, 1)  # % of weight covered

    return {
        "asset": {
            "id": asset.id,
            "name": asset.name,
            "host_name": asset.host_name,
            "ip_address": asset.ip_address,
            "asset_type": asset.asset_type,
            "criticality": asset.criticality,
            "owner_name": asset.owner_name,
            # ── Risk Posture v2: business-context fields ────────────────
            # The asset detail page's Business Impact panel pre-fills
            # its toggles from these. Without them, the form starts at
            # default values and the dirty-check fires preview against
            # the wrong baseline. We expose `operational_dependency`
            # under the v2 spec name (matches the Live Preview wire
            # body) but read from the renamed column to avoid the
            # collision with the Criticality-Assessments Integer column.
            "is_customer_facing": getattr(asset, "is_customer_facing", None),
            "is_internet_facing": getattr(asset, "internet_facing", None),
            "regulated_data_type": getattr(asset, "regulated_data_type", None),
            "operational_dependency": getattr(asset, "op_dep_business_impact", None),
            "business_impact_notes": getattr(asset, "business_impact_notes", None),
            "confidentiality_rating": getattr(asset, "confidentiality_rating", None),
            "integrity_rating": getattr(asset, "integrity_rating", None),
            "availability_rating": getattr(asset, "availability_rating", None),
        },
        # Mirror the same business-context fields at the top level so
        # frontend code that doesn't drill into `.asset` (e.g. the
        # original v2 page uses `data.is_customer_facing`) still works.
        # Both paths now return the same values.
        "is_customer_facing": getattr(asset, "is_customer_facing", None),
        "is_internet_facing": getattr(asset, "internet_facing", None),
        "regulated_data_type": getattr(asset, "regulated_data_type", None),
        "operational_dependency": getattr(asset, "op_dep_business_impact", None),
        "business_impact_notes": getattr(asset, "business_impact_notes", None),
        "confidentiality_rating": getattr(asset, "confidentiality_rating", None),
        "integrity_rating": getattr(asset, "integrity_rating", None),
        "availability_rating": getattr(asset, "availability_rating", None),
        "criticality": asset.criticality,
        "score": composite,
        "band": composite_band,
        "weights": weights,
        "data_quality": data_quality,
        "known_dimensions": known_keys,
        "components": components,
        "contributions": contributions,
    }


def _persist_risk_snapshots(db: Session, tenant_id: int, rows: List[Dict[str, Any]]) -> None:
    """Persist today's risk snapshot for each asset in `rows`.

    ONE row per asset per day (UNIQUE tenant+asset+day). Within a day the row is
    updated in place; a new day appends a fresh row. Writes ONLY when the row is
    new or the score/band actually changed — so repeated dashboard polls where
    nothing moved issue a single SELECT and no writes (the old per-poll write
    amplification is NOT reintroduced). Commits only if something changed.

    Called from compute_tenant_posture, wrapped so a snapshot failure can never
    break the dashboard read.
    """
    from datetime import date, datetime as _dt
    from grc.models import AssetRiskSnapshot

    if not rows:
        return
    today = date.today()
    asset_ids = [r["id"] for r in rows if r.get("id") is not None]
    if not asset_ids:
        return

    existing = {
        s.asset_id: s
        for s in db.query(AssetRiskSnapshot).filter(
            AssetRiskSnapshot.tenant_id == tenant_id,
            AssetRiskSnapshot.snapshot_date == today,
            AssetRiskSnapshot.asset_id.in_(asset_ids),
        ).all()
    }

    now = _dt.utcnow()
    dirty = False
    for r in rows:
        aid = r.get("id")
        if aid is None:
            continue
        contrib = r.get("contributions") or {}
        band = r.get("band") or {}
        band_label = (band.get("label") if isinstance(band, dict) else str(band)) or None
        score = r.get("score")

        snap = existing.get(aid)
        if snap is not None and snap.score == score and snap.band == band_label:
            continue  # unchanged today → leave it untouched, no write
        if snap is None:
            snap = AssetRiskSnapshot(tenant_id=tenant_id, asset_id=aid, snapshot_date=today)
            db.add(snap)

        snap.asset_name = r.get("name")
        snap.score = score
        snap.band = band_label
        snap.data_quality = r.get("data_quality")
        snap.known_dimensions = ",".join(r.get("known_dimensions") or [])
        snap.dim_cis = contrib.get("cis")
        snap.dim_vuln = contrib.get("vuln")
        snap.dim_cia = contrib.get("cia")
        snap.dim_ctrl = contrib.get("ctrl")
        snap.dim_risk = contrib.get("risk")
        snap.snapshot_kind = "auto"
        snap.computed_at = now
        dirty = True

    if dirty:
        db.commit()


def compute_tenant_posture(
    db: Session, tenant_id: int,
    owner_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Tenant-wide rollup — per-asset rows + aggregate stats.

    `owner_id`, if set, scopes the rollup to assets the caller owns. The
    Banking User (and any other non-tenant-wide role) only gets to see
    their own slice of the posture so the dashboard shows their
    responsibility, not the whole bank's. Administrators / Auditors /
    Scanning Admins call this without the filter and get the full estate.
    """
    # Pull this tenant's effective weights once; same number that drives
    # every per-asset compute below, so the response field and the math
    # stay in lock-step.
    weights = resolve_weights_for_tenant(db, tenant_id)
    asset_q = db.query(ITAsset).filter(
        ITAsset.tenant_id == tenant_id,
        # INVENTORY ONLY: transient AI-pentest ad-hoc targets are not inventory (same predicate as
        # the asset register / estate_overview). Keeps them out of the rows, "highest risk",
        # averages and band counts (and the per-day risk snapshots written from these rows).
        func.coalesce(ITAsset.status, "") != "adhoc",
        func.coalesce(ITAsset.last_seen_source, "") != "pentest-adhoc",
        # Uncredentialed sweep hosts are scored too, but returned apart (`sweep_hosts`) and kept out of
        # "N of N scored" and the bands (owner rule: not managed inventory). Their findings ARE counted,
        # so a host card / Compare must still show their score instead of "Not scored".
    )
    if owner_id is not None:
        # Owner-scoped callers (e.g. Banking User) see assets they own PLUS
        # any UNOWNED asset. An asset with no owner_id isn't assigned to
        # anyone, so excluding it would hide it from every user — which is
        # exactly what made the risk-posture dashboard come up empty: assets
        # are commonly created without an owner_id, so `owner_id == <uid>`
        # matched nothing and no CIS/vuln/etc. data ever surfaced.
        asset_q = asset_q.filter(
            or_(ITAsset.owner_id == owner_id, ITAsset.owner_id.is_(None))
        )
    assets = asset_q.all()
    base = _prefetch_tenant(db, tenant_id)
    try:
        return _tenant_posture_rows(db, tenant_id, assets, weights, base)
    finally:
        _session_cache(db).pop(_PREFETCH, None)


def _tenant_posture_rows(db: Session, tenant_id: int, assets: list, weights: dict,
                         base: Dict[str, Any]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for i, a in enumerate(assets):
        if i % _PREFETCH_CHUNK == 0:
            # replaces the previous chunk's inputs; the session's identity map is weak, so those rows are freed
            _prefetch_chunk(db, tenant_id, assets[i:i + _PREFETCH_CHUNK], base)
        # persist=False. This loop runs once per asset on every dashboard load,
        # and the page polls every 30 seconds — so it was issuing a write and a
        # commit per asset, every half minute, per viewer.
        #
        # The justification was "warming the cache". There is no cache: nothing
        # in this repo ever READS effective_risk_score / effective_risk_reason /
        # effective_risk_computed_at. It was pure write amplification, and it
        # made a GET mutate the database, which is also why the preview endpoint
        # needed its snapshot-and-restore workaround.
        r = compute_asset_risk(db, tenant_id, a, persist=False)
        rows.append({
            "id": a.id,
            "name": a.name,
            "host_name": a.host_name,
            "asset_type": a.asset_type,
            "criticality": a.criticality,
            # Classification signals so EVERY consumer can call the one canonical
            # is_external() rule (external = internet-facing / EASM / outside-in) —
            # `mode` alone mislabelled internet-facing web targets as internal.
            "internet_facing": getattr(a, "internet_facing", None),
            "is_internet_facing": getattr(a, "is_internet_facing", None),
            "origin_source": getattr(a, "origin_source", None),
            "last_seen_source": getattr(a, "last_seen_source", None),
            "is_external": _rollup_is_external(a),
            "owner_id": getattr(a, "owner_id", None) or getattr(a, "primary_owner_id", None),
            "cde_environment": bool(getattr(a, "cde_environment", None)),
            "score": r["score"],
            "band": r["band"],
            "data_quality": r["data_quality"],
            "known_dimensions": r["known_dimensions"],
            "contributions": r["contributions"],
            "added": _added_split(r.get("telemetry")),   # what connector data and AI governance each add (Risk scoring blocks)
            # External (EASM) assets return a different component set (tls/headers/
            # …), with NO cis/cia/ctrl/risk keys — access defensively so an
            # external asset in the estate doesn't KeyError the whole dashboard.
            "mode": r.get("mode"),
            "cis_pass_rate": (r["components"].get("cis") or {}).get("pass_rate"),
            # internal model: its vuln dimension; outside-in model has no vuln dimension, so its linked open findings
            "active_vulns": (r["components"]["vuln"].get("active_count") if r["components"].get("vuln") else r.get("open_findings")),
            "total_vulns": (r["components"].get("vuln") or {}).get("total_linked"),
            "cia_known": (r["components"].get("cia") or {}).get("known"),
            "control_coverage_pct": (r["components"].get("ctrl") or {}).get("coverage_pct"),
            "active_risks": (r["components"].get("risk") or {}).get("active_count"),
            "total_risks": (r["components"].get("risk") or {}).get("total_linked"),
            "sweep_only": is_uncredentialed_sweep(a),   # found by a sweep, never logged into
        })
    sweep_hosts = [r for r in rows if r["sweep_only"]]
    rows = [r for r in rows if not r["sweep_only"]]

    # Sort: unknown scores last (None), then by score desc
    def sort_key(row: Dict[str, Any]):
        return (row["score"] is None, -(row["score"] or 0))
    rows.sort(key=sort_key)
    sweep_hosts.sort(key=sort_key)

    # Persist today's per-asset risk snapshot (owner-requested; grc_asset_risk_snapshots).
    # Deduped to one row per asset per day, write-on-change, so routine dashboard
    # polls stay read-only. Isolated + non-fatal: a snapshot failure must never
    # break the dashboard read, so swallow + rollback just the snapshot attempt.
    try:
        _persist_risk_snapshots(db, tenant_id, rows)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    scored_rows = [r for r in rows if r["score"] is not None]
    if scored_rows:
        avg_score = round(sum(r["score"] for r in scored_rows) / len(scored_rows), 1)
        highest_score = scored_rows[0]["score"]
        highest_name = scored_rows[0]["name"]
    else:
        # None, not 0.0. An estate where nothing has been scored yet was
        # reporting an average of 0 — which the gauge renders green, captioned
        # "avg risk / 100". "We have measured nothing" is indistinguishable from
        # "everything is perfect", and the reassuring one is what people read.
        # The compliance-overview page already handles this case by showing a
        # dash; this now lets the risk dashboard do the same.
        avg_score = None
        highest_score = None
        highest_name = None

    band_counts: Dict[str, int] = {"contained": 0, "watch": 0, "elevated": 0, "severe": 0, "unknown": 0}
    for r in rows:
        band_counts[r["band"]["label"]] = band_counts.get(r["band"]["label"], 0) + 1

    # ── Rolled-up ASSET BASIS for the summary counts ──────────────────────────
    # One registrable (apex) domain = ONE managed asset (subdomains fold in),
    # internal flat — the same basis the register and inventory overview use, so
    # "N of M scored" and the band distribution on the Performance dashboard count
    # assets, not subdomains. Each domain takes the WEAKEST (highest-risk) score /
    # worst band among its names; `by_band` and the counts are over these units.
    _BAND_RANK = {"severe": 4, "elevated": 3, "watch": 2, "contained": 1, "unknown": 0}
    units: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        k = _rollup_unit_key(r)
        r["unit"] = k   # additive: lets a client list exactly the hosts behind one rolled-up asset
        u = units.get(k)
        if u is None:
            u = {"score": None, "band": "unknown", "external": bool(r.get("is_external"))}
            units[k] = u
        sc = r["score"]
        if sc is not None and (u["score"] is None or sc > u["score"]):
            u["score"] = sc
        if _BAND_RANK.get(r["band"]["label"], 0) > _BAND_RANK.get(u["band"], 0):
            u["band"] = r["band"]["label"]
    rolled_band_counts = {"contained": 0, "watch": 0, "elevated": 0, "severe": 0, "unknown": 0}
    for u in units.values():
        rolled_band_counts[u["band"]] = rolled_band_counts.get(u["band"], 0) + 1
    rolled_scored = sum(1 for u in units.values() if u["score"] is not None)
    rolled_external = sum(1 for u in units.values() if u["external"])
    _unit_scores = [u["score"] for u in units.values() if u["score"] is not None]
    rolled_avg = round(sum(_unit_scores) / len(_unit_scores), 1) if _unit_scores else None

    return {
        "assets": rows,
        "sweep_hosts": sweep_hosts,
        "summary": {
            # Rolled-up managed-asset counts (apex domain = one asset). The flat
            # per-host figures are kept under *_hosts so a host-level card can show both.
            "asset_count": len(units),
            "scored_count": rolled_scored,
            "avg_score": rolled_avg,
            "by_band": rolled_band_counts,
            "external_count": rolled_external,
            "internal_count": len(units) - rolled_external,
            "highest_score": highest_score,
            "highest_name": highest_name,
            "asset_count_hosts": len(rows),
            "scored_count_hosts": len(scored_rows),
            "avg_score_hosts": avg_score,
            "by_band_hosts": band_counts,
        },
        "weights": weights,
    }


# ── Connector telemetry dimension (telemetry.py). Appended as a wrapper so the scorer above stays untouched:
# every caller of compute_asset_risk (and the tenant sweep) gets the telemetry-aware result; an asset with
# no connector telemetry gets the base result back unchanged.
from .telemetry import added_split as _added_split, with_telemetry as _with_telemetry  # noqa: E402

_compute_asset_risk_base = compute_asset_risk


def compute_asset_risk(db: Session, tenant_id: int, asset: ITAsset, *, persist: bool = True) -> Dict[str, Any]:  # noqa: F811
    return _with_telemetry(db, tenant_id, asset, _compute_asset_risk_base(db, tenant_id, asset, persist=persist))
