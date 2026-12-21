"""Customer-style import files, built in code (no binary fixtures, no real data).

  template_csv()   our own template, description + example rows left in, 15 assets
  foreign_xlsx()   a register in someone else's layout: a cover sheet first, a title
                   row above the header, other column names, unknown columns, 15 assets
  nessus_csv()     a scanner export: one row per CVE, the same plugin on two hosts

`python -m tests.import_fixtures <dir>` writes the three files for a manual upload.
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

from grc.modules.asset_import.mapping import TEMPLATE_COLUMNS

TEMPLATE_OS = ["Microsoft Windows Server 2019", "Ubuntu 22.04", "Red Hat Enterprise Linux 8.6",
               "Microsoft Windows Server 2022", "VMware ESXi 7.0"]


def template_rows():
    rows = []
    for i in range(1, 16):
        r = {c[0]: "" for c in TEMPLATE_COLUMNS}
        r.update(name=f"TPL-APP-{i:02d}", description=f"Template asset {i}", asset_type="application",
                 host_name=f"tpl-app-{i:02d}.corp.example", ip_address=f"10.10.0.{i}", vendor="Acme",
                 location="DC-1", operating_system=TEMPLATE_OS[i % len(TEMPLATE_OS)],
                 data_classification="internal", internet_facing="false", network_segment="app-tier",
                 compliance_scope="PCI-DSS,ISO27001", owner_name="Ops Team Lead", owning_team="Platform",
                 valuation="1000", status="active", lifecycle_state="active", cde_environment="false")
        if i <= 12:   # CIA filled -> criticality is computed
            r.update(confidentiality_rating=str(1 + i % 5), integrity_rating="3", availability_rating="2")
        if i in (13, 14):   # a rating the customer set themselves
            r.update(criticality="critical", criticality_override_reason="Board-approved crown jewel")
        rows.append(r)
    return rows


def template_csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in TEMPLATE_COLUMNS])
    w.writerow([c[1] for c in TEMPLATE_COLUMNS])   # description row, as downloaded
    w.writerow([c[2] for c in TEMPLATE_COLUMNS])   # example row, as downloaded
    for r in template_rows():
        w.writerow([r[c[0]] for c in TEMPLATE_COLUMNS])
    return buf.getvalue().encode("utf-8")


FOREIGN_HEADERS = ["S.No", "Machine Name", "IP Addr", "Operating System", "OS Ver", "Asset Owner",
                   "Business Unit", "Criticality Level", "Serial No", "Location", "AV Agent", "Domain Joined"]
FOREIGN_OS = [("Windows Server", "2019"), ("Windows 10", "22H2"), ("Red Hat Enterprise Linux", "8.6"),
              ("Ubuntu", "22.04"), ("Windows Server", "2016")]
FOREIGN_CRIT = ["High", "Medium", "Critical", "Low", "High"]


def foreign_rows():
    rows = []
    for i in range(1, 16):
        os_name, os_ver = FOREIGN_OS[i % len(FOREIGN_OS)]
        rows.append([i, f"BRN-WS-{i:03d}", f"192.168.50.{i}", os_name, os_ver, f"Branch Manager {i}",
                     "Retail Banking" if i % 2 else "Treasury", FOREIGN_CRIT[i % len(FOREIGN_CRIT)],
                     f"SN{i:06d}", f"Branch {100 + i}", "EDR-Agent v7", "Yes" if i % 3 else "No"])
    return rows


def foreign_xlsx() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    cover = wb.active
    cover.title = "Cover"
    cover.append(["IT Asset Register"])
    cover.append(["Prepared by: Branch IT"])
    cover.append(["Version", "4.2"])
    ws = wb.create_sheet("Assets")
    ws.append(["Branch IT Asset Register - Q4"])   # title row above the header
    ws.append([])
    ws.append(FOREIGN_HEADERS)
    for r in foreign_rows():
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


NESSUS_HEADERS = ["Plugin ID", "CVE", "CVSS v2.0 Base Score", "Risk", "Host", "Protocol", "Port", "Name",
                  "Synopsis", "Description", "Solution", "See Also", "Plugin Output"]


def nessus_rows():
    rows = []
    for host in ("BRN-WS-001", "192.168.50.2"):   # one hostname, one IP: both link to imported assets
        for cve in ("CVE-2023-0001", "CVE-2023-0002", "CVE-2023-0003"):
            rows.append(["10001", cve, "9.3", "Critical", host, "tcp", "445", "SMB Remote Code Execution",
                         "Remote code execution.", "The SMB service is vulnerable.", "Apply the vendor patch.",
                         "https://example.org/advisory", "Detected via banner"])
        for port in ("443", "8443"):   # no CVE, same plugin on two ports
            rows.append(["20002", "", "5.0", "Medium", host, "tcp", port, "SSL Certificate Cannot Be Trusted",
                         "Untrusted certificate.", "The certificate chain is incomplete.", "Install a trusted cert.",
                         "", f"Subject: CN={host}"])
    rows.append(["30003", "", "", "None", "10.99.99.99", "tcp", "0", "Host Fully Qualified Domain Name Resolution",
                 "FQDN resolved.", "Informational.", "n/a", "", "resolved"])
    return rows


def nessus_csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(NESSUS_HEADERS)
    w.writerows(nessus_rows())
    return buf.getvalue().encode("utf-8")


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    (out / "our_template_15.csv").write_bytes(template_csv())
    (out / "foreign_register_15.xlsx").write_bytes(foreign_xlsx())
    (out / "nessus_export.csv").write_bytes(nessus_csv())
    print(f"wrote 3 files to {out}")
