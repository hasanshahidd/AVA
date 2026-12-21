"""Every import takes a customer's own file and loses nothing (owner rule): the wizard,
the older template endpoint, the findings bulk upload and the scan-report upload, on a
real Postgres scratch database (skipped when no server is reachable)."""
import asyncio
import importlib
import io
from types import SimpleNamespace

from starlette.datastructures import UploadFile

from tests import import_fixtures as F
from tests.pg_scratch import scratch_session

S = importlib.import_module("grc.modules.asset_import.service")


def _tenant(db):
    from grc.models import Tenant
    db.add(Tenant(id=1, name="t1", slug="t1"))
    db.commit()


def _wizard(db, content, name, kind="asset"):
    """analyze -> accept the suggested mapping -> commit, as the wizard does."""
    a = S.analyze(content, name, kind=kind)
    colmap = {h: g["field"] for h, g in a["suggested_mapping"].items()}
    commit = S.commit_vulns if kind == "vuln" else S.commit
    return commit(db, 1, content, name, colmap, header_row=a["header_row"], sheet=a["sheet"])


def _upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(io.BytesIO(data), filename=name)


def test_wizard_imports_our_template_and_a_foreign_register_without_losing_data():
    from grc.models import ITAsset
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        r1 = _wizard(db, F.template_csv(), "it_assets_template.csv")
        r2 = _wizard(db, F.foreign_xlsx(), "branch_register.xlsx")
        assert (r1["created"], r1["errors"]) == (15, [])   # description + example rows skipped
        assert (r2["created"], r2["errors"]) == (15, [])
        assets = {a.name: a for a in db.query(ITAsset).filter(ITAsset.tenant_id == 1)}
        assert len(assets) == 30 and "ERP System" not in assets

        t1 = assets["TPL-APP-01"]   # our template: OS normalised, criticality computed from CIA
        assert (t1.os_family, t1.os_normalized, t1.os_version) == ("linux", "ubuntu-22.04", "Ubuntu 22.04")
        assert t1.confidentiality_rating == 2 and t1.integrity_rating == 3 and t1.availability_rating == 2
        assert t1.owner_name == "Ops Team Lead" and t1.compliance_scope == ["PCI-DSS", "ISO27001"]
        assert t1.criticality and t1.criticality_score is not None and not t1.criticality_manual_override
        t13 = assets["TPL-APP-13"]  # a rating the customer wrote is kept
        assert t13.criticality == "critical" and t13.criticality_manual_override
        assert t13.criticality_override_reason == "Board-approved crown jewel"
        t15 = assets["TPL-APP-15"]  # no CIA, but a data classification: still computed, not overridden
        assert t15.criticality == "medium" and not t15.criticality_manual_override

        b1 = assets["BRN-WS-001"]   # foreign layout
        assert (b1.host_name, b1.ip_address) == ("BRN-WS-001", "192.168.50.1")
        assert (b1.os_family, b1.os_normalized, b1.os_version) == ("windows", "windows-10-22H2", "Windows 10 22H2")
        assert b1.criticality == "medium" and b1.criticality_manual_override
        assert b1.criticality_override_reason == "Imported from branch_register.xlsx"
        assert (b1.department, b1.owner_name, b1.serial_number, b1.location) == \
            ("Retail Banking", "Branch Manager 1", "SN000001", "Branch 101")
        extra = b1.platform_properties["import_extra"]
        assert extra["status"] == "discovered"
        assert extra["data"] == {"S.No": 1, "AV Agent": "EDR-Agent v7", "Domain Joined": "Yes"}
        assert assets["BRN-WS-002"].os_normalized == "rhel-8"


def test_reimport_matches_hostnames_case_insensitively_and_updates_in_place():
    from grc.models import ITAsset
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        _wizard(db, F.foreign_xlsx(), "branch_register.xlsx")
        lower = F.template_csv().replace(b"tpl-app-", b"TPL-app-")   # name differs only by case
        assert _wizard(db, lower, "t.csv")["created"] == 15
        again = _wizard(db, lower.replace(b"TPL-APP-", b"tpl-app-"), "t.csv")
        assert (again["created"], again["skipped"]) == (0, 15)
        a = S.analyze(F.foreign_xlsx(), "r.xlsx")
        colmap = {h: g["field"] for h, g in a["suggested_mapping"].items()}
        r = S.commit(db, 1, F.foreign_xlsx(), "r.xlsx", colmap, dupe_strategy="update", sheet="Assets")
        assert (r["created"], r["updated"]) == (0, 15)
        assert db.query(ITAsset).filter(ITAsset.tenant_id == 1).count() == 30


