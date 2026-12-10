"""Ported from r7 (3635044d): a finding with no numeric CVSS is scored from its severity band (not 0),
an exploit proven on the asset lifts it to the proven floor (main's rule), stored CVSS wins, and existing
rows are re-scored once per tenant DB."""
import os

os.environ.setdefault("SESSION_SECRET", "test-priority-proof")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, PentestExploitResult, Vulnerability, VulnerabilityAssetLink
from grc.modules.vuln_management.enrichment import enrichment_service as es
from grc.modules.vuln_management.enrichment.priority import (
    PROVEN_FLOOR, composite_breakdown, compute_composite_priority,
)


def test_missing_cvss_uses_severity_band_and_stored_cvss_wins():
    est = composite_breakdown(severity="critical")
    assert est["components"][0]["pts"] == 19.0 and est["inputs"]["cvss_estimated"] is True
    stored = composite_breakdown(cvss_score=4.0, severity="critical")
    assert stored["components"][0]["pts"] == 8.0 and stored["inputs"]["cvss_estimated"] is False
    assert compute_composite_priority(severity="info") is None  # info carries no estimate -> stays unscored
    assert compute_composite_priority(severity="critical") is not None


def test_proven_severity_only_finding_reaches_proven_floor_and_list_equals_detail():
    base = dict(severity="critical", epss_score=0.977, exploit_maturity="weaponized")
    assert compute_composite_priority(**base) < PROVEN_FLOOR
    p = compute_composite_priority(**base, proven=True)
    assert p >= PROVEN_FLOOR
    assert composite_breakdown(**base, proven=True)["total"] == round(p * 10, 1)


def test_rescore_runs_once_and_lifts_proven_finding():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, PentestExploitResult):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([
        Vulnerability(id=1, tenant_id=1, vuln_id="V1", title="vsftpd", severity="critical", composite_priority=4.5),
        Vulnerability(id=2, tenant_id=1, vuln_id="V2", title="ok", severity="low", cvss_score=3.0, composite_priority=2.0),
        PentestExploitResult(tenant_id=1, asset_id=1, finding_id="1", confirmed=True, status="executed"),
    ])
    db.commit()
    assert es.rescore_after_formula_change(db) == 1
    assert db.get(Vulnerability, 1).composite_priority >= PROVEN_FLOOR
    assert db.get(Vulnerability, 2).composite_priority == 2.0  # has CVSS, not proven -> untouched
    assert es.rescore_after_formula_change(db) == 0  # marker: never again
