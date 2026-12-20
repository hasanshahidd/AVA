"""The Risk Posture dashboard reads each per-asset input once per tenant (2,000 assets: 22,000 queries -> a handful).
The scores must be exactly what the per-asset queries give on the same data."""
import importlib
from datetime import datetime, timedelta

from sqlalchemy import event

from tests.pg_scratch import scratch_session

svc = importlib.import_module("grc.modules.risk_posture.service")


def _seed(db):
    from grc.models import (CompliancePlugin, CompliancePluginRun, ITAsset, Risk, RiskAssetLink, Tenant, Vulnerability,
                            VulnerabilityAssetLink)
    from sqlalchemy import text
    db.execute(text("CREATE TABLE IF NOT EXISTS grc_license_assignments (asset_id integer)"))
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.flush()
    host = ITAsset(tenant_id=1, name="host", asset_type="infrastructure", status="active", ip_address="10.0.0.5",
                   criticality="high", os_normalized="ubuntu-22.04")
    app = ITAsset(tenant_id=1, name="db on host", asset_type="infrastructure", status="active", ip_address="10.0.0.5",
                  criticality="critical")
    lone = ITAsset(tenant_id=1, name="lone", asset_type="infrastructure", status="active", ip_address="10.0.0.9",
                   confidentiality_rating=4)
    empty = ITAsset(tenant_id=1, name="empty", asset_type="infrastructure", status="active", ip_address="10.0.0.10")
    db.add_all([host, app, lone, empty])
    db.flush()
    plugins = [CompliancePlugin(tenant_id=1, plugin_key=f"k{i}", benchmark="CIS Ubuntu", rule_id=str(i), title=f"r{i}",
                                runner_type="shell", check_definition={"cmd": "x"}, review_status="approved",
                                enabled=True) for i in range(4)]
    db.add_all(plugins)
    db.flush()
    t0 = datetime(2026, 12, 1)
    runs = [  # (asset, plugin, status, minutes) — older then newer for the same rule; a leaked run never counts
        (host, 0, "failed", 0), (host, 0, "passed", 5), (host, 1, "failed", 1), (host, 2, "error", 2),
        (app, 0, "failed", 3), (app, 3, "passed", 4), (lone, 1, "passed", 0), (lone, 1, "failed", 9),
    ]
    for a, i, st, m in runs:
        db.add(CompliancePluginRun(tenant_id=1, plugin_id=plugins[i].id, status=st, asset_id=a.id,
                                   started_at=t0 + timedelta(minutes=m)))
    db.add(CompliancePluginRun(tenant_id=1, plugin_id=plugins[2].id, status="passed", asset_id=lone.id,
                               started_at=t0 + timedelta(minutes=20), is_leaked=True))
    for a, sev, st in ((host, "critical", "open"), (host, "low", "resolved"), (lone, "high", "open")):
        v = Vulnerability(tenant_id=1, vuln_id=f"V-{a.name}-{sev}", title=f"{sev} on {a.name}", severity=sev, status=st)
        db.add(v)
        db.flush()
        db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=a.id))
    r = Risk(tenant_id=1, title="risk", category="operational", status="open", inherent_score=12, residual_score=8)
    db.add(r)
    db.flush()
    db.add(RiskAssetLink(risk_id=r.id, asset_id=lone.id))
    db.commit()


def _count_sql(db):
    n = [0]
    event.listen(db.get_bind(), "before_cursor_execute", lambda *a: n.__setitem__(0, n[0] + 1))
    return n


import pytest


@pytest.mark.parametrize("chunk", [100, 2])   # 2: chunks split the room peers and the assets
def test_prefetched_scores_equal_per_asset_scores(monkeypatch, chunk):
    from grc.models import ITAsset
    monkeypatch.setattr(svc, "_PREFETCH_CHUNK", chunk)
    with scratch_session(full_schema=True) as db:
        _seed(db)
        db.expire_all()
        fast = svc.compute_tenant_posture(db, 1)
        db.expire_all()
        svc._session_cache(db).clear()
        with monkeypatch.context() as m:
            m.setattr(svc, "_prefetched", lambda *a, **k: None)   # every helper takes its per-asset query
            slow = svc.compute_tenant_posture(db, 1)

        def key(res):
            return sorted((r for r in res["assets"]), key=lambda r: r["id"])
        assert key(fast) == key(slow)                   # every field of every row
        assert fast["summary"] == slow["summary"]
        by = {r["name"]: r for r in fast["assets"]}
        assert by["host"]["cis_pass_rate"] is not None and by["lone"]["active_vulns"] == 1 and by["lone"]["active_risks"] == 1
        db.expire_all()
        one = svc.compute_asset_risk(db, 1, db.get(ITAsset, by["host"]["id"]), persist=False)
        assert one["components"]["cis"].get("ip_group_augmented")   # the room blend still sees its peer
        assert one["score"] == by["host"]["score"]
        assert svc._PREFETCH not in svc._session_cache(db)                  # nothing left after the sweep


def test_prefetch_cuts_queries_per_asset(monkeypatch):
    from grc.models import ITAsset
    with scratch_session(full_schema=True) as db:
        _seed(db)
        db.add_all([ITAsset(tenant_id=1, name=f"x{i}", asset_type="infrastructure", status="active",
                            ip_address=f"10.1.0.{i}") for i in range(40)])
        db.commit()
        db.expire_all()
        n = _count_sql(db)
        svc.compute_tenant_posture(db, 1)
        assert n[0] < 60, n[0]   # was ~11 per asset (≈480 here)
