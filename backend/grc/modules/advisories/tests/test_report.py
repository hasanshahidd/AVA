"""Live advisory report download (PDF / Word / CSV), on sqlite."""
import csv
import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.advisories import router as adv_router
from grc.modules.advisories.applicability import recheck_all
from grc.modules.advisories.models import (
    Advisory, AdvisoryAssetApplicability, AdvisoryCve, AdvisoryEvent, AdvisoryMatchSession, AdvisorySource,
)

T = 1


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    tables = [m.__table__ for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, AdvisorySource, Advisory,
                                    AdvisoryCve, AdvisoryAssetApplicability, AdvisoryEvent, AdvisoryMatchSession)]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False)()
    monkeypatch.setattr(adv_router, "get_user_primary_tenant", lambda user, db: T)
    yield s
    s.close()


@pytest.fixture()
def advisory(db):
    """web01 has an open finding for CVE-2026-0001 (affected); pc01 runs Chrome 120 (possibly
    affected by CVE-2026-0002, < 121.0)."""
    web = ITAsset(tenant_id=T, name="web01", asset_type="server", detected_software_json=[])
    pc = ITAsset(tenant_id=T, name="pc01", asset_type="workstation",
                 detected_software_json=[{"name": "Google Chrome", "version": "120.0.1", "publisher": "Google LLC"}])
    db.add_all([web, pc])
    db.flush()
    v = Vulnerability(tenant_id=T, vuln_id="V-0001", title="OpenSSL overflow", severity="high",
                      cve_id="CVE-2026-0001", status="open")
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=web.id, link_source="scan"))
    a = Advisory(tenant_id=T, title="Patch now", status="open", severity="high")
    db.add(a)
    db.flush()
    db.add_all([AdvisoryCve(tenant_id=T, advisory_id=a.id, cve_id="CVE-2026-0001"),
                AdvisoryCve(tenant_id=T, advisory_id=a.id, cve_id="CVE-2026-0002",
                            affected_product="Chrome", affected_versions="< 121.0")])
    db.commit()
    recheck_all(db, T)
    db.commit()
    return a


def _call(db, advisory_id, fmt):
    return adv_router.download_advisory_report(advisory_id, fmt=fmt, db=db, user=SimpleNamespace(id=1))


def test_pdf_report(db, advisory):
    resp = _call(db, advisory.id, "pdf")
    assert resp.media_type == "application/pdf"
    assert resp.body.startswith(b"%PDF") and len(resp.body) > 1000
    assert f"advisory-{advisory.id}-report.pdf" in resp.headers["content-disposition"]


def test_docx_report(db, advisory):
    resp = _call(db, advisory.id, "docx")
    assert resp.body.startswith(b"PK")  # a docx is a zip


def test_csv_rows(db, advisory):
    rows = list(csv.reader(io.StringIO(_call(db, advisory.id, "csv").body.decode("utf-8-sig"))))
    assert rows[0] == ["Advisory", "CVE", "Verdict", "Asset", "Finding or reason"]
    assert len(rows) == 3
    assert rows[1][:4] == ["Patch now", "CVE-2026-0001", "Affected", "web01"]
    assert "V-0001 OpenSSL overflow (high)" in rows[1][4]
    assert rows[2][:4] == ["Patch now", "CVE-2026-0002", "Possibly affected", "pc01"]
    assert "inside the affected range" in rows[2][4]


def test_bad_format_and_missing_advisory(db, advisory):
    with pytest.raises(HTTPException) as bad:
        _call(db, advisory.id, "exe")
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as missing:
        _call(db, advisory.id + 999, "pdf")
    assert missing.value.status_code == 404


def test_match_session_pdf_and_docx(db):
    s = AdvisoryMatchSession(tenant_id=T, label="run", summary={"cves_checked": 2, "matched": 1},
                             result={"summary": {"cves_checked": 2, "matched": 1, "not_found": 1, "scope_size": 1},
                                     "matched": [{"cve_id": "CVE-2026-0001", "advisory_title": "Patch now",
                                                  "assets": [{"name": "web01", "severity": "high"}]}],
                                     "not_found": [{"cve_id": "CVE-2026-0002"}]})
    db.add(s)
    db.commit()
    pdf = adv_router.download_match_session(s.id, fmt="pdf", db=db, user=SimpleNamespace(id=1))
    assert pdf.body.startswith(b"%PDF")
    docx = adv_router.download_match_session(s.id, fmt="docx", db=db, user=SimpleNamespace(id=1))
    assert docx.body.startswith(b"PK")


def test_advisories_report_builder_dataset_uses_real_columns():
    """Report Builder / scheduled reports: the Advisories dataset is offered and names only real columns."""
    from grc.modules.advisories.models import Advisory
    from grc.routers.reporting_router import AVA_DATASET_ALLOWLIST, DATASET_LABELS, SERVER_DATASETS

    spec = SERVER_DATASETS["advisories"]
    cols = set(Advisory.__table__.columns.keys())
    assert "advisories" in AVA_DATASET_ALLOWLIST and DATASET_LABELS["advisories"]
    assert set(spec.fields) <= cols and set(spec.sortable) <= cols and set(spec.filterable) <= cols
    assert spec.default_order[0] in cols
