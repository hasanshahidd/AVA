"""Strict-single-stage benchmark matcher.

CIS-merge backfill — implements the matcher the package's router expects.
Replaces the AI Stage-2 router with an explicit, auditable lookup that
walks the operator-owned ``BenchmarkOsMapping`` table:

    asset.os_normalized prefix → benchmark name

Most-specific pattern wins (longest pattern first; ``priority`` is the
tie-breaker, lower wins). Archive benchmarks just don't get a row → never
in scope. No AI call, no mixing of versions.

Two callers in ``compliance_plugins/router.py``:

* ``pick_benchmark_for_os(db, tenant_id, os_normalized)`` — returns the
  ``BenchmarkOsMapping`` row (or None) for a single asset OS string.
* ``applicable_plugins_for_asset(db, tenant_id, os_normalized)`` — returns
  ``(list[CompliancePlugin], Optional[str])`` — the enabled CIS plugin
  rows that match the picked benchmark for this OS, plus the benchmark
  name itself for display.

The matching contract (from the model docstring):

    pattern='windows-11'      matches  os_normalized='windows-11-25H2'
                                   or  os_normalized='windows-11'

    pattern='ubuntu-22.04'    matches  os_normalized='ubuntu-22.04'
                                   or  os_normalized='ubuntu-22.04-server'

i.e. exact match OR pattern followed by a hyphen. Comparison is
case-insensitive against the lower-cased ``os_normalized``.
"""
from __future__ import annotations

import logging
from typing import List, Optional, Tuple

from sqlalchemy import or_, cast, String, func
from sqlalchemy.orm import Session

from ....models import BenchmarkOsMapping, CompliancePlugin

logger = logging.getLogger(__name__)


def runnable_check_clauses() -> list:
    """The check_definition content-exclusions that define a well-formed,
    executable rule — the single source of truth for owner-rule #5
    ("keep the exclusion set IDENTICAL across scanner / card pass% /
    residual / full-posture"). Splice with ``*runnable_check_clauses()``
    into any query's ``.filter(...)`` so the four callers can never drift.

    Excludes (each manufactures a bogus result if executed):
      • TODO stubs — compare host output against the literal
        "TODO_expected_value", so they can only ever fail.
      • ``expect.kind == "any"`` auto-pass placeholders (both JSON
        spacings) — the PDF-ingest "reviewer must tighten" marker; the
        rule passes unconditionally, manufacturing compliance.
      • Dangling-pipe commands (``grep ... |`` with nothing after the
        final pipe) — 129 enabled linux_ssh rows that always error
        (empty stdout + nonzero exit trips the run integrity guard) yet
        slipped past the old filter and inflated the failure count.

    Structural eligibility (``enabled``, ``runner_type != 'manual'``,
    ``review_status``, tenant scope, benchmark) stays inline per site —
    those legitimately differ (the scan path filters by an explicit
    runner_type, the matcher by ``!= 'manual'``).
    """
    cdef_text = cast(CompliancePlugin.check_definition, String)
    # check_definition is a plain ``json`` column (no ``.astext``); pull the
    # command out with the native json_extract_path_text (NULL when absent,
    # e.g. oscap rows — coalesced to '' so the guard never drops them).
    command_text = func.coalesce(
        func.json_extract_path_text(CompliancePlugin.check_definition, "command"), ""
    )
    return [
        ~cdef_text.ilike("%TODO%"),
        ~cdef_text.ilike('%%"kind": "any"%%'),
        ~cdef_text.ilike('%%"kind":"any"%%'),
        command_text.op("!~")(r"\|\s*$"),
    ]


