"""FX-N: one basis per number (pure checks, no DB).

- the Python sweep-host test equals the SQL predicate the dashboards filter with;
- choke-point reach buckets partition the DISTINCT findings (the four KPIs add up to the total);
- the effective due date (SLA) backs every overdue count;
- the exec summary names the hosts behind its critical/high findings;
- fleet CIS rollup counts every scored host it is handed (sweep hosts included on the CIS-page basis).
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

from tests.test_uncredentialed_inventory_filter import CASES, db  # noqa: F401  (fixture)

from grc.models import ITAsset
from grc.modules.vuln_management._adhoc_filter import is_uncredentialed_sweep, not_uncredentialed
from grc.modules.vuln_management.run_filters import partition_reach
from grc.modules.vuln_management.sla_due import DEFAULT_DAYS, effective_due
from grc.modules.exec_dashboard.service import summarize
from grc.modules.it_assets.scoring import fleet_cis_rollup


def test_python_sweep_test_equals_the_sql_predicate(db):  # noqa: F811
    kept_sql = {a.name for a in db.query(ITAsset).filter(*not_uncredentialed()).all()}
    kept_py = {a.name for a in db.query(ITAsset).all() if not is_uncredentialed_sweep(a)}
    assert kept_py == kept_sql == {n for n, _, _, keep in CASES if keep}


def test_reach_buckets_partition_distinct_findings():
    buckets = {"reachable": {1}, "undeterminable": {3}, "severed": {2, 4}, "not_calculated": {5}}
    members = {1: [1, 2], 3: [3], 4: [4], 5: [5]}   # finding 1 = records 1 (reachable) + 2 (severed)
    got = {b: partition_reach(buckets, members, [b]) for b in buckets}
    assert got["reachable"] == {1, 2} and got["severed"] == {4}   # finding 1 counts once, as reachable
    per_bucket = [sum(1 for rid, m in members.items() if set(m) <= got[b]) for b in buckets]
    assert sum(per_bucket) == len(members)


def test_effective_due_date_is_stored_else_detection_plus_sla():
    d0 = datetime(2026, 9, 26)
    assert effective_due(None, d0, "critical", DEFAULT_DAYS) == d0 + timedelta(days=7)
    assert effective_due(d0 + timedelta(days=1), d0, "critical", DEFAULT_DAYS) == d0 + timedelta(days=1)
    assert effective_due(None, None, "critical", DEFAULT_DAYS) is None


def test_exec_summary_names_the_hosts_behind_critical_and_high():
    now = datetime(2026, 11, 30)
    V = lambda i, sev: {"id": i, "severity": sev, "status": "open", "source": None, "discovered_at": now,  # noqa: E731
                        "kev_flag": False, "public_exploit_count": None, "exploitdb_count": None, "epss_score": None,
                        "cve_id": None, "affected_host": None, "nvd_last_synced_at": None, "public_exploit_synced_at": None}
    out = summarize([V(1, "critical"), V(2, "high"), V(3, "medium")], [(1, 296), (2, 304), (3, 60)],
                    {296: ("DESKTOP-CE3EFJB", False), 304: ("demo", True), 60: ("x", True)}, None, now, resolved=["closed"])
    assert out["findings"]["crit_high_asset_ids"] == [296, 304]


def test_fleet_cis_counts_a_scored_sweep_host():
    hosts = [SimpleNamespace(id=i, name=f"h{i}", criticality=None) for i in (60, 296)]
    out = fleet_cis_rollup({296: {"m1": "passed", "m2": "passed"}}, hosts)   # two manual attestations
    assert out["scanned"] == 1 and out["unscanned"] == 1 and out["scores"] == {"296": 100.0}
