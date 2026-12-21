"""A finding with a severity but no CVSS is scored from its severity band (After = Before), old scores are
re-scored once, and the fix text tells a third-party program from a Windows update."""
import os

os.environ.setdefault("SESSION_SECRET", "test-priority-no-cvss")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.vuln_management.enrichment import enrichment_service as es
from grc.modules.vuln_management.enrichment.priority import (
    SEVERITY_CVSS_FLOOR, composite_breakdown, compute_composite_priority)
from grc.modules.vuln_management.remediation.plan_generator import affected_software, heuristic_plan


def test_severity_band_stands_in_for_a_missing_cvss():
    for sev, floor in SEVERITY_CVSS_FLOOR.items():
        assert compute_composite_priority(severity=sev) == compute_composite_priority(cvss_score=floor)
    assert compute_composite_priority(cvss_score=4.0, severity="critical") == compute_composite_priority(cvss_score=4.0)
    assert compute_composite_priority(severity="info") is None          # info: no estimate, stays unscored
    assert compute_composite_priority(severity=None) is None
    assert compute_composite_priority(severity="CRITICAL ") == compute_composite_priority(severity="critical")


def test_after_breakdown_equals_the_stored_score_and_says_it_is_estimated():
    b = composite_breakdown(severity="critical")
    assert b["components"][0] == {"key": "cvss", "pts": 19.0, "max": 20}
    assert b["inputs"]["cvss_estimated"] is True and b["inputs"]["cvss_used"] == 9.5
    assert b["total"] == round(compute_composite_priority(severity="critical") * 10, 1)
    real = composite_breakdown(cvss_score=9.8, severity="critical")
    assert real["inputs"]["cvss_estimated"] is False and real["inputs"]["cvss_used"] == 9.8


def _per_row(db, vid):
    """What the single-row path (open / edit / enrich) stores for this finding now."""
    v = db.get(Vulnerability, vid)
    before = v.composite_priority
    now = es.recompute_composite_priority(v, db, [], proven=False)
    v.composite_priority = before
    return now


def _db():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink):
        m.__table__.create(engine)
    return sessionmaker(bind=engine)()


def test_old_scores_of_severity_only_findings_are_rescored_once(monkeypatch):
    monkeypatch.setattr(es, "_SEVERITY_RESCORE", {})
    monkeypatch.setattr(es, "proven_finding_ids", lambda db, ids: set())   # no pentest tables here
    db = _db()
    db.add_all([
        Vulnerability(id=1, tenant_id=1, vuln_id="V1", title="t", severity="critical", status="open",
                      composite_priority=1.45),                                       # old: CVSS counted as 0
        Vulnerability(id=2, tenant_id=1, vuln_id="V2", title="t", severity="High", status="in_progress",
                      composite_priority=1.2),
        Vulnerability(id=3, tenant_id=1, vuln_id="V3", title="t", severity="critical", status="closed",
                      composite_priority=1.45),                                       # closed: left alone
        Vulnerability(id=4, tenant_id=1, vuln_id="V4", title="t", severity="critical", status="open",
                      cvss_score=4.0, composite_priority=2.0),                        # real CVSS: left alone
        Vulnerability(id=5, tenant_id=2, vuln_id="V5", title="t", severity="medium", status="open",
                      composite_priority=0.9),                                        # another tenant
    ])
    db.commit()
    assert es.backfill_composite_priorities(db, [1], limit=1) == 1                     # bounded: one per pass
    assert db.get(Vulnerability, 1).composite_priority == _per_row(db, 1) > 2.5
    assert db.get(Vulnerability, 2).composite_priority == 1.2
    assert es.backfill_composite_priorities(db, [1], limit=1) == 1                     # continues where it stopped
    assert db.get(Vulnerability, 2).composite_priority == _per_row(db, 2) > 1.2
    assert es.backfill_composite_priorities(db, [1], limit=1) == 0                     # done for this process
    assert es._SEVERITY_RESCORE[1] is None
    assert es.backfill_composite_priorities(db, [1]) == 0
    assert db.get(Vulnerability, 3).composite_priority == 1.45
    assert db.get(Vulnerability, 4).composite_priority == 2.0
    assert db.get(Vulnerability, 5).composite_priority == 0.9


def test_null_rows_still_come_first(monkeypatch):
    monkeypatch.setattr(es, "_SEVERITY_RESCORE", {})
    monkeypatch.setattr(es, "proven_finding_ids", lambda db, ids: set())   # no pentest tables here
    db = _db()
    db.add_all([Vulnerability(id=1, tenant_id=1, vuln_id="V1", title="t", severity="high", status="open"),
                Vulnerability(id=2, tenant_id=1, vuln_id="V2", title="t", severity="high", status="open",
                              composite_priority=1.0)])
    db.commit()
    assert es.backfill_composite_priorities(db, [1], limit=1) == 1
    assert db.get(Vulnerability, 1).composite_priority == _per_row(db, 1)
    assert db.get(Vulnerability, 2).composite_priority == 1.0


def _plan(title, os_family="windows", description=""):
    return heuristic_plan({"title": title, "description": description, "cve_id": "CVE-2025-8088",
                           "os_family": os_family, "asset_name": "PC1", "asset_type": "workstation"})["fix_artifact"]


def test_third_party_program_on_windows_is_upgraded_not_windows_updated():
    text = _plan("WinRAR 7.11: CVE-2025-8088")
    assert "upgrade WinRAR to the vendor's fixed version" in text and "The affected software is WinRAR 7.11" in text
    assert "WSUS" not in text and "KBArticleID" not in text


def test_windows_and_microsoft_findings_keep_the_windows_update_text():
    text = _plan("CVE-2025-58739 - Windows File Explorer", description="fixed by KB5066791")
    assert "Get-WindowsUpdate -Install -KBArticleID KB5066791" in text
    assert "KBArticleID <KB>" in _plan("CVE-2025-49708 - Microsoft Graphics Component")
    assert "WSUS" in _plan("Microsoft Edge 120.0: CVE-2025-1")


def test_other_systems_are_unchanged():
    assert "apt-get install --only-upgrade <package>" in _plan("Some finding", os_family="debian")
    assert "WSUS/Intune, or" in _plan("SMB signing not required")       # no program named: as before


def test_affected_software_reads_both_title_formats():
    assert affected_software({"title": "Mozilla Firefox (x64 en-US) 162.0.1: CVE-2025-1"}) == {
        "product": "Mozilla Firefox (x64 en-US)", "version": "162.0.1", "kb": None, "microsoft": False}
    assert affected_software({"title": "CVE-2010-3906 in dependency git@1:2.43"})["product"] == "git"
    assert affected_software({"title": "x", "component": "7-Zip"})["product"] == "7-Zip"
