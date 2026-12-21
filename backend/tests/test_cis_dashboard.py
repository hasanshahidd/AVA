"""CIS dashboard: scan sessions, per-run diffs, posture parity with assets-overview, and every read endpoint, on a
scratch Postgres with a small hand-checked history (docs/cis-dashboard/PLAN.md §4.4)."""
import importlib
from datetime import datetime, timedelta

import pytest

from tests.pg_scratch import scratch_session

refresh = importlib.import_module("grc.modules.cis_dashboard.refresh")
filters = importlib.import_module("grc.modules.cis_dashboard.filters")
estate = importlib.import_module("grc.modules.cis_dashboard.estate")
estate_assets = importlib.import_module("grc.modules.cis_dashboard.estate_assets")
asset_api = importlib.import_module("grc.modules.cis_dashboard.asset")
cp = importlib.import_module("grc.modules.compliance_plugins.router")

NOW = datetime.utcnow().replace(microsecond=0)
T0 = NOW - timedelta(days=10)
BENCH = "CIS Ubuntu 22.04"


def test_error_code_and_section():
    assert refresh.error_code("agent_cannot_run_shell") == "agent_cannot_run_shell"
    assert refresh.error_code("oscap failed", "SCAP datastream missing on the server") == "scap_content_missing"
    assert refresh.error_code("WinRM: Access is denied.") == "access_denied"
    assert refresh.error_code("something odd happened") == "other"
    assert refresh.section_of("18.10.43.6") == "18"
    assert refresh.section_of("5") == "5"
    assert refresh.section_of("mount_option_dev_shm_nosuid") is None
    assert refresh.section_of("xccdf_rule", "4 Logging") == "4"


def _seed(db):
    from grc.models import BenchmarkOsMapping, CompliancePlugin, CompliancePluginRun, ITAsset, Tenant
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.flush()
    db.add(BenchmarkOsMapping(tenant_id=None, os_pattern="ubuntu-22.04", benchmark_name=BENCH))

    def rule(rid, sev, runner="shell", bench=BENCH):
        return CompliancePlugin(tenant_id=None, plugin_key=f"k{rid}{bench}", benchmark=bench, rule_id=rid, title=f"Rule {rid}",
                                severity=sev, runner_type=runner, check_definition={"cmd": "x"},
                                review_status="approved", enabled=True, remediation="fix it", rationale="because")
    r1, r2, r3, r4 = rule("1.1.1", "high"), rule("1.2", "critical"), rule("5.1", "medium"), rule("5.2", "low")
    man = rule("6.1", "medium", runner="manual")
    old = rule("9.9", "high", bench="RETIRED")
    db.add_all([r1, r2, r3, r4, man, old])
    a1 = ITAsset(tenant_id=1, name="srv-a", asset_type="infrastructure", status="active", os_normalized="ubuntu-22.04",
                 os_family="linux", criticality="critical")
    a2 = ITAsset(tenant_id=1, name="srv-b", asset_type="infrastructure", status="active", os_normalized="ubuntu-22.04",
                 os_family="linux", criticality="low")
    a3 = ITAsset(tenant_id=1, name="no-os", asset_type="infrastructure", status="active")
    adhoc = ITAsset(tenant_id=1, name="adhoc", asset_type="infrastructure", status="adhoc")
    db.add_all([a1, a2, a3, adhoc])
    db.flush()

    def run(a, p, st, at, sid=None, err=None):
        db.add(CompliancePluginRun(tenant_id=1, plugin_id=p.id, asset_id=a.id, status=st, started_at=at,
                                   completed_at=at + timedelta(seconds=30), triggered_by="scan_all", scan_session_id=sid,
                                   error_message=err, result_summary=f"found {st}"))
    # a1, run 1 (history, no id): 2 passed, 1 failed, 1 error
    for i, (p, st) in enumerate(((r1, "passed"), (r2, "failed"), (r3, "passed"), (r4, "error"))):
        run(a1, p, st, T0 + timedelta(seconds=i * 20), err="SCAP datastream missing" if st == "error" else None)
    run(a1, old, "failed", T0 + timedelta(hours=12))            # a superseded benchmark's scan: not a run today
    # a1, run 2 (history): r1 passed→failed, r2 failed→passed, r4 error→failed
    for i, (p, st) in enumerate(((r1, "failed"), (r2, "passed"), (r3, "passed"), (r4, "failed"))):
        run(a1, p, st, T0 + timedelta(days=1, seconds=i * 20))
    # a1, run 3 (scan id): one-rule recheck, r3 passed→failed (partial)
    run(a1, r3, "failed", T0 + timedelta(days=2), sid="scan-3")
    # a1, run 4: a person answers the manual rule
    run(a1, man, "passed", T0 + timedelta(days=2, hours=1))
    # a2: full scan 9 days ago, then a recheck yesterday that fixes r3
    for i, (p, st) in enumerate(((r1, "passed"), (r2, "passed"), (r3, "failed"), (r4, "passed"))):
        run(a2, p, st, T0 + timedelta(days=1, seconds=i), sid="b-1")
    run(a2, r3, "passed", NOW - timedelta(days=1), sid="b-2")
    db.commit()
    return {"a1": a1.id, "a2": a2.id, "a3": a3.id, "adhoc": adhoc.id, "r1": r1.id, "r2": r2.id, "r3": r3.id, "r4": r4.id}