def pick_benchmark_for_os(
    db: Session,
    tenant_id: int,
    os_normalized: Optional[str],
) -> Optional[BenchmarkOsMapping]:
    """Resolve the operator's mapping table to a single matched row.

    Returns ``None`` when the asset has no normalized OS or no mapping
    pattern is a prefix. The caller is responsible for treating a None
    result as "out of scope" — the package contract says scan-all skips
    such assets entirely.
    """
    if not os_normalized:
        return None
    os_lower = os_normalized.lower().strip()
    if not os_lower:
        return None

    # Pull every candidate row — tenant-scoped patterns + the platform-wide
    # rows (tenant_id IS NULL) that ship with seed data. Same query as the
    # benchmark-mappings management endpoints use.
    candidates = (
        db.query(BenchmarkOsMapping)
        .filter(
            or_(
                BenchmarkOsMapping.tenant_id == tenant_id,
                BenchmarkOsMapping.tenant_id.is_(None),
            ),
            BenchmarkOsMapping.is_active.is_(True),
        )
        .all()
    )

    matches: List[BenchmarkOsMapping] = []
    for m in candidates:
        pat = (m.os_pattern or "").lower().strip()
        if not pat:
            continue
        # Exact match OR prefix-with-hyphen-boundary. The hyphen boundary
        # is what stops 'windows-1' from matching 'windows-10' or
        # 'windows-11' (without it, the longest-wins rule would still
        # behave, but the boundary keeps the SQL-side filter exact when
        # an operator types something ambiguous).
        if os_lower == pat or os_lower.startswith(pat + "-"):
            matches.append(m)

    # Owner rule (23 Nov 2026): never check an OS against another version's
    # benchmark — a family catch-all like 'ubuntu' must not hand 18.04 the 22.04 rules.
    from .software_normaliser import versions_compatible
    refused = [m for m in matches if not versions_compatible(os_lower, m.benchmark_name)]
    if refused:
        logger.info("strict_matcher: os=%s refused other-version benchmark(s) %s",
                    os_normalized, [m.benchmark_name for m in refused])
    matches = [m for m in matches if m not in refused]

    if not matches:
        logger.debug(
            "strict_matcher: no benchmark for tenant_id=%s os=%s",
            tenant_id, os_normalized,
        )
        return None

    # Longest pattern wins; lower priority is the tie-breaker.
    matches.sort(key=lambda m: (-len((m.os_pattern or "")), (m.priority or 100)))
    picked = matches[0]
    logger.debug(
        "strict_matcher: tenant_id=%s os=%s → pattern=%s benchmark=%s",
        tenant_id, os_normalized, picked.os_pattern, picked.benchmark_name,
    )
    return picked


def applicable_plugins_for_asset(
    db: Session,
    tenant_id: int,
    os_normalized: Optional[str],
) -> Tuple[List[CompliancePlugin], Optional[str]]:
    """Return the enabled CIS plugin rows that apply to this asset's OS.

    Tuple shape: ``(plugins, benchmark_name)``. When the asset's OS
    doesn't resolve to a benchmark, returns ``([], None)`` — the package
    callers treat that as "no rules to run."

    Resolution order:
      1. Strict map (operator-owned ``BenchmarkOsMapping`` row).
      2. Soft fallback: walk ``CompliancePlugin.os_keys`` for the OS
         (and progressively-stripped version suffixes). Same lookup the
         /ip-peers "Asset Benchmarks" panel uses — keeping the two paths
         consistent so the UI doesn't show "1 benchmark available" while
         the scan path sees 0 applicable rules. Strict still wins when
         present; soft only fires when the operator hasn't mapped the OS.
    """
    benchmark_name = _os_benchmark_name(db, tenant_id, os_normalized)
    if not benchmark_name:
        return ([], None)
    return (_automated_rules_query(db.query(CompliancePlugin), tenant_id, benchmark_name).all(), benchmark_name)


def applicable_plugin_ids_for_os(db: Session, tenant_id: int, os_normalized: Optional[str]) -> set:
    """Ids of applicable_plugins_for_asset's rules: the same benchmark resolution and filter, without loading each
    rule's full row (callers that only filter results by rule id)."""
    benchmark_name = _os_benchmark_name(db, tenant_id, os_normalized)
    if not benchmark_name:
        return set()
    return {pid for (pid,) in _automated_rules_query(db.query(CompliancePlugin.id), tenant_id, benchmark_name)}


def _os_benchmark_name(db: Session, tenant_id: int, os_normalized: Optional[str]) -> Optional[str]:
    """Strict operator mapping first, else the soft os_keys fallback (see applicable_plugins_for_asset)."""
    mapping = pick_benchmark_for_os(db, tenant_id, os_normalized)
    if mapping is not None:
        return mapping.benchmark_name
    if not os_normalized:
        return None
    from .software_normaliser import benchmark_for_software_key
    benchmark_name = benchmark_for_software_key(db, os_normalized)
    if benchmark_name:
        logger.info(
            "strict_matcher: soft fallback resolved tenant_id=%s os=%s → %s "
            "(no operator-owned mapping)",
            tenant_id, os_normalized, benchmark_name,
        )
    return benchmark_name


