"""Report Builder: SBP dataset = the bank template's own columns, and the explicit
asset picker (asset_ids) narrows preview + every download format + breakdowns."""
import csv
import io
import importlib
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.models._37_artifact_catalog_tenant_artifacts import CompliancePluginRun
from grc.models._52_ctem_scope_models import CtemScope
from grc.models._pentest_exploit_results import PentestExploitResult
from grc.modules.sbp_inventory import registry as R
from grc.modules.sbp_inventory.models import SbpAssetInventory

rr = importlib.import_module("grc.routers.reporting_router")

TID = 1


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        ITAsset.__table__, Vulnerability.__table__, VulnerabilityAssetLink.__table__,
        PentestExploitResult.__table__, SbpAssetInventory.__table__, rr.Tenant.__table__,
    ])
    monkeypatch.setattr(rr, "_user_can", lambda *a, **k: True)
    monkeypatch.setattr(rr, "get_user_tenants", lambda *a, **k: [TID])
    s = sessionmaker(bind=engine)()
    for n in ("alpha", "bravo", "charlie"):
        s.add(ITAsset(tenant_id=TID, name=n, asset_type="infrastructure", ip_address=f"10.0.0.{len(n)}"))
    s.commit()
    yield s
    s.close()


def _ids(db):
    return {a.name: a.id for a in db.query(ITAsset).all()}


USER = SimpleNamespace(id=1, email="t@x")


def _csv(resp):
    return list(csv.reader(io.StringIO(resp.body.decode("utf-8-sig"))))


# ── SBP column mapping ───────────────────────────────────────────────────────

def test_sbp_dataset_offers_the_templates_52_columns_in_order():
    spec = rr.SERVER_DATASETS["sbp_inventory"]
    assert spec.fields == [f[0] for f in R.FIELDS]
    assert len(spec.fields) == 52
    assert [spec.export_labels[k] for k in spec.fields] == R.EXPORT_HEADERS
    assert spec.fields[:5] == ["asset_name", "application_description", "server_description",
                               "classification", "ip_address"]


def test_sbp_export_has_bank_headers_and_respects_asset_picker(db):
    ids = _ids(db)
    body = rr.ExportBody(dataset="sbp_inventory", format="csv", asset_ids=[ids["bravo"]])
    rows = _csv(rr.export_dataset(body, db=db, user=USER))
    assert rows[0] == [" ".join(h.split()) for h in R.EXPORT_HEADERS]  # CSV: one line per header
    assert len(rows) == 2                       # header + the one picked asset
    assert rows[1][0] == "bravo"                # A = Asset/ Application Name
    assert rows[1][4] == "10.0.0.5"             # E = IP Address


def test_sbp_query_rows_are_keyed_by_template_fields(db):
    res = rr.query_dataset(rr.QueryBody(dataset="sbp_inventory"), db=db, user=USER)
    assert res["total"] == 3
    assert set(res["rows"][0]) == {f[0] for f in R.FIELDS}


# ── asset picker on other asset-based datasets ──────────────────────────────

def test_assets_query_and_aggregate_honour_asset_ids(db):
    ids = _ids(db)
    pick = [ids["alpha"], ids["charlie"]]
    res = rr.query_dataset(rr.QueryBody(dataset="assets", asset_ids=pick), db=db, user=USER)
    assert sorted(r["name"] for r in res["rows"]) == ["alpha", "charlie"]
    agg = rr.aggregate_dataset(rr.AggregateBody(
        dataset="assets", group_by=["asset_type"],
        measures=[rr.AggregateMeasureSpec(id="n", fn="count", pct_of_total=True)], asset_ids=pick,
    ), db=db, user=USER)
    assert agg["rows"][0]["m_n"] == 2 and agg["grand"]["m_n"] == 2


def test_empty_asset_ids_means_every_asset(db):
    res = rr.query_dataset(rr.QueryBody(dataset="assets", asset_ids=[]), db=db, user=USER)
    assert res["total"] == 3


def test_vulnerabilities_filtered_through_asset_link(db):
    ids = _ids(db)
    v1 = Vulnerability(tenant_id=TID, vuln_id="V-1", title="on alpha", severity="high", status="open")
    v2 = Vulnerability(tenant_id=TID, vuln_id="V-2", title="on bravo", severity="low", status="open")
    db.add_all([v1, v2]); db.commit()
    db.add_all([VulnerabilityAssetLink(vulnerability_id=v1.id, asset_id=ids["alpha"]),
                VulnerabilityAssetLink(vulnerability_id=v2.id, asset_id=ids["bravo"])])
    db.commit()
    res = rr.query_dataset(rr.QueryBody(dataset="vulnerabilities", asset_ids=[ids["alpha"]]), db=db, user=USER)
    assert [r["title"] for r in res["rows"]] == ["on alpha"]
    out = _csv(rr.export_dataset(rr.ExportBody(dataset="vulnerabilities", format="csv",
                                               asset_ids=[ids["bravo"]]), db=db, user=USER))
    assert len(out) == 2 and "on bravo" in out[1]


def test_asset_key_columns_per_dataset():
    assert rr._asset_key_col(CompliancePluginRun) is CompliancePluginRun.asset_id
    assert rr._asset_key_col(PentestExploitResult) is PentestExploitResult.asset_id
    assert rr._asset_key_col(CtemScope) is None   # not asset-based: picker hidden, ids ignored


def test_xlsx_is_styled_and_keeps_bank_headers_verbatim(db):
    import openpyxl
    ids = _ids(db)
    body = rr.ExportBody(dataset="sbp_inventory", format="xlsx", asset_ids=[ids["alpha"]])
    wb = openpyxl.load_workbook(io.BytesIO(rr.export_dataset(body, db=db, user=USER).body))
    ws = wb.worksheets[0]
    assert [c.value for c in ws[1]] == R.EXPORT_HEADERS          # bank ingestion: row 1 exact
    assert ws["A1"].font.bold and ws["A1"].fill.fgColor.rgb.endswith("005B96")
    assert ws.freeze_panes == "B2" and ws.auto_filter.ref == "A1:AZ2"
    assert ws.column_dimensions["A"].width >= 10
    info = wb["Report info"]
    assert info["A1"].value == "SBP Offsite IT-Asset Inventory"
    assert any(r[1].value and "alpha" in str(r[1].value) for r in info.iter_rows(min_row=3))


def test_pdf_and_html_carry_title_and_scope(db):
    ids = _ids(db)
    html = rr.export_dataset(rr.ExportBody(dataset="assets", format="html", asset_ids=[ids["bravo"]]),
                             db=db, user=USER).body.decode()
    assert "<h1>Assets</h1>" in html and "Assets (1): bravo" in html and "#005B96" in html
    pdf = rr.export_dataset(rr.ExportBody(dataset="assets", format="pdf"), db=db, user=USER)
    assert pdf.status_code == 200 and pdf.body[:4] == b"%PDF"


def test_sbp_pdf_with_52_columns_and_long_cells_renders(db):
    # Regression: 52 columns at one page width made each header a page tall -> LayoutError.
    db.query(ITAsset).first().notes = "x" * 5000
    db.commit()
    resp = rr.export_dataset(rr.ExportBody(dataset="sbp_inventory", format="pdf"), db=db, user=USER)
    assert resp.status_code == 200 and resp.body[:4] == b"%PDF"
