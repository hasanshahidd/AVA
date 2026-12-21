"""Rebuild one asset's CIS dashboard rows (scan sessions, latest results, posture) from its run history.

One function for every path: the backfill script, the nightly sweep and the debounced refresh after a run is
recorded (_finalize_run → schedule_refresh). Runs are immutable, so a rebuild is idempotent: it deletes the asset's
derived rows and writes them again.

Numbers follow assets-overview exactly: the latest row per rule (started_at, then id), only the rules the asset's
currently matched benchmark applies (plus its manual rules once it has results), score = passed / (passed + failed),
None when nothing passed or failed.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from .models import CisAssetPosture, CisLatestResult, CisScanSession

logger = logging.getLogger(__name__)

GAP = timedelta(minutes=5)        # history without a scan id: rows closer than this are one scan (as the old UI did)
STUCK = timedelta(minutes=30)     # a pending row older than this no longer holds its scan open
PARTIAL_SHARE = 0.5               # a scan that checked fewer than half the applicable rules is a partial run
REAL = ("passed", "failed", "error", "skipped")
CRIT_HIGH = ("critical", "high")

_RUNS_SQL = text("""
SELECT r.id, r.plugin_id, r.status, r.started_at, r.completed_at, r.scan_session_id, r.executed_by_agent_id,
       r.connection_id, r.triggered_by, r.triggered_by_user_id, r.error_message, left(r.result_summary, 300) AS summary,
       p.runner_type, lower(coalesce(p.severity, '')) AS severity, p.benchmark, p.rule_id, p.benchmark_section_path,
       c.integration_type
FROM grc_compliance_plugin_runs r
JOIN grc_compliance_plugins p ON p.id = r.plugin_id
LEFT JOIN grc_integration_connections c ON c.id = r.connection_id
WHERE r.tenant_id = :t AND r.asset_id = :a AND r.is_leaked IS NOT TRUE AND r.started_at IS NOT NULL
ORDER BY r.started_at, r.id
""")

# error_message → short code. Several codes are already written as the message itself (not_checked, ...).
_ERROR_PATTERNS = (
    ("scap_content_missing", ("datastream", "scap content", "ssg-")),
    ("oscap_rule_missing", ("not present in oscap", "not in oscap result", "rule not found in")),
    ("oscap_no_results", ("no results file", "produced no result")),
    ("oscap_not_installed", ("openscap is not installed", "oscap: command not found", "oscap not installed")),
    ("access_denied", ("access is denied", "access denied", "unauthori", "permission denied", "401", "403")),
    ("timeout", ("timed out", "timeout")),
    ("unreachable", ("could not resolve", "unreachable", "connection refused", "no route to host", "host key")),
    ("no_connection_for_runner", ("needs a", "login, and this asset")),
)


def error_code(message: Optional[str], summary: Optional[str] = None) -> str:
    msg = (message or "").strip()
    if re.fullmatch(r"[a-z][a-z0-9_]{2,39}", msg):
        return msg
    hay = f"{msg} {summary or ''}".lower()
    for code, needles in _ERROR_PATTERNS:
        if any(n in hay for n in needles):
            return code
    return "other"


def section_of(rule_id: Optional[str], section_path: Optional[str] = None) -> Optional[str]:
    """CIS number's first segment ("18.10.43.6" → "18"). SCAP ids (oscap rules) carry no number → None."""
    for s in (rule_id, section_path):
        m = re.match(r"\s*(?:§\s*)?(\d{1,3})(?:\.|\s|$)", s or "")
        if m:
            return m.group(1)
    return None


def method_of(row) -> str:
    if row["runner_type"] == "manual":
        return "manual"
    return "agent" if row["executed_by_agent_id"] else "agentless"


def _mode(values):
    vals = [v for v in values if v is not None]
    return Counter(vals).most_common(1)[0][0] if vals else None


def applicable_for(db: Session, tenant_id: int, asset, has_results: bool, cache: Optional[dict] = None):
    """(automated ids, manual ids counted, matched benchmark): the same set assets-overview scores over."""
    from grc.modules.compliance_plugins.services.strict_matcher import (
        applicable_plugins_for_asset, manual_plugin_ids_for_asset)
    if not asset.os_normalized:
        return set(), set(), None
    cache = cache if cache is not None else {}
    if asset.os_normalized not in cache:
        plugins, bench = applicable_plugins_for_asset(db, tenant_id, asset.os_normalized)
        cache[asset.os_normalized] = (frozenset(p.id for p in plugins), bench)
    auto, bench = cache[asset.os_normalized]
    manual = manual_plugin_ids_for_asset(db, tenant_id, asset) if auto and has_results else set()
    return set(auto), manual - set(auto), bench