_ROOTS = ("grc_compliance_plugin_runs", "grc_benchmark_os_mappings", "grc_cis_latest_result", "grc_cis_asset_posture",
          "grc_cis_scan_session")


def _tables():
    """Only the tables these paths touch, plus every table their foreign keys reach (the full schema takes minutes)."""
    from grc.models import Base
    need, todo = set(), list(_ROOTS)
    while todo:
        t = Base.metadata.tables[todo.pop()]
        if t.name in need:
            continue
        need.add(t.name)
        todo += [fk.column.table.name for fk in t.foreign_keys]
    return [t for t in Base.metadata.sorted_tables if t.name in need]


@pytest.fixture(scope="module")
def env():
    with scratch_session() as db, pytest.MonkeyPatch.context() as mp:
        from grc.models import Base
        Base.metadata.create_all(db.get_bind(), tables=_tables())
        ids = _seed(db)
        for m in (estate_assets, asset_api):
            mp.setattr(m, "tenant", lambda d, u: 1)
        mp.setattr(estate, "_tenant", lambda d, u: 1)
        mp.setattr(cp, "get_user_primary_tenant", lambda u, d: 1)
        filters._cache.clear()
        assert refresh.refresh_all(db) == 3          # the ad-hoc pentest target is not inventory
        yield db, ids


def _sessions(db, aid):
    from grc.modules.cis_dashboard.models import CisScanSession
    return db.query(CisScanSession).filter_by(asset_id=aid).order_by(CisScanSession.seq).all()


def test_sessions_carry_forward_and_flips(env):
    db, ids = env
    s = _sessions(db, ids["a1"])
    assert [x.seq for x in s] == [1, 2, 3, 4]
    assert [x.inferred for x in s] == [True, True, False, True]
    assert [x.score_after for x in s] == [66.7, 50.0, 25.0, 40.0]
    assert (s[0].passed, s[0].failed, s[0].error) == (2, 1, 1)
    assert (s[1].newly_failed, s[1].newly_fixed, s[1].newly_errored) == (1, 1, 0)
    assert (s[2].rules_checked, s[2].is_partial, s[2].newly_failed) == (1, True, 1)
    assert s[3].method == "manual" and s[3].is_partial
    assert s[0].rules_checked == 4 and not s[0].is_partial


def test_posture_matches_assets_overview(env):
    db, ids = env
    from grc.modules.cis_dashboard.models import CisAssetPosture
    ov = {a["id"]: a for g in cp.assets_overview(db=db, current_user=None)["groups"] for a in g["assets"]}
    for aid in (ids["a1"], ids["a2"], ids["a3"]):
        p = db.get(CisAssetPosture, aid)
        assert (p.passed, p.failed, p.score) == (ov[aid]["passed"], ov[aid]["failed"], ov[aid]["pass_rate"]), aid
        assert p.matched_benchmark == ov[aid]["matched_benchmark"]
    p1 = db.get(CisAssetPosture, ids["a1"])
    assert (p1.applicable, p1.manual_pending, p1.crit_high_failed, p1.scans) == (5, 0, 1, 4)
    assert db.get(CisAssetPosture, ids["a3"]).score is None


def test_refresh_is_idempotent(env):
    db, ids = env
    before = [(x.session_key, x.score_after) for x in _sessions(db, ids["a1"])]
    refresh.refresh_asset(db, 1, ids["a1"])
    db.commit()
    assert [(x.session_key, x.score_after) for x in _sessions(db, ids["a1"])] == before


def test_summary_and_count(env):
    db, ids = env
    f = filters.Filt()
    t = estate.summary(count_only=False, f=f, db=db, user=None)["totals"]
    assert (t["assets"], t["scanned"], t["no_benchmark"]) == (3, 2, 1)
    assert (t["passed"], t["failed"]) == (6, 3)
    assert t["score"] == 66.7
    assert estate.summary(count_only=True, f=filters.Filt(criticality=["low"]), db=db, user=None) == {"assets": 1}
    assert estate.summary(count_only=True, f=filters.Filt(band=["weak"]), db=db, user=None) == {"assets": 1}


