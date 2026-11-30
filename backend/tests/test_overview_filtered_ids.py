"""The Inventory overview's page search and Filters: POST /estate-overview, POST /estate-overview/tags and
POST /assets/inventory-overview count only the posted asset ids, still inside the caller's tenants.

DB-free: a fake session records the WHERE conditions each query is built with.
"""
import pytest
from pydantic import ValidationError

from grc.modules.estate_overview import router as estate
from grc.routers.assets_router import _AssetIdsBody
from grc.routers.assets_router import router as assets_router


class _Q:
    def __init__(self, log):
        self.log = log

    def filter(self, *conds):
        self.log.extend(conds)
        return self

    def order_by(self, *_a):
        return self

    def distinct(self):
        return self

    def all(self):
        return []

    def __iter__(self):
        return iter([])


class _DB:
    def __init__(self):
        self.log = []

    def query(self, *_a):
        return _Q(self.log)

    def rollback(self):
        pass


def _sql(conds):
    return [str(c.compile(compile_kwargs={"literal_binds": True})) for c in conds]


def test_overview_counts_only_the_posted_assets_inside_the_tenant(monkeypatch):
    monkeypatch.setattr(estate, "get_user_tenants", lambda _u, _db: [7])
    db = _DB()
    estate._overview(db, current_user=None, only={3, 5})
    sql = " ".join(_sql(db.log))
    assert "grc_it_assets.tenant_id IN (7)" in sql
    assert "grc_it_assets.id IN (3, 5)" in sql


def test_overview_without_ids_is_unchanged(monkeypatch):
    monkeypatch.setattr(estate, "get_user_tenants", lambda _u, _db: [7])
    db = _DB()
    estate._overview(db, current_user=None)
    assert not any("grc_it_assets.id IN" in s for s in _sql(db.log))


@pytest.mark.parametrize("bad", [["1; drop table x"], ["abc"], list(range(50001))])
def test_ids_body_is_whitelisted(bad):
    with pytest.raises(ValidationError):
        estate.AssetIds(ids=bad)
    with pytest.raises(ValidationError):
        _AssetIdsBody(ids=bad)


def test_post_routes_are_registered():
    assert {("POST", "/estate-overview"), ("POST", "/estate-overview/tags")} <= {
        (m, r.path) for r in estate.router.routes for m in r.methods}
    paths = [(m, r.path) for r in assets_router.routes for m in r.methods]
    assert ("POST", "/assets/inventory-overview") in paths or ("POST", "/inventory-overview") in paths
    # the literal route must win over any POST /{asset_id}/... catch-all registered later
    i = next(i for i, p in enumerate(paths) if p[0] == "POST" and p[1].endswith("/inventory-overview"))
    assert all(not (m == "POST" and "{asset_id}" in p) for m, p in paths[:i])


def test_inventory_scorecard_counts_only_the_posted_assets():
    from grc.modules.it_assets.scoring import score_inventory
    db = _DB()
    try:
        score_inventory(db, [7], only_ids={3, 5})
    except Exception:  # noqa: BLE001 - the fake session returns no rows; only the first (asset) query matters here
        pass
    sql = " ".join(_sql(db.log[:6]))
    assert "grc_it_assets.tenant_id IN (7)" in sql and "grc_it_assets.id IN (3, 5)" in sql


def test_cis_library_search_is_bound_and_escaped(monkeypatch):
    """GET /compliance-plugins?search=: every word must match the rule ID or title; % and _ are literal."""
    from grc.modules.compliance_plugins import router as cp
    monkeypatch.setattr(cp, "get_user_primary_tenant", lambda _u, _db: 7)

    class Stop(Exception):
        pass

    class Q(_Q):
        def count(self):
            raise Stop()   # the filters are built by now

    class DB(_DB):
        def query(self, *_a):
            return Q(self.log)

    db = DB()
    with pytest.raises(Stop):
        cp.list_plugins(benchmark=None, runner_type=None, severity=None, search="100%_ ssh", include_pending=False, limit=10, db=db, current_user=None)
    sql = " ".join(_sql(db.log))
    assert "lower(grc_compliance_plugins.rule_id) LIKE lower('%100\%\_%')" in sql.replace('"', "") or "100\%\_" in sql
    assert sql.count("LIKE") == 4   # two words x (rule_id, title)
