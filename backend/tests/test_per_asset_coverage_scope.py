"""Per-asset CIS coverage: an asset whose software has no CIS benchmark (MariaDB, Redis...) shows no rules,
not the whole multi-OS library as "never run". Only an unclassified asset falls back to the library."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.compliance_plugins.router as cr
import grc.modules.compliance_plugins.services.strict_matcher as sm
from grc.models import CompliancePlugin, CompliancePluginRun, ITAsset, IntegrationConnection


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    tables = [t.__table__ for t in (ITAsset, CompliancePlugin, CompliancePluginRun, IntegrationConnection)]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add(CompliancePlugin(tenant_id=None, plugin_key="CIS_Ubuntu__5.2.12", benchmark="CIS_Ubuntu", rule_id="5.2.12",
                           title="sshd LoginGraceTime", severity="medium", runner_type="linux_ssh",
                           check_definition={}, enabled=True, review_status="approved"))
    s.commit()
    monkeypatch.setattr(cr, "get_user_primary_tenant", lambda user, db: 1)
    monkeypatch.setattr(sm, "applicable_plugins_for_asset", lambda db, tenant_id, os_key: ([], None))
    monkeypatch.setattr(cr, "_classify_asset_os", lambda asset, extra, idx: "windows")
    yield s
    s.close()


def _coverage(db, **asset_kw):
    a = ITAsset(tenant_id=1, name="sw @ host", asset_type="application", **asset_kw)
    db.add(a)
    db.commit()
    return cr.per_asset_coverage(asset_id=a.id, db=db, current_user=SimpleNamespace(id=1))


def test_software_without_a_benchmark_lists_no_rules(db):
    out = _coverage(db, os_normalized="mariadb-12.3")
    assert out["totals"]["total_rules"] == 0 and out["rules"] == []
    assert out["totals"]["matched_benchmark"] is None


def test_unclassified_asset_still_falls_back_to_the_library(db):
    out = _coverage(db, os_normalized=None)
    assert out["totals"]["total_rules"] == 1 and out["totals"]["never_run"] == 1
