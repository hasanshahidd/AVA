"""A discovery campaign that logs in to a host with a saved login starts that host's first CIS + vulnerability scan,
as every other agentless connect path does (gap 7)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-discovery-first-scans")

from types import SimpleNamespace as NS

from grc.modules.asset_discovery.services import deep_collect as dc
from grc.services import agentless_first_scans as afs


def _fake_db(obs):
    class Q:
        def filter(self, *a): return self
        def first(self): return 1
        def all(self): return obs

    class DB:
        def get(self, model, rid): return NS(tenant_id=1)
        def query(self, *a): return Q()
        def get_bind(self): return None

    return DB()


def test_campaign_fires_first_scans_once_per_collected_host(monkeypatch):
    obs = [NS(id=i, resolved_asset_id=a) for i, a in enumerate([10, 11, 12, 10])]   # host 10 seen twice
    outcome = {10: "collected", 11: "failed", 12: "skipped"}
    monkeypatch.setattr(dc, "_collect_run_host", lambda bind, t, r, a, o: outcome[a])
    fired = []
    monkeypatch.setattr(afs, "fire_first_scans_for", lambda db, aid, reason: fired.append((aid, reason)) or True)

    assert dc.deep_collect_run(_fake_db(obs), 5) == {"collected": 1, "failed": 1, "skipped": 1}
    assert fired == [(10, "discovery_campaign")]


def test_campaign_fires_nothing_when_no_host_collected(monkeypatch):
    obs = [NS(id=1, resolved_asset_id=20)]
    monkeypatch.setattr(dc, "_collect_run_host", lambda *a: "skipped")
    fired = []
    monkeypatch.setattr(afs, "fire_first_scans_for", lambda db, aid, reason: fired.append(aid) or True)

    dc.deep_collect_run(_fake_db(obs), 5)
    assert fired == []
