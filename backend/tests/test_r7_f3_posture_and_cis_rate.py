"""r7 guards (hermetic), ported from 019d4021 to main.

#19 Risk Posture: an asset with NO scan evidence (no CIS result, no vulnerability
    data) must not be renormalised up and outrank scanned hosts; a sweep host that is
    not connected but carries a proven-exploited open finding must still be ranked.
#26 CIS: a user's pass % is passed / (passed + failed) — never passed / whole library.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, PentestExploitResult, Vulnerability, VulnerabilityAssetLink
from grc.modules.risk_posture import service as rp

TENANT = 1
W = dict(rp.DEFAULT_WEIGHTS)


def _asset(**kw):
    base = dict(id=1, name="a", host_name=None, ip_address=None, asset_type="infrastructure",
                criticality="critical", owner_name=None, platform_properties=None,
                last_seen_source=None, confidentiality_rating=None, integrity_rating=None,
                availability_rating=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _patch_dims(monkeypatch, *, cis, vuln):
    unknown = {"score": 0.0, "known": False}
    monkeypatch.setattr(rp, "_cis_gap", lambda *a, **k: cis or dict(unknown))
    monkeypatch.setattr(rp, "_vuln_score", lambda *a, **k: vuln or dict(unknown))
    monkeypatch.setattr(rp, "_control_coverage", lambda *a, **k: {"score": 1.0, "known": True})
    monkeypatch.setattr(rp, "_risk_score", lambda *a, **k: {"score": 0.0, "known": True})
    monkeypatch.setattr(rp, "resolve_weights_for_tenant", lambda *a, **k: dict(W))


def test_unscanned_asset_is_not_renormalised_up(monkeypatch):
    # Excel-imported, criticality=critical, never scanned: CIA 1.0 + no controls 1.0.
    _patch_dims(monkeypatch, cis=None, vuln=None)
    r = rp._compute_asset_risk_base(None, TENANT, _asset(), persist=False)
    assert r["score"] == 30.0                      # was 66.7 (0.30 / 0.45)
    assert r["band"]["label"] == "watch"
    assert round(sum(r["contributions"].values()), 1) == r["score"]
    assert r["data_quality"] == 45.0               # still reports what is actually known


def test_scanned_asset_scores_exactly_as_before(monkeypatch):
    # Vulnerability data only (no CIS): still renormalised over the known 75%.
    _patch_dims(monkeypatch, cis=None, vuln={"score": 0.744, "known": True})
    r = rp._compute_asset_risk_base(None, TENANT, _asset(criticality=None), persist=False)
    assert r["score"] == round((0.30 * 0.744 + 0.15 * 0.5 + 0.15 * 1.0) / 0.75 * 100, 1)  # 59.8
    assert r["score"] > 30.0                       # outranks the never-scanned critical asset


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, PentestExploitResult):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _seed_sweep_hosts(s):
    s.add_all([
        ITAsset(id=1, tenant_id=TENANT, name="MSF2", asset_type="infrastructure",
                origin_source="network_sweep", discovery_state="unmanaged", status="active"),
        ITAsset(id=2, tenant_id=TENANT, name="quiet-sweep-host", asset_type="infrastructure",
                origin_source="network_sweep", discovery_state="unmanaged", status="active"),
        ITAsset(id=3, tenant_id=TENANT, name="managed", asset_type="infrastructure",
                origin_source="network_sweep", discovery_state="managed", status="active"),
        Vulnerability(id=10, tenant_id=TENANT, vuln_id="V-10", title="vsftpd backdoor",
                      severity="critical", status="open"),
        Vulnerability(id=11, tenant_id=TENANT, vuln_id="V-11", title="fixed one",
                      severity="critical", status="auto_closed_fixed"),
        VulnerabilityAssetLink(vulnerability_id=10, asset_id=1),
        VulnerabilityAssetLink(vulnerability_id=11, asset_id=2),
    ])
    s.commit()


def _prove(s, *finding_ids):
    s.add_all([PentestExploitResult(tenant_id=TENANT, asset_id=1, finding_id=str(f), confirmed=True,
                                    status="executed") for f in finding_ids])
    s.commit()


def test_proven_exploited_sweep_host_is_ranked(db, monkeypatch):
    _seed_sweep_hosts(db)
    _prove(db, 10, 11)
    # open proven finding -> asset 1; the proven finding on asset 2 is already closed.
    assert rp._proven_exploited_asset_ids(db, TENANT) == {1}

    monkeypatch.setattr(rp, "resolve_weights_for_tenant", lambda *a, **k: dict(W))
    monkeypatch.setattr(rp, "_persist_risk_snapshots", lambda *a, **k: None)
    monkeypatch.setattr(rp, "compute_asset_risk", lambda _db, _t, a, **k: {
        "score": 50.0, "band": {"label": "elevated"}, "data_quality": 75.0,
        "known_dimensions": ["vuln"], "contributions": {}, "components": {}})
    out = rp.compute_tenant_posture(db, TENANT)
    assert {r["name"] for r in out["assets"]} == {"MSF2", "managed"}   # quiet uncredentialed host stays out
    assert {r["name"] for r in out["sweep_hosts"]} == {"quiet-sweep-host"}  # main: kept apart, still scored


def test_no_proof_keeps_the_inventory_basis(db):
    _seed_sweep_hosts(db)
    assert rp._proven_exploited_asset_ids(db, TENANT) == set()


def test_cis_pass_pct_is_over_evaluated_rules(monkeypatch):
    """129 passed / 5 failed / 264 skipped against a 20,801-rule library = 96.3 %, not 0.6 %."""
    from grc.modules.compliance_plugins import router as cr

    statuses = ["passed"] * 129 + ["failed"] * 5 + ["skipped"] * 264
    runs = [SimpleNamespace(triggered_by_user_id=7, plugin_id=i, status=s) for i, s in enumerate(statuses)]
    user = SimpleNamespace(id=7, username="hassan", email="h@x.test", display_name="Hassan")

    class _Q:
        def __init__(self, model):
            self.model = model

        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def count(self):
            return 20801

        def all(self):
            return runs if self.model is cr.CompliancePluginRun else [user]

    monkeypatch.setattr(cr, "get_user_primary_tenant", lambda u, d: TENANT)
    # main folds latest-run-per-(user, plugin) in one helper; feed it the same runs
    monkeypatch.setattr(cr, "_latest_runs_by_user", lambda _db, _t: {7: {r.plugin_id: r for r in runs}})
    out = cr.per_user_summary(db=SimpleNamespace(query=lambda m: _Q(m)), current_user=user)
    row = out["users"][0]
    assert (row["passed"], row["failed"], row["scanned"]) == (129, 5, 398)
    assert row["pass_pct"] == 96.3
    assert out["total_rules"] == 20801