def _automated_rules_query(q, tenant_id: int, benchmark_name: str):
    """The automated-rule filter shared by the full-row and the ids-only lookups."""
    # Per-tenant DB architecture: every row in this tenant's DB *is* this
    # tenant's, but the CIS plugin seed leaves tenant_id NULL on the
    # built-in rule rows (system-wide intent). Accept both: plugin
    # rows tagged with this tenant_id AND the system-wide NULL rows
    # — same pattern as the BenchmarkOsMapping lookup above. Without
    # this the matcher returns zero plugins on every seeded tenant.
    return (
        q
        .filter(
            or_(
                CompliancePlugin.tenant_id == tenant_id,
                CompliancePlugin.tenant_id.is_(None),
            ),
            CompliancePlugin.benchmark == benchmark_name,
            CompliancePlugin.enabled.is_(True),
            # Only scan-eligible rules count toward the denominator — same filter
            # the scanner (_do_scan_all) uses. Without this, ~synthesised rules
            # the scanner will never run were still counted as "applicable",
            # inflating the denominator and understating the pass rate (owner
            # rule #5: keep the exclusion set IDENTICAL across scanner / card
            # pass% / residual / full-posture).
            CompliancePlugin.review_status.in_(["approved", "auto_approved"]),
            # Well-formed-check exclusions (TODO / kind:any / dangling-pipe) —
            # shared with the scan path and _multi so they can never drift.
            *runnable_check_clauses(),
            # Manual / attestation rules are never auto pass/fail — keep them out
            # of the automated pass-rate denominator (same n/a scoring rule).
            CompliancePlugin.runner_type != "manual",
        )
    )


def applicable_benchmarks_for_asset(db: Session, tenant_id: int, asset) -> List[dict]:
    """Every benchmark that applies to an asset — its OS benchmark PLUS any
    benchmark covering software detected on the host.

    A real server is rarely "just an OS": a Windows box running SQL Server, a
    Linux host running PostgreSQL, etc. The OS benchmark alone understates the
    asset's true compliance surface. This walks ``asset.detected_software_json``
    (populated by the Connect-Wizard probe / agent inventory and normalised via
    ``software_normaliser``) and adds each software's benchmark so posture
    aggregates across the whole stack.

    Returns ``[{"benchmark": name, "source": "os"|"software",
    "software_key": str|None}]`` — de-duplicated, OS first.
    """
    out: List[dict] = []
    seen = set()

    os_norm = getattr(asset, "os_normalized", None)
    mapping = pick_benchmark_for_os(db, tenant_id, os_norm)
    os_bench = mapping.benchmark_name if mapping is not None else None
    if not os_bench and os_norm:
        from .software_normaliser import benchmark_for_software_key
        os_bench = benchmark_for_software_key(db, os_norm)
    if os_bench:
        seen.add(os_bench)
        out.append({"benchmark": os_bench, "source": "os", "software_key": None})

    software = getattr(asset, "detected_software_json", None) or []
    if isinstance(software, list) and software:
        from .software_normaliser import (
            benchmark_for_software_key, all_os_key_tokens, software_key_could_match,
        )
        # Pre-filter the per-package benchmark lookup: one query for every
        # advertised os_key token, then skip packages that can't match (the N+1
        # that made manual-checks / benchmark-match ~60s on a 1000+ app host).
        all_tokens = all_os_key_tokens(db)
        for item in software:
            if not isinstance(item, dict):
                continue
            key = item.get("software_key")
            bench = item.get("benchmark_name")
            if not bench and key and software_key_could_match(all_tokens, key):
                bench = benchmark_for_software_key(db, key)
            if bench and bench not in seen:
                seen.add(bench)
                out.append({"benchmark": bench, "source": "software", "software_key": key})
    return out


