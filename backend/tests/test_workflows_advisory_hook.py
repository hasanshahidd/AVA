"""advisory.assets_affected event names the CVE and the endpoints (hermetic, SQLite): a register
finding on an asset + recheck_advisory -> one event whose payload says "CVE-x on host"."""
import os

os.environ.setdefault("SESSION_SECRET", "test-wf-adv-hook")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import grc.modules.workflows  # noqa: F401  (installs hooks)
from grc.models import Base, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.advisories.applicability import recheck_advisory
from grc.modules.advisories.models import Advisory, AdvisoryAssetApplicability, AdvisoryCve
from grc.modules.workflows.models import WfEvent


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[t.__table__ for t in (
        ITAsset, Vulnerability, VulnerabilityAssetLink, Advisory, AdvisoryCve, AdvisoryAssetApplicability, WfEvent)])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _asset(db, name, host=None):
    a = ITAsset(tenant_id=1, name=name, host_name=host, asset_type="infrastructure")
    db.add(a)
    db.flush()
    return a


def _finding(db, asset, cve, source="manual", status=None):
    v = Vulnerability(tenant_id=1, vuln_id=f"V-{asset.id}-{cve}", title="t", severity="critical", cve_id=cve, status=status)
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=asset.id, link_source=source))


def _advisory(db, *cves):
    a = Advisory(tenant_id=1, title="Citrix NetScaler OOB read", severity="critical", external_id=cves[0], status="open")
    db.add(a)
    db.flush()
    for c in cves:
        db.add(AdvisoryCve(tenant_id=1, advisory_id=a.id, cve_id=c))
    db.commit()
    return a


def _events(db):
    return db.query(WfEvent).filter(WfEvent.name == "advisory.assets_affected").all()


def test_event_names_cve_and_endpoints(db):
    web, lap = _asset(db, "DEMO Web", "web-01"), _asset(db, "DEMO Laptop")   # laptop has no host name -> asset name
    _finding(db, web, "CVE-2026-3055")
    _finding(db, lap, "cve-2026-3055")                                          # case-insensitive match
    _finding(db, web, "CVE-2025-1111")                                          # other CVE, not in advisory
    adv = _advisory(db, "CVE-2026-3055", "CVE-2026-9999")
    recheck_advisory(adv, db)
    db.commit()
    [ev] = _events(db)
    p = ev.payload
    assert p["asset_affected_count"] == 2
    assert p["cve_ids"] == "CVE-2026-3055, CVE-2026-9999"
    assert p["affected_assets"] == "DEMO Laptop, web-01"
    assert p["matches"] == "CVE-2026-3055 on DEMO Laptop, web-01"


def test_advisory_backlinks_do_not_count_and_no_event_without_match(db):
    web = _asset(db, "DEMO Web", "web-01")
    _finding(db, web, "CVE-2026-3055", source="advisory")   # CAIVA's own bridge, not a real detection
    adv = _advisory(db, "CVE-2026-3055")
    recheck_advisory(adv, db)
    db.commit()
    assert adv.asset_affected_count == 0 and _events(db) == []


def test_event_fires_once_not_on_every_recheck(db):
    web = _asset(db, "DEMO Web", "web-01")
    _finding(db, web, "CVE-2026-3055")
    adv = _advisory(db, "CVE-2026-3055")
    for _ in range(3):
        recheck_advisory(adv, db)
        db.commit()
    assert len(_events(db)) == 1


def test_resolved_findings_are_not_named_in_the_alert(db):
    """The alert lists only endpoints the matcher counts: open findings."""
    web, db2 = _asset(db, "DEMO Web", "web-01"), _asset(db, "DEMO DB", "db-02")
    _finding(db, web, "CVE-2026-3055")
    _finding(db, db2, "CVE-2026-3055", status="closed")
    adv = _advisory(db, "CVE-2026-3055")
    recheck_advisory(adv, db)
    db.commit()
    [ev] = _events(db)
    assert ev.payload["asset_affected_count"] == 1 and ev.payload["affected_assets"] == "web-01"


# Known limitations (documented behaviour, asserted so a change is deliberate):

def test_limitation_no_recorded_finding_no_match(db):
    """An asset that runs the vulnerable product but has no recorded finding is not matched:
    matching reads the vulnerability register, not the software inventory."""
    _asset(db, "Unscanned server", "srv-09")
    adv = _advisory(db, "CVE-2026-3055")
    recheck_advisory(adv, db)
    db.commit()
    assert adv.asset_affected_count == 0 and _events(db) == []


def test_limitation_new_endpoint_later_does_not_fire_again(db):
    """Fires when the count goes from 0 to >0 only; a third endpoint found later adds no event."""
    a, b = _asset(db, "A", "a-01"), _asset(db, "B", "b-01")
    _finding(db, a, "CVE-2026-3055")
    _finding(db, b, "CVE-2026-3055")
    adv = _advisory(db, "CVE-2026-3055")
    recheck_advisory(adv, db)
    db.commit()
    _finding(db, _asset(db, "C", "c-01"), "CVE-2026-3055")
    recheck_advisory(adv, db)
    db.commit()
    assert adv.asset_affected_count == 3 and len(_events(db)) == 1
