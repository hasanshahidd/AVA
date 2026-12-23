"""One finding per asset + CVE, whichever source reports it (owner rule 2026-12-22): a scanner's CVE already on
the asset joins that finding as a source, a held finding linked later folds into it, and a finding another
source still sees is never closed as fixed."""
import os

os.environ.setdefault("SESSION_SECRET", "test-same-finding")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc.models import Base, ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.pentest import service as pt
from grc.services import same_finding as sf

CVE = "CVE-2024-38428"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="T", slug="t"))
    s.add(ITAsset(id=7, tenant_id=1, name="lab", asset_type="server", host_name="lab"))
    s.add(ITAsset(id=8, tenant_id=1, name="web", asset_type="server", host_name="web"))
    s.commit()
    yield s
    s.close()


def _nessus(db, vid="NS-1", cve=CVE, asset=7, seen=None, **kw):
    v = Vulnerability(tenant_id=1, vuln_id=vid, title=f"{cve} (Nessus)", severity="high",
                      status=kw.pop("status", "open"),
                      cve_id=cve, source="nessus", connection_id=kw.pop("connection_id", 3), affected_host="h-1",
                      last_seen=seen or datetime.utcnow() - timedelta(days=3), **kw)
    db.add(v)
    db.flush()
    if asset:
        db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=asset, link_source="scanner"))
    db.commit()
    return v


def _agent_sees(db, *cves):
    rows = [{"vid": f"AIPT-PKG-7-{c}", "fields": {"title": f"{c} in wget", "severity": "medium", "cve_id": c,
                                                  "source": "agent:recon", "status": "open"}} for c in cves]
    pt._write_rows(db, 1, 7, rows)
    db.commit()


def _open_on(db, asset):
    return [v for v in db.query(Vulnerability).join(VulnerabilityAssetLink)
            .filter(VulnerabilityAssetLink.asset_id == asset).all() if v.status == "open"]


def test_agent_finding_joins_the_scanners_finding(db):
    ns = _nessus(db)
    _agent_sees(db, CVE)
    open_ = _open_on(db, 7)
    assert [v.id for v in open_] == [ns.id]
    assert set(ns.seen_by) == {"nessus#3", "agent:recon"}
    agent_row = db.query(Vulnerability).filter_by(vuln_id=f"AIPT-PKG-7-{CVE}").one()
    assert agent_row.closed_by == sf.MERGED_BY and agent_row.closure_evidence["merged_into"] == ns.id

    first = ns.seen_by["agent:recon"]["last_seen"]
    _agent_sees(db, CVE)  # the next scan lands on the kept finding, the folded row stays folded
    db.refresh(ns)
    assert [v.id for v in _open_on(db, 7)] == [ns.id]
    assert ns.seen_by["agent:recon"]["last_seen"] >= first


def test_scanner_close_waits_while_another_source_sees_it(db):
    ns = _nessus(db)
    _agent_sees(db, CVE)
    since = datetime.utcnow() - timedelta(hours=1)
    assert sf.others_present(ns, "nessus#3", since)
    assert not sf.others_present(ns, "agent:recon", since)  # nobody but the agent saw it in the last hour


def test_agent_rescan_that_no_longer_sees_a_joined_finding_closes_it(db):
    ns = _nessus(db)
    _agent_sees(db, CVE)
    later = datetime.utcnow() + timedelta(seconds=1)
    _agent_sees(db, "CVE-2023-0001")  # the new scan: the shared CVE is gone, another one is there
    n = pt._close_fixed_agent_findings(db, 1, 7, later, _src_filter=None, _ran=("agent:recon",))
    db.refresh(ns)
    assert n == 1 and ns.status == "auto_closed_fixed"
    assert ns.seen_by["agent:recon"]["present"] is False