def _group(rows) -> List[list]:
    """Rows → scans: one per scan_session_id; rows without one join the previous id-less scan when they started
    within GAP of its newest row. Ordered by each scan's first row."""
    groups: Dict[str, list] = {}
    order: List[str] = []
    inf_key, inf_last = None, None
    for r in rows:
        if r["scan_session_id"]:
            key = r["scan_session_id"]
        else:
            if inf_key is None or r["started_at"] - inf_last > GAP:
                inf_key = f"inf-{r['id']}"
            inf_last = r["started_at"]
            key = inf_key
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)
    return [(k, groups[k]) for k in order]


def _count(state: dict, scope: Optional[set], sev: dict):
    c = Counter()
    for pid, st in state.items():
        if scope is not None and pid not in scope:
            continue
        c[st["status"]] += 1
        if st["status"] == "failed" and sev.get(pid) in CRIT_HIGH:
            c["crit_high"] += 1
    p, f = c["passed"], c["failed"]
    return c, (round(p / (p + f) * 100, 1) if p + f else None)


def build(rows, scope: Optional[set], applicable_n: int, now: datetime):
    """Pure part of the rebuild: (sessions, final state). `scope` None = every rule counts (asset without a
    benchmark, as assets-overview)."""
    state: Dict[int, dict] = {}       # plugin → latest row (any status, as assets-overview counts)
    real: Dict[int, dict] = {}        # plugin → {status, prev, changed_at}: real verdicts only (no pending/running)
    sev = {}
    sessions = []
    for key, grp in _group(rows):
        in_scope = [r for r in grp if scope is None or r["plugin_id"] in scope]
        before = {r["plugin_id"]: real.get(r["plugin_id"], {}).get("status") for r in in_scope}
        last_in_run = {}
        for r in grp:
            pid = r["plugin_id"]
            sev[pid] = r["severity"]
            state[pid] = {"status": r["status"], "row": r}
            last_in_run[pid] = r
            if r["status"] in REAL:
                old = real.get(pid)
                if old is None or old["status"] != r["status"]:
                    real[pid] = {"status": r["status"], "prev": old["status"] if old else None, "changed_at": r["started_at"]}
        if not in_scope:
            continue                  # a scan of a superseded benchmark: nothing it found counts today
        after = {pid: real.get(pid, {}).get("status") for pid in before}
        flips = Counter((before[p], after[p]) for p in before)
        counts, score = _count(state, scope, sev)
        run = Counter(last_in_run[p]["status"] for p in before)
        methods = Counter(method_of(r) for r in grp)
        method = methods.most_common(1)[0][0]
        open_rows = [r for r in grp if r["status"] in ("pending", "running") and now - r["started_at"] < STUCK]
        done = [r["completed_at"] for r in grp if r["completed_at"]]
        sessions.append({
            "session_key": key, "inferred": key.startswith("inf-"),
            "started_at": grp[0]["started_at"], "last_row_at": grp[-1]["started_at"],
            "completed_at": max(done) if done else None,
            "method": method, "mixed_method": len(methods) > 1,
            "integration_type": _mode(r["integration_type"] for r in grp if method_of(r) == "agentless"),
            "agent_id": _mode(r["executed_by_agent_id"] for r in grp),
            "connection_id": _mode(r["connection_id"] for r in grp),
            "triggered_by": _mode(r["triggered_by"] for r in grp),
            "triggered_by_user_id": _mode(r["triggered_by_user_id"] for r in grp),
            "rules_checked": len(before),
            "run_passed": run["passed"], "run_failed": run["failed"], "run_error": run["error"], "run_na": run["skipped"],
            "passed": counts["passed"], "failed": counts["failed"], "error": counts["error"], "na": counts["skipped"],
            "crit_high_failed": counts["crit_high"], "score_after": score,
            "newly_failed": flips[("passed", "failed")], "newly_fixed": flips[("failed", "passed")],
            "newly_errored": sum(n for (b, a), n in flips.items() if b in ("passed", "failed") and a == "error"),
            "is_partial": bool(applicable_n) and len(before) < applicable_n * PARTIAL_SHARE,
            "settled": not open_rows,
        })
    for i, s in enumerate(sessions, 1):
        s["seq"] = i
    return sessions, state, real, sev