def test_scanner_export_keeps_every_cve_port_and_links_assets():
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        _wizard(db, F.foreign_xlsx(), "branch_register.xlsx")
        a = S.analyze(F.nessus_csv(), "scan.csv", kind="vuln")
        colmap = {h: g["field"] for h, g in a["suggested_mapping"].items()}
        preview = S.validate_vulns(db, 1, F.nessus_csv(), "scan.csv", colmap)
        assert preview["summary"]["create"] == len(F.nessus_rows()) and preview["summary"]["linked"] == 10
        r = _wizard(db, F.nessus_csv(), "scan.csv", kind="vuln")
        assert (r["created"], r["skipped"], r["errors"]) == (len(F.nessus_rows()), 0, [])
        assert "10 auto-linked" in r["message"]
        assert _wizard(db, F.nessus_csv(), "scan.csv", kind="vuln")["skipped"] == len(F.nessus_rows())


def test_older_template_endpoint_reads_a_bom_csv_and_skips_duplicates(monkeypatch):
    from grc.models import ITAsset
    ar = importlib.import_module("grc.routers.assets_router")
    monkeypatch.setattr(ar, "get_user_primary_tenant", lambda user, db: 1)
    data = b"\xef\xbb\xbf" + F.template_csv() + b"\n,,,,,,,,,,,,,,,,,,,,,,,,\n"
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        first = asyncio.run(ar.upload_assets_file(file=_upload(data, "t.csv"), tenant_id=None, db=db,
                                                  current_user=SimpleNamespace(id=None)))
        assert (first["imported"], first["total_errors"]) == (15, 0), first["errors"]
        second = asyncio.run(ar.upload_assets_file(file=_upload(data, "t.csv"), tenant_id=None, db=db,
                                                   current_user=SimpleNamespace(id=None)))
        assert (second["imported"], second["skipped"]) == (0, 15)
        a = db.query(ITAsset).filter(ITAsset.name == "TPL-APP-01").one()
        assert a.os_normalized == "ubuntu-22.04"


def test_findings_bulk_upload_dedupes_on_cve_and_links_assets(monkeypatch):
    vr = importlib.import_module("grc.modules.vuln_management.routers.vulnerabilities")
    monkeypatch.setattr(vr, "get_user_primary_tenant", lambda user, db: 1)
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        _wizard(db, F.foreign_xlsx(), "branch_register.xlsx")
        call = lambda: asyncio.run(vr.bulk_upload_vulnerabilities(  # noqa: E731
            file=_upload(F.nessus_csv(), "scan.csv"), db=db, current_user=SimpleNamespace(id=None), _perm=True))
        first = call()
        assert (first["created"], first["linked"], first["errors"]) == (len(F.nessus_rows()), 10, [])
        assert call()["created"] == 0


def test_scan_report_upload_dedupes_and_links(monkeypatch, tmp_path):
    rr = importlib.import_module("grc.modules.vuln_management.routers.reports")
    monkeypatch.setattr(rr, "get_user_tenants", lambda user, db: [1])
    monkeypatch.setattr(rr, "get_user_primary_tenant", lambda user, db: 1)
    monkeypatch.setattr(rr, "UPLOAD_DIR", str(tmp_path))
    from grc.models import VulnerabilityAssetLink
    with scratch_session(full_schema=True) as db:
        _tenant(db)
        _wizard(db, F.foreign_xlsx(), "branch_register.xlsx")
        call = lambda: asyncio.run(rr.upload_report(  # noqa: E731
            file=_upload(F.nessus_csv(), "scan.csv"), name="Q4 scan", report_type="vulnerability_scan",
            description=None, scan_tool="nessus", tenant_id=None, db=db, current_user=SimpleNamespace(id=None)))
        first = call()
        assert first.total_vulnerabilities == len(F.nessus_rows()) and first.critical_count == 6
        assert db.query(VulnerabilityAssetLink).count() == 10
        assert call().total_vulnerabilities == 0
