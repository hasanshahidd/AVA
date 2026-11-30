"""CIS per-user panel and its drawer read ONE fold: each user's latest run of each rule (newest first wins)."""
from datetime import datetime
from types import SimpleNamespace as NS

from grc.modules.compliance_plugins.router import _latest_runs_by_user


class _Q:
    def __init__(self, rows): self.rows = rows
    def filter(self, *a, **k): return self
    def order_by(self, *a, **k): return self
    def all(self): return self.rows


class _DB:
    def __init__(self, rows): self.rows = rows
    def query(self, *a, **k): return _Q(self.rows)


def _run(i, uid, pid, status, day):
    return NS(id=i, triggered_by_user_id=uid, plugin_id=pid, status=status, asset_id=10 + pid, started_at=datetime(2026, 11, day))


def test_latest_run_per_user_and_rule_is_the_first_of_the_newest_first_list():
    rows = [_run(5, 1, 100, "failed", 30), _run(4, 1, 100, "passed", 20), _run(3, 1, 101, "passed", 25),
            _run(2, 2, 100, "passed", 29), _run(1, 2, 102, "error", 1)]   # already newest first, as the SQL orders them
    out = _latest_runs_by_user(_DB(rows), tenant_id=1)
    assert {pid: r.status for pid, r in out[1].items()} == {100: "failed", 101: "passed"}   # rule 100: the newer run wins
    assert {pid: r.status for pid, r in out[2].items()} == {100: "passed", 102: "error"}
    # the panel's pass rate and the drawer's rows come from the same runs
    passed = [r for r in out[1].values() if r.status == "passed"]
    assert len(passed) == 1 and passed[0].id == 3