def applicable_plugins_for_asset_multi(
    db: Session, tenant_id: int, asset,
) -> Tuple[List[CompliancePlugin], List[dict]]:
    """Multi-benchmark variant of ``applicable_plugins_for_asset``.

    Returns ``(plugins, benchmarks)`` where ``plugins`` is the union of enabled
    rules across the asset's OS benchmark + every software benchmark, and
    ``benchmarks`` is the list from ``applicable_benchmarks_for_asset`` enriched
    with a per-benchmark ``rule_count``.
    """
    benchmarks = applicable_benchmarks_for_asset(db, tenant_id, asset)
    if not benchmarks:
        return ([], [])
    names = [b["benchmark"] for b in benchmarks]
    plugins = (
        db.query(CompliancePlugin)
        .filter(
            or_(
                CompliancePlugin.tenant_id == tenant_id,
                CompliancePlugin.tenant_id.is_(None),
            ),
            CompliancePlugin.benchmark.in_(names),
            CompliancePlugin.enabled.is_(True),
            # Scan-eligible only — matches the scanner + applicable_plugins_for_asset
            # so the denominator never counts rules the scanner won't run (rule #5).
            CompliancePlugin.review_status.in_(["approved", "auto_approved"]),
            CompliancePlugin.runner_type != "manual",
            *runnable_check_clauses(),
        )
        .all()
    )
    from collections import Counter
    counts = Counter(p.benchmark for p in plugins)
    for b in benchmarks:
        b["rule_count"] = counts.get(b["benchmark"], 0)
    return (plugins, benchmarks)


def applicable_manual_plugins_for_asset(
    db: Session, tenant_id: int, asset,
) -> Tuple[List[CompliancePlugin], List[dict]]:
    """Manual / attestation rules that apply to an asset — the human-attested
    companion to ``applicable_plugins_for_asset_multi`` (which returns only the
    automatable rules).

    Same benchmark resolution (OS benchmark + every merged software benchmark),
    but ``runner_type == 'manual'``. These are the CIS items a scanner can't
    verify — a human confirms them — so they belong in a per-asset "manual
    checks" tab alongside the automated scan, NOT in the automated pass-rate.

    Only genuinely-unwritten TODO stubs are excluded. NOTE the deliberate
    difference from the automated path: ``expect.kind == 'any'`` is NOT
    excluded here. For an automated rule kind:any is a hollow auto-pass; for a
    manual rule it is *normal* — the check has no machine expectation because a
    human decides. These rows carry full title / description / audit-steps /
    remediation (they are real CIS attestation items), so excluding them would
    hide the majority of an asset's manual checks. Returns ``(plugins,
    benchmarks)`` like the ``_multi`` variant, with a per-benchmark
    ``manual_count``.
    """
    benchmarks = applicable_benchmarks_for_asset(db, tenant_id, asset)
    if not benchmarks:
        return ([], [])
    names = [b["benchmark"] for b in benchmarks]
    plugins = _manual_rules_query(db.query(CompliancePlugin), tenant_id, names).all()
    from collections import Counter
    counts = Counter(p.benchmark for p in plugins)
    for b in benchmarks:
        b["manual_count"] = counts.get(b["benchmark"], 0)
    return (plugins, benchmarks)


def _manual_rules_query(q, tenant_id: int, names):
    """The manual-rule filter shared by the full-row and the ids-only lookups (one rule, two shapes)."""
    cdef = cast(CompliancePlugin.check_definition, String)
    return q.filter(
        or_(
            CompliancePlugin.tenant_id == tenant_id,
            CompliancePlugin.tenant_id.is_(None),
        ),
        CompliancePlugin.benchmark.in_(names),
        CompliancePlugin.enabled.is_(True),
        CompliancePlugin.runner_type == "manual",
        # Only exclude genuinely unwritten stubs. kind:any is intentionally
        # kept — see docstring (it is the normal shape of a manual check).
        ~cdef.ilike("%TODO%"),
    )


def manual_plugin_ids_for_asset(db: Session, tenant_id: int, asset) -> set:
    """Ids of the manual (attested) rules that apply to an asset. Owner's call: a human pass/fail is a CIS
    verdict like an automated one (one combined score, as the asset card and _asset_own_compliance count),
    so every "current results only" filter must keep these ids beside the automated ones."""
    try:
        names = sorted({b["benchmark"] for b in applicable_benchmarks_for_asset(db, tenant_id, asset)})
        if not names:
            return set()
        # Ids only, once per benchmark set in this request: loading every manual rule's full row per asset
        # made the Inventory overview take seconds.
        cache = db.info.setdefault("_manual_rule_ids", {})
        key = (tenant_id, tuple(names))
        if key not in cache:
            cache[key] = {pid for (pid,) in _manual_rules_query(db.query(CompliancePlugin.id), tenant_id, names)}
        return set(cache[key])
    except Exception:  # noqa: BLE001 - a failed lookup must not break the caller's CIS numbers
        logger.warning("manual rule lookup failed for asset %s", getattr(asset, "id", None), exc_info=True)
        db.rollback()
        return set()
