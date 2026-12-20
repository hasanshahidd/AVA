"""CIS assets overview: the benchmark match is resolved once per OS (not once per asset), and the runs are read as
columns. Counts per asset are unchanged; the query count does not grow with the number of assets."""
import importlib
from datetime import datetime, timedelta

from sqlalchemy import event

from tests.pg_scratch import scratch_session

cp = importlib.import_module("grc.modules.compliance_plugins.router")


class _User:
    id = None


def _seed(db, n_extra):
    from grc.models import BenchmarkOsMapping, CompliancePlugin, CompliancePluginRun, ITAsset, Tenant
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.flush()
    db.add(BenchmarkOsMapping(tenant_id=None, os_pattern="ubuntu-22.04", benchmark_name="CIS Ubuntu 22.04"))
    plugins = [CompliancePlugin(tenant_id=None, plugin_key=f"k{i}", benchmark="CIS Ubuntu 22.04", rule_id=str(i),
                                title=f"r{i}", runner_type="shell", check_definition={"cmd": "x"},
                                review_status="approved", enabled=True) for i in range(3)]
    old = CompliancePlugin(tenant_id=None, plugin_key="old", benchmark="RETIRED", rule_id="9", title="old",
                           runner_type="shell", check_definition={"cmd": "x"}, review_status="approved", enabled=True)
    db.add_all(plugins + [old])
    a1 = ITAsset(tenant_id=1, name="u1", asset_type="infrastructure", status="active", os_normalized="ubuntu-22.04")
    a2 = ITAsset(tenant_id=1, name="u2", asset_type="infrastructure", status="active", os_normalized="ubuntu-22.04")
    a3 = ITAsset(tenant_id=1, name="none", asset_type="infrastructure", status="active")
    db.add_all([a1, a2, a3] + [ITAsset(tenant_id=1, name=f"x{i}", asset_type="infrastructure", status="active",
                                       os_normalized="ubuntu-22.04") for i in range(n_extra)])
    db.flush()
    t0 = datetime(2026, 12, 1)
    for a, p, st, m in ((a1, plugins[0], "failed", 0), (a1, plugins[0], "passed", 5), (a1, plugins[1], "failed", 1),
                        (a1, old, "failed", 2), (a2, plugins[2], "passed", 0)):
        db.add(CompliancePluginRun(tenant_id=1, plugin_id=p.id, status=st, asset_id=a.id,
                                   started_at=t0 + timedelta(minutes=m)))
    db.commit()


def _rows(res):
    out = {}
    for g in res.get("groups", []) if isinstance(res, dict) else []:
        for a in g.get("assets", []):
            out[a["name"]] = a
    return out


def _run(n_extra, monkeypatch):
    with scratch_session(full_schema=True) as db:
        _seed(db, n_extra)
        monkeypatch.setattr(cp, "get_user_primary_tenant", lambda u, d: 1)
        db.expire_all()
        n = [0]
        event.listen(db.get_bind(), "before_cursor_execute", lambda *a: n.__setitem__(0, n[0] + 1))
        return cp.assets_overview(db=db, current_user=_User()), n[0]


def test_overview_counts_and_query_count(monkeypatch):
    res, q_small = _run(0, monkeypatch)
    rows = _rows(res)
    assert rows, res
    u1, u2 = rows["u1"], rows["u2"]
    # newest result per rule, only rules of the current benchmark (the RETIRED rule is not counted)
    assert (u1["passed"], u1["failed"]) == (1, 1)
    assert (u2["passed"], u2["failed"]) == (1, 0)
    assert u1["matched_benchmark"] == "CIS Ubuntu 22.04"
    _, q_big = _run(40, monkeypatch)
    assert q_big - q_small < 10, (q_small, q_big)   # was a rule-library query per asset