def test_agent_finding_stays_open_while_the_scanner_still_sees_it(db):
    _agent_sees(db, CVE)
    agent_row = db.query(Vulnerability).filter_by(vuln_id=f"AIPT-PKG-7-{CVE}").one()
    _nessus(db, seen=datetime.utcnow())  # newer row: folded into the agent's older finding
    sf.settle(db, db.query(Vulnerability).filter_by(vuln_id="NS-1").one(), 7)
    db.commit()
    start = datetime.utcnow() - timedelta(minutes=5)
    db.query(Vulnerability).filter_by(id=agent_row.id).update({Vulnerability.last_seen: start - timedelta(hours=1)})
    db.commit()
    pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None, _ran=("agent:recon",))
    db.refresh(agent_row)
    assert agent_row.status == "open"  # Nessus saw it after this scan started


def test_held_scanner_finding_folds_in_when_its_asset_appears(db):
    _agent_sees(db, CVE)
    orphan = _nessus(db, asset=None, host_identity={"host_name": "lab"})
    from grc.modules.asset_discovery.services.deep_collect import link_orphan_vulns_to_asset
    assert link_orphan_vulns_to_asset(db, db.get(ITAsset, 7)) == 1
    db.commit()
    open_ = _open_on(db, 7)
    assert len(open_) == 1 and set(open_[0].seen_by) == {"agent:recon", "nessus#3"}
    db.refresh(orphan)
    assert orphan.closed_by == sf.MERGED_BY


def test_a_row_shared_by_two_assets_is_never_folded(db):
    shared = _nessus(db, vid="CPE-1")
    db.add(VulnerabilityAssetLink(vulnerability_id=shared.id, asset_id=8, link_source="cpe_match"))
    db.commit()
    _agent_sees(db, CVE)
    assert len(_open_on(db, 7)) == 2 and shared.status == "open"


def test_connector_joins_instead_of_writing_a_second_row(db):
    from grc.services.connector_asset import write_connector_vulns
    ns = _nessus(db)
    write_connector_vulns(db, tenant_id=1, provider="defender", label="Defender", complete=True,
                          batches=[(db.get(ITAsset, 7), "lab", [{"cve": CVE.lower(), "software": "wget",
                                                                 "version": "1.21", "cvss": 7.5}])])
    assert [v.id for v in _open_on(db, 7)] == [ns.id]
    assert "connector:defender" in ns.seen_by


def test_a_newer_sighting_reopens_a_fixed_finding_but_never_a_decision(db):
    fixed = _nessus(db, status="auto_closed_fixed", closed_at=datetime.utcnow() - timedelta(days=1))
    assert sf.attach(fixed, "agent:recon") and fixed.status == "open"
    accepted = _nessus(db, vid="NS-2", status="accepted")
    assert not sf.attach(accepted, "agent:recon") and accepted.status == "accepted"


def test_one_source_naming_a_cve_on_two_packages_keeps_both(db):
    rows = [{"vid": f"AIPT-PKG-7-{CVE}-{p}", "fields": {"title": f"{CVE} in {p}", "severity": "medium",
                                                       "cve_id": CVE, "source": "agent:recon", "status": "open"}}
            for p in ("openssl", "libssl")]
    pt._write_rows(db, 1, 7, rows)
    db.commit()
    assert len(_open_on(db, 7)) == 2 and sf.merge_tenant(db, 1)["rows_folded"] == 0


def test_cve_ids_are_normalised():
    assert sf.norm_cve(" cve-2024-38428 ") == CVE
    assert sf.norm_cves(["CVE-2024-1,cve-2024-0002", "x"]) == ["CVE-2024-0002"]


def test_tenant_clean_up_counts_first_and_folds_only_when_asked(db):
    _nessus(db)
    _nessus(db, vid="NX-1", cve=CVE.lower(), connection_id=4)  # another scanner, lower-case CVE: a duplicate
    assert sf.merge_tenant(db, 1) == {"assets": 1, "assets_with_duplicates": 1, "rows_folded": 1}
    assert len(_open_on(db, 7)) == 2  # the count changed nothing
    assert sf.merge_tenant(db, 1, apply=True)["rows_folded"] == 1
    db.commit()
    assert len(_open_on(db, 7)) == 1