def refresh_asset(db: Session, tenant_id: int, asset_id: int, *, cache: Optional[dict] = None,
                  now: Optional[datetime] = None) -> Optional[dict]:
    """Rewrite this asset's grc_cis_* rows. Caller commits. Returns the posture row (None = not an inventory asset)."""
    from grc.models import ITAsset
    now = now or datetime.utcnow()
    p = {"t": tenant_id, "a": asset_id}
    for model in (CisScanSession, CisLatestResult, CisAssetPosture):
        db.query(model).filter(model.tenant_id == tenant_id, model.asset_id == asset_id).delete(synchronize_session=False)
    asset = db.get(ITAsset, asset_id)
    if asset is None or asset.tenant_id != tenant_id or (asset.status or "") == "adhoc" \
            or (asset.last_seen_source or "") == "pentest-adhoc":
        return None
    rows = db.execute(_RUNS_SQL, p).mappings().all()
    auto, manual, bench = applicable_for(db, tenant_id, asset, bool(rows), cache)
    applicable = auto | manual
    scope = applicable or None
    sessions, state, real, sev = build(rows, scope, len(applicable), now)

    if sessions:
        db.bulk_insert_mappings(CisScanSession, [{**s, "tenant_id": tenant_id, "asset_id": asset_id} for s in sessions])
    latest = []
    for pid, st in state.items():
        if scope is not None and pid not in scope:
            continue
        r, rl = st["row"], real.get(pid, {})
        latest.append({
            "tenant_id": tenant_id, "asset_id": asset_id, "plugin_id": pid, "status": st["status"],
            "prev_status": rl.get("prev"), "status_changed_at": rl.get("changed_at"), "last_run_id": r["id"],
            "started_at": r["started_at"], "method": method_of(r), "benchmark": r["benchmark"],
            "section": section_of(r["rule_id"], r["benchmark_section_path"]), "severity": r["severity"] or None,
            "error_code": error_code(r["error_message"], r["summary"]) if st["status"] == "error" else None,
        })
    if latest:
        db.bulk_insert_mappings(CisLatestResult, latest)

    counts, score = _count(state, scope, sev)
    answered = {pid for pid in manual if pid in state}
    methods = Counter(s["method"] for s in sessions)
    posture = {
        "tenant_id": tenant_id, "asset_id": asset_id, "matched_benchmark": bench, "applicable": len(applicable),
        "passed": counts["passed"], "failed": counts["failed"], "error": counts["error"], "na": counts["skipped"],
        "manual_pending": len(manual - answered), "never_run": len(auto - set(state)),
        "crit_high_failed": counts["crit_high"], "score": score,
        "last_scan_at": rows[-1]["started_at"] if rows else None,
        "last_method": sessions[-1]["method"] if sessions else None,
        "scans": len(sessions), "agent_scans": methods["agent"], "agentless_scans": methods["agentless"],
        "manual_scans": methods["manual"], "refreshed_at": now,
    }
    db.bulk_insert_mappings(CisAssetPosture, [posture])
    return posture


def inventory_asset_ids(db: Session, tenant_id: Optional[int] = None) -> List[tuple]:
    sql = ("SELECT tenant_id, id FROM grc_it_assets WHERE coalesce(status, '') <> 'adhoc' "
           "AND coalesce(last_seen_source, '') <> 'pentest-adhoc'" + (" AND tenant_id = :t" if tenant_id else "")
           + " ORDER BY tenant_id, id")
    return [tuple(r) for r in db.execute(text(sql), {"t": tenant_id}).all()]


def refresh_all(db: Session, tenant_id: Optional[int] = None, *, log_every: int = 200) -> int:
    """Every inventory asset of this DB (or one tenant), one commit per asset so a failure loses one asset only."""
    cache: dict = {}
    done = 0
    for tid, aid in inventory_asset_ids(db, tenant_id):
        try:
            refresh_asset(db, tid, aid, cache=cache)
            db.commit()
            done += 1
        except Exception:  # noqa: BLE001 - one bad asset must not stop the sweep
            db.rollback()
            logger.exception("cis dashboard refresh failed for asset %s", aid)
        if log_every and done and done % log_every == 0:
            logger.info("cis dashboard refresh: %d assets", done)
    return done


# ── debounced refresh after results land ───────────────────────────────────────────────────────────────────────────
QUIET = 15.0       # seconds without a new result on an asset before its rows are rebuilt (a 500-rule scan = 1 rebuild)
_lock = threading.Lock()
_due: Dict[tuple, list] = {}      # (engine id, tenant, asset) → [engine, last touch]
_worker: Optional[threading.Thread] = None


def schedule_refresh(bind, tenant_id: int, asset_id: Optional[int]) -> None:
    """Ask for a rebuild of this asset once its results stop arriving. One background thread, one DB connection."""
    global _worker
    if not asset_id or bind is None:
        return
    with _lock:
        _due[(id(bind), tenant_id, asset_id)] = [bind, time.monotonic()]
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_drain, name="cis-dashboard-refresh", daemon=True)
            _worker.start()


def _drain() -> None:
    global _worker
    while True:
        with _lock:
            if not _due:
                _worker = None
                return
            now = time.monotonic()
            ready = [k for k, (_, t) in _due.items() if now - t >= QUIET]
            jobs = [(k, _due.pop(k)[0]) for k in ready]
        for (_, tid, aid), bind in jobs:
            s = Session(bind=bind)
            try:
                refresh_asset(s, tid, aid)
                s.commit()
            except Exception:  # noqa: BLE001 - logged; the nightly sweep rebuilds it anyway
                s.rollback()
                logger.exception("cis dashboard refresh failed for asset %s", aid)
            finally:
                s.close()
        if not jobs:
            time.sleep(1.0)
