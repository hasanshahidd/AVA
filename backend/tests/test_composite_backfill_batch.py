"""The batched composite-priority backfill must score exactly like the per-row path.

backfill_composite_priorities pre-fetches every candidate's linked-asset rows in ONE query and
reduces them with _criticality_from_rows; recompute_composite_priority(asset_rows=None) still
does the three per-vuln lookups. Same rows in -> same score out.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-composite-backfill")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.vuln_management.enrichment import enrichment_service as es


def test_criticality_from_rows_matches_per_row_reductions():
    assert es._criticality_from_rows([]) == (None, None, False)
    rows = [("Low", None, False), (" HIGH ", 6.5, None), ("bogus", "x", True), ("medium", 8, False)]
    assert es._criticality_from_rows(rows) == ("high", 8.0, True)


def test_batched_backfill_equals_per_row_scoring():
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability, VulnerabilityAssetLink):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([
        ITAsset(id=1, tenant_id=1, name="a", asset_type="server", criticality="critical", internet_facing=True),
        ITAsset(id=2, tenant_id=1, name="b", asset_type="server", criticality="low", criticality_score=3.0),
        Vulnerability(id=1, tenant_id=1, vuln_id="V1", title="t1", severity="high", cvss_score=7.5),
        Vulnerability(id=2, tenant_id=1, vuln_id="V2", title="t2", severity="info"),          # asset-only signal
        Vulnerability(id=3, tenant_id=1, vuln_id="V3", title="t3", severity="info"),          # nothing -> stays NULL
        VulnerabilityAssetLink(vulnerability_id=1, asset_id=1),
        VulnerabilityAssetLink(vulnerability_id=1, asset_id=2),
        VulnerabilityAssetLink(vulnerability_id=2, asset_id=2),
    ])
    db.commit()
    expected = {v.id: es.recompute_composite_priority(v, db) for v in db.query(Vulnerability).all()}
    db.rollback()
    assert es.backfill_composite_priorities(db, [1]) == 2
    got = {v.id: v.composite_priority for v in db.query(Vulnerability).all()}
    assert got == expected and expected[3] is None and expected[1] is not None
