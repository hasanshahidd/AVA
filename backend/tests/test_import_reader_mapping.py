"""The shared import reader and column mapping take a customer's own file, not only ours:
any delimiter / encoding, any sheet, a title above the header, their column names, and
our template's description / example rows never become data. No database needed."""
import io

import pytest

from grc.modules.asset_import import mapping as M
from grc.modules.asset_import import reader as R
from tests import import_fixtures as F


def _table(data: bytes, name: str, fields=None):
    return R.read_table(data, name, fields=fields)


# ── reader: CSV dialects and encodings ──────────────────────────────────────
@pytest.mark.parametrize("sep", [",", ";", "\t", "|"])
def test_csv_delimiter_is_sniffed(sep):
    text = sep.join(["Host Name", "IP Address", "Notes"]) + "\n" + sep.join(["srv-01", "10.0.0.1", "a, b"]) + "\n"
    t = _table(text.encode(), "x.csv")
    assert t["headers"] == ["Host Name", "IP Address", "Notes"]
    assert t["rows"][0][:2] == ["srv-01", "10.0.0.1"]


def test_semicolon_csv_with_decimal_commas():
    t = _table(b"name;ip_address;valuation\nsrv-01;10.0.0.1;1,5\nsrv-02;10.0.0.2;2,5\n", "eu.csv")
    assert t["headers"] == ["name", "ip_address", "valuation"]
    assert [r[0] for r in t["rows"]] == ["srv-01", "srv-02"]


def test_csv_with_bom_keeps_a_clean_first_header():
    t = _table("\ufeffname,ip_address\nsrv-01,10.0.0.1\n".encode("utf-8"), "bom.csv")
    assert t["headers"][0] == "name"


def test_cp1252_csv_is_read_instead_of_failing():
    t = _table("name,location\nsrv-01,Café Zürich – 2nd floor\n".encode("cp1252"), "win.csv")
    assert t["rows"][0][1] == "Café Zürich – 2nd floor"


def test_utf16_unicode_text_export_is_read():
    t = _table("name\tip_address\nsrv-01\t10.0.0.1\n".encode("utf-16"), "export.txt")
    assert t["headers"] == ["name", "ip_address"] and t["rows"][0] == ["srv-01", "10.0.0.1"]


# ── reader: workbooks ───────────────────────────────────────────────────────
def test_xls_gets_a_save_as_message():
    with pytest.raises(ValueError, match="Save As"):
        _table(b"\xd0\xcf\x11\xe0" + b"\0" * 100, "old.xls")
    with pytest.raises(ValueError, match="Save As"):   # an .xls renamed to .xlsx
        _table(b"\xd0\xcf\x11\xe0" + b"\0" * 100, "renamed.xlsx")


def test_the_data_sheet_wins_over_a_cover_sheet_and_the_title_row_is_skipped():
    t = _table(F.foreign_xlsx(), "register.xlsx")
    assert t["sheet"] == "Assets" and t["sheets"] == ["Cover", "Assets"]
    assert t["headers"] == F.FOREIGN_HEADERS
    assert len(t["rows"]) == 15


def test_a_named_sheet_can_be_chosen():
    t = _table(F.foreign_xlsx(), "register.xlsx")
    assert R.read_table(F.foreign_xlsx(), "register.xlsx", sheet="Cover")["sheet"] == "Cover"
    with pytest.raises(ValueError, match="no sheet named"):
        R.read_table(F.foreign_xlsx(), "register.xlsx", sheet="Nope")
    assert t["header_row"] == 1   # cleaned grid: title row, header (the blank row is dropped)


def test_blank_and_repeated_headers_never_merge_columns():
    t = _table(b"name,Notes,,Notes\nsrv-01,a,b,c\n", "x.csv")
    assert t["headers"] == ["name", "Notes", "Column 3", "Notes (2)"]


def test_unsupported_and_empty_files_say_why():
    with pytest.raises(ValueError, match="Unsupported"):
        _table(b"%PDF-1.4", "scan.pdf")
    with pytest.raises(ValueError, match="empty"):
        _table(b"", "x.csv")


# ── mapping: our template maps 1:1 ──────────────────────────────────────────
TEMPLATE_FIELD = {
    "operating_system": "os_family", "confidentiality_rating": "confidentiality",
    "integrity_rating": "integrity", "availability_rating": "availability", "owner_name": "owner",
}