def test_trend_by_benchmark_heatmap(env):
    db, _ = env
    pts = estate.trend(days=30, f=filters.Filt(), db=db, user=None)["points"]
    assert pts[-1]["score"] == 66.7 and pts[-1]["scanned"] == 2
    assert pts[0]["score"] is None
    b = estate.by_benchmark(f=filters.Filt(), db=db, user=None)["benchmarks"]
    assert b[0]["benchmark"] == BENCH and b[0]["assets"] == 2 and len(b[0]["scores"]) == 2
    h = estate.heatmap(benchmark=None, by="criticality", f=filters.Filt(), db=db, user=None)
    assert h["benchmark"] == BENCH
    assert {s["section"] for s in h["sections"]} == {"1", "5", "6"}
    cell = next(c for c in h["cells"] if c["section"] == "5" and c["group"] == "critical")
    assert (cell["passed"], cell["failed"]) == (0, 2)


def test_top_rules_drift_errors(env):
    db, ids = env
    top = estate.top_rules(limit=10, offset=0, f=filters.Filt(), db=db, user=None)
    assert top["total"] == 3 and top["rules"][0]["plugin_id"] == ids["r1"]     # high beats medium / low
    d = estate.drift(days=30, f=filters.Filt(), db=db, user=None)
    assert d["totals"]["newly_failing"] == 2                                      # r1 and r3 on srv-a
    assert estate.errors(f=filters.Filt(), db=db, user=None)["total"] == 0        # the error was replaced


def test_assets_movers_rule(env):
    db, ids = env
    rows = estate_assets.assets(sort="change", dir="asc", preset="all", skip=0, limit=25, f=filters.Filt(), db=db, user=None)
    assert rows["total"] == 2
    first = rows["assets"][0]
    assert first["id"] == ids["a1"] and first["latest"] == 40.0 and first["previous"] == 25.0 and len(first["points"]) == 4
    m = estate_assets.movers(window="30d", limit=5, f=filters.Filt(), db=db, user=None)
    assert [x["id"] for x in m["improving"]] == [ids["a2"]] and m["improving"][0]["change"] == 25.0
    assert [x["id"] for x in m["declining"]] == [ids["a1"]]                      # 66.7 → 40.0
    r = estate_assets.rule(plugin_id=ids["r1"], f=filters.Filt(), db=db, user=None)
    assert r["tiles"]["failed"] == 1 and r["tiles"]["passed"] == 1 and len(r["history"]) == 90
    assert r["history"][-1]["failing"] == 1
    ra = estate_assets.rule_assets(plugin_id=ids["r1"], skip=0, limit=25, format="json", f=filters.Filt(), db=db, user=None)
    assert ra["assets"][0]["status"] == "failed" and ra["assets"][0]["found"] == "found failed"
    csv = estate_assets.rule_assets(plugin_id=ids["r1"], skip=0, limit=25, format="csv", f=filters.Filt(), db=db, user=None)
    assert b"srv-a" in csv.body


def test_asset_posture_runs_diff_compare(env):
    db, ids = env
    a = ids["a1"]
    p = asset_api.posture(asset_id=a, db=db, user=None)
    assert p["posture"]["score"] == 40.0 and len(p["last_runs"]) == 2
    sec5 = next(s for s in p["sections"] if s["section"] == "5")
    assert (sec5["passed"], sec5["failed"]) == (0, 2)
    rules = asset_api.rules(asset_id=a, status="failed", severity="", section="", changed=False, q="", skip=0, limit=50, db=db, user=None)
    assert rules["total"] == 3
    runs = asset_api.scan_runs(asset_id=a, limit=50, db=db, user=None)["runs"]
    assert [r["seq"] for r in runs] == [4, 3, 2, 1] and runs[0]["change"] == 15.0
    run2 = next(r for r in runs if r["seq"] == 2)
    d = asset_api.run_diff(asset_id=a, key=run2["session_key"], db=db, user=None)
    assert [x["plugin_id"] for x in d["newly_failing"]] == [ids["r1"]]
    assert [x["plugin_id"] for x in d["newly_passing"]] == [ids["r2"]]
    assert [(x["before"], x["after"]) for x in d["other_flips"]] == [("error", "failed")]
    assert d["previous"]["seq"] == 1
    d3 = asset_api.run_diff(asset_id=a, key="scan-3", db=db, user=None)
    assert [x["plugin_id"] for x in d3["newly_failing"]] == [ids["r3"]]
    c = asset_api.compare(asset_id=a, a=runs[0]["session_key"], b=runs[-1]["session_key"], skip=0, limit=100, db=db, user=None)
    assert c["differ_total"] == 5      # after run 1 vs after run 4: r1 p/f, r2 f/p, r3 p/f, r4 e/f, manual -/p
    assert {x["plugin_id"] for x in c["differ"]} >= {ids["r1"], ids["r2"], ids["r3"], ids["r4"]}
    assert next(s for s in c["sections"] if s["section"] == "5")["a_failed"] == 2


def test_asset_404_other_tenant(env):
    db, ids = env
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        asset_api.posture(asset_id=999999, db=db, user=None)