def test_our_template_headers_map_one_to_one():
    headers = [c[0] for c in M.TEMPLATE_COLUMNS]
    got = {h: g["field"] for h, g in M.guess_mapping(headers).items()}
    assert got == {h: TEMPLATE_FIELD.get(h, h) for h in headers}


def test_template_description_and_example_rows_are_skipped_but_real_rows_are_not():
    t = _table(F.template_csv(), "it_assets_template.csv")
    markers = [r for r in t["rows"] if M.is_template_marker_row(t["headers"], r)]
    assert len(markers) == 2 and markers[1][0] == "ERP System"
    sparse = ["Payroll", "", "application"] + [""] * 18 + ["active", "active", "false", "", ""]
    assert not M.is_template_marker_row(t["headers"], sparse)


def test_foreign_headers_map_to_our_fields():
    got = {h: g["field"] for h, g in M.guess_mapping(F.FOREIGN_HEADERS).items()}
    assert got == {
        "S.No": None, "Machine Name": "host_name", "IP Addr": "ip_address", "Operating System": "os_family",
        "OS Ver": "os_version", "Asset Owner": "owner", "Business Unit": "department",
        "Criticality Level": "criticality", "Serial No": "serial_number", "Location": "location",
        "AV Agent": None, "Domain Joined": None,
    }


def test_a_stronger_later_column_takes_the_field_from_a_weaker_earlier_one():
    got = M.guess_mapping(["Plugin ID", "Name"], fields=M.VULN_FIELDS)
    assert got["Name"]["field"] == "title" and got["Plugin ID"]["field"] is None


def test_scanner_export_headers_map():
    got = {h: g["field"] for h, g in M.guess_mapping(F.NESSUS_HEADERS, fields=M.VULN_FIELDS).items()}
    assert got["Name"] == "title" and got["Risk"] == "severity" and got["Host"] == "affected_host"
    assert got["CVE"] == "cve_id" and got["Port"] == "affected_port" and got["Plugin Output"] == "evidence"
    assert got["Description"] == "description" and got["Solution"] == "recommendation"
    assert got["Synopsis"] is None and got["Plugin ID"] is None   # kept as extra columns


def test_value_normalization_for_new_fields():
    assert M.normalize_value("internet_facing", "Yes") is True
    assert M.normalize_value("cde_environment", "false") is False
    assert M.normalize_value("compliance_scope", "PCI-DSS, ISO27001") == ["PCI-DSS", "ISO27001"]
    assert M.normalize_value("affected_port", "443/tcp") == 443
    assert M.normalize_value("severity", "None") == "info"


# ── vuln report parser (POST /vuln-management/reports) ──────────────────────
def test_report_parser_keeps_every_cve_and_extra_columns():
    from grc.modules.vuln_management.routers.reports import parse_report
    found = parse_report(F.nessus_csv(), "scan.csv")
    assert len(found) == len(F.nessus_rows())
    smb = [f for f in found if f["affected_host"] == "BRN-WS-001" and f["cve_id"]]
    assert sorted(f["cve_id"] for f in smb) == ["CVE-2023-0001", "CVE-2023-0002", "CVE-2023-0003"]
    assert smb[0]["affected_port"] == 445 and smb[0]["evidence"] == "Detected via banner"
    assert smb[0]["template_fields"]["import_extra"]["Synopsis"] == "Remote code execution."
    assert next(f for f in found if f["affected_host"] == "10.99.99.99")["severity"] == "info"


def test_multi_cve_cell_keeps_the_list():
    from grc.modules.asset_import.service import split_multi_cve
    rec, extra = {"cve_id": "CVE-2021-0001, CVE-2021-0002"}, {}
    split_multi_cve(rec, extra)
    assert rec["cve_id"] == "CVE-2021-0001" and extra["CVEs"] == "CVE-2021-0001, CVE-2021-0002"


def test_a_shared_generic_word_alone_does_not_map_a_column():
    g = M.guess_mapping(["Last Patch Date", "Purchase Date", "Machine Name"])
    assert g["Last Patch Date"]["field"] is None          # not purchase_date: kept as an extra column
    assert g["Purchase Date"]["field"] == "purchase_date"
    assert g["Machine Name"]["field"] == "host_name"
