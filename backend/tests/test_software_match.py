"""Installed program -> CVEs: only a product we really know is looked up, by its whole name and its publisher.
The program names are real ones from a Windows 11 PC."""
import json
import os
import time

os.environ.setdefault("SESSION_SECRET", "test-software-match")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc.models import Base, ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.pentest import service as pt, sw_match as sw


def _row(name, version, publisher=None, source="registry", **extra):
    return {"name": name, "version": version, "publisher": publisher, "source": source, **extra}


def _cpe(name, version, publisher=None, **extra):
    """vendor:product:version of the first CPE, None when the product is not known."""
    cpes = sw.cpes(_row(name, version, publisher, **extra))
    return ":".join(cpes[0].split(":")[3:6]) if cpes else None


REDIS = _row("Redis on Windows", "5.0.14.1", "Poradowski.com")
INSIGHT = _row("Redis Insight 3.4.2", "3.4.2", "Redis Ltd.")
CODE = _row("Microsoft Visual Studio Code (User)", "1.151.1", "Microsoft Corporation")


@pytest.mark.parametrize("name, version, publisher", [
    ("Bluefin 1.7.0 - PostgreSQL 18", "1.7.0-1", "EnterpriseDB"),
    ("Redis Insight 3.4.2", "3.4.2", "Redis Ltd."),
    ("Microsoft Teams Meeting Add-in for Microsoft Office", "1.26.25904", "Microsoft"),
    ("Microsoft Office Standard 2016", "16.0.4266.1001", "Microsoft Corporation"),
    ("Microsoft Edge WebView2 Runtime", "159.0.4402.55", "Microsoft Corporation"),
    ("pgAgent_PG18 4.2.3", "4.2.3-1", "EnterpriseDB"), ("psqlODBC 13.02.0000", "13.02.0000-1", "EnterpriseDB"),
    ("pgJDBC 42.7.2", "42.7.2-1", None), ("GitHub CLI", "2.106.1", "GitHub, Inc."),
    ("Chrome Remote Desktop Host", "157.0.8103.41", None), ("Python Launcher", "3.11.9150.0", "Python Software Foundation"),
    ("Python 3.11.9 pip Bootstrap (64-bit)", "3.11.9150.0", "Python Software Foundation"),
    ("MySQL Workbench 8.0 CE", "8.0.32", "Oracle Corporation"), ("MySQL Connector/ODBC 8.0", "8.0.32", "Oracle Corporation"),
    ("Microsoft SQL Server Management Studio - 18.12", "15.0.18424.0", "Microsoft Corporation"),
    ("Mozilla Maintenance Service", "90.0", None), ("Mozilla Firefox ESR (x64 en-US)", "128.3.1", "Mozilla"),
    ("Adobe Acrobat 2020", "20.005.30331", "Adobe"), ("Docker Desktop Helper", "1.0", "Docker Inc."),
    ("Inhouse Tool", "1.2", None), ("Teams Machine-Wide Installer", "1.4.0.19572", "Microsoft Corporation"),
    ("Google Chrome", "159.0", "Some Other Vendor"),       # the right name from the wrong publisher
    ("Redis", "3.4.2", "Acme"), ("PostgreSQL 18", None, "PostgreSQL Global Development Group"),
])
def test_companions_addins_and_unknown_products_get_no_product(name, version, publisher):
    assert _cpe(name, version, publisher) is None
    assert sw.status(_row(name, version, publisher), "windows") == "not_matched"


@pytest.mark.parametrize("name, version, publisher, cpe", [
    ("PostgreSQL 18", "18.7-4", "PostgreSQL Global Development Group", "postgresql:postgresql:18.7"),
    ("PostgreSQL 18 ", "18.0-2", None, "postgresql:postgresql:18.0"),
    ("Redis on Windows", "5.0.14.1", "Poradowski.com", "redis:redis:5.0.14.1"),
    ("MariaDB 12.3 (x64)", "12.3.2.0", "MariaDB Corporation Ab", "mariadb:mariadb:12.3.2.0"),
    ("MySQL Server 8.0", "8.0.32", "Oracle Corporation", "oracle:mysql:8.0.32"),
    ("Google Chrome", "159.0.8154.59", "Google LLC", "google:chrome:159.0.8154.59"),
    ("Microsoft Edge", "159.0.4402.55", "Microsoft Corporation", "microsoft:edge_chromium:159.0.4402.55"),
    ("Microsoft Visual Studio Code (User)", "1.151.1", "Microsoft Corporation", "microsoft:visual_studio_code:1.151.1"),
    ("Mozilla Firefox (x64 en-US)", "90.0", None, "mozilla:firefox:90.0"),
    ("Python 3.11.9 (64-bit)", "3.11.9150.0", "Python Software Foundation", "python:python:3.11.9"),
    ("Python 3.11.9 Core Interpreter (64-bit)", "3.11.9150.0", "Python Software Foundation", "python:python:3.11.9"),
    ("Git", "2.56.1.2", "The Git Development Community", "git-scm:git:2.56.1.2"),
    ("Node.js", "22.24.0", "Node.js Foundation", "nodejs:node.js:22.24.0"),
    ("WinRAR 7.23 (64-bit)", "7.23.0", "win.rar GmbH", "rarlab:winrar:7.23.0"),
    ("7-Zip 19.00 (x64)", "19.00", None, "7-zip:7-zip:19.00"),
    ("Zoom Workplace (64-bit)", "7.2.51704", "Zoom", "zoom:workplace_desktop:7.2.51704"),
    ("VLC media player", "3.0.16", "VideoLAN", "videolan:vlc_media_player:3.0.16"),
    ("Notepad++ (64-bit x64)", "8.5.3", "Notepad++ Team", r"notepad-plus-plus:notepad\+\+:8.5.3"),
    ("Wireshark 4.0.5 64-bit", "4.0.5", "The Wireshark developer community, https://www.wireshark.org", "wireshark:wireshark:4.0.5"),
    ("PuTTY release 0.78 (64-bit)", "0.78.0.0", "Simon Tatham", "putty:putty:0.78.0.0"),
    ("AnyDesk", "ad 7.0.14", "AnyDesk Software GmbH", "anydesk:anydesk:7.0.14"),
    ("Ollama version 0.40.21", "0.40.21", "Ollama", "ollama:ollama:0.40.21"),
    ("Postman x64 12.40.4", "12.40.4", "Postman", "postman:postman:12.40.4"),
    ("FFmpeg", "8.1.1", "Gyan", "ffmpeg:ffmpeg:8.1.1"),
    ("Java(TM) SE Development Kit 17.0.9 (64-bit)", "17.0.9.0", "Oracle Corporation", "oracle:jdk:17.0.9.0"),
    ("Tenable Nessus (x64)", "10.12.4.20038", "Tenable, Inc.", "tenable:nessus:10.12.4.20038"),
    ("Adobe Acrobat Reader - English", "23.003.20201", "Adobe", "adobe:acrobat_reader_dc:23.003.20201"),
])
def test_real_products_are_known(name, version, publisher, cpe):
    assert _cpe(name, version, publisher) == cpe
    assert sw.status(_row(name, version, publisher), "windows") == "matched"


def test_linux_packages_are_left_to_the_package_matcher():
    deb = _row("git", "1:2.43.0-1ubuntu7.3", "Ubuntu Developers", "dpkg")
    assert sw.cpes(deb) == []
    assert sw.status(deb, "linux", "Ubuntu 24.04.3 LTS") == "packages"
    assert sw.status(deb, "linux", "SomeLinux 1") == "not_matched"           # no feed: do not call it checked
    edr = _row("openssl", "3.0.2", None, "crowdstrike")                      # a vendor's list of the same packages
    assert sw.cpes(edr, "linux") == [] and sw.status(edr, "linux", "Ubuntu 22.04") == "not_matched"
    assert sw.cpes(_row("PostgreSQL", "16.4", None, "software-agent"), "linux")   # read from the product itself


def _hit(vid, rng="< 6.2.20 (unknown)", target="*", name="Redis on Windows", version="5.0.14.1"):
    return {"vulnerability": {"id": vid, "severity": "High"}, "artifact": {"name": name, "version": version},
            "matchDetails": [{"found": {"versionConstraint": rng,
                                        "cpes": [f"cpe:2.3:a:redis:redis:*:*:*:*:*:{target}:*:*"]}}]}


def test_only_records_that_name_affected_versions_on_this_system_count():
    doc = {"matches": [_hit("CVE-1"), _hit("CVE-2", "none (unknown)"), _hit("CVE-3", target="android"),
                       _hit("CVE-4", target="windows"), _hit("CVE-5", target="macos"), _hit("CVE-6", target="maven"),
                       {"vulnerability": {"id": "CVE-7"}, "artifact": {}}]}
    ids = lambda fam: [m["vulnerability"]["id"] for m in sw.proven(doc, fam)["matches"]]
    assert ids("windows") == ["CVE-1", "CVE-4", "CVE-6", "CVE-7"]
    assert ids("macos") == ["CVE-1", "CVE-5", "CVE-6", "CVE-7"]
    assert "CVE-3" not in ids(None) and "CVE-4" in ids(None)
    assert len(doc["matches"]) == 7                                           # the input is not changed


# ── in the app ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def pc(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Tenant(id=1, name="T", slug="t"))
    db.add(ITAsset(id=7, tenant_id=1, name="pc", asset_type="endpoint", host_name="pc", os_family="windows",
                   os_version="Windows 11 Pro", detected_software_json=[REDIS, INSIGHT, CODE]))
    db.commit()
    asked = []

    def answer(*matches, stdout=None):
        def run(lane, argv, workdir=None, **kw):
            asked.append([c["name"] for c in json.load(open(os.path.join(workdir, "sbom.json"), encoding="utf-8"))["components"]])
            return {"stdout": json.dumps({"matches": list(matches)}) if stdout is None else stdout}
        monkeypatch.setattr(pt, "_lane_container_run", run)
    yield db, answer, asked
    db.close()


def _open(db):
    db.expire_all()
    return sorted(v.cve_id for v in db.query(Vulnerability) if v.status == "open")


def _age(db):
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.commit()


def test_only_known_products_are_sent_to_the_matcher(pc):
    db, answer, asked = pc
    answer(_hit("CVE-2025-1"))
    assert pt._software_cve_findings(db, 1, 7, "pc") == 1
    assert asked == [["Redis on Windows", "Microsoft Visual Studio Code (User)"]]
    v = db.query(Vulnerability).one()
    assert (v.source, v.cve_id, v.affected_component) == ("software:cpe", "CVE-2025-1", "Redis on Windows@5.0.14.1")


def test_an_earlier_wrong_match_is_closed_once_the_matcher_answers(pc):
    db, answer, _ = pc
    answer(_hit("CVE-2025-1"), _hit("CVE-2025-2"))
    pt._software_cve_findings(db, 1, 7, "pc")
    _age(db)
    answer(stdout="")                                    # the matcher did not answer: nothing is known, nothing closes
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == ["CVE-2025-1", "CVE-2025-2"]
    answer(_hit("CVE-2025-2"))
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == ["CVE-2025-2"]
    _age(db)
    answer()                                             # it answered: no CVE left
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == []


def test_no_known_product_left_closes_the_old_wrong_findings_but_an_empty_list_does_not(pc):
    db, answer, asked = pc
    answer(_hit("CVE-2025-1"))
    pt._software_cve_findings(db, 1, 7, "pc")
    _age(db)
    asset = db.get(ITAsset, 7)
    asset.detected_software_json = []
    db.commit()
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == ["CVE-2025-1"]                   # the list was not read
    asset.detected_software_json = [INSIGHT]
    db.commit()
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == [] and len(asked) == 1


def test_accepted_findings_and_other_assets_findings_are_left_alone(pc):
    db, answer, _ = pc
    answer(_hit("CVE-2025-1"), _hit("CVE-2025-2"))
    pt._software_cve_findings(db, 1, 7, "pc")
    db.query(Vulnerability).filter(Vulnerability.cve_id == "CVE-2025-1").update({"status": "risk_accepted"})
    # the tracked product's own asset is linked to the host's finding: its scan must not close the host's row
    db.add(ITAsset(id=8, tenant_id=1, name="redis", asset_type="application", parent_asset_id=7, os_family="windows",
                   detected_software_json=[{**REDIS, "source": "host-inventory"}]))
    host_row = db.query(Vulnerability).filter(Vulnerability.cve_id == "CVE-2025-2").one()
    db.add(VulnerabilityAssetLink(vulnerability_id=host_row.id, asset_id=8))
    db.commit()
    _age(db)
    answer()
    pt._software_cve_findings(db, 1, 8, "pc")
    assert _open(db) == ["CVE-2025-2"]
    pt._software_cve_findings(db, 1, 7, "pc")
    assert _open(db) == []
    assert db.query(Vulnerability).filter(Vulnerability.status == "risk_accepted").count() == 1


def test_the_same_list_in_another_order_gives_the_same_request(pc):
    db, answer, asked = pc
    py = [_row("Python 3.11.9 Core Interpreter (64-bit)", "3.11.9150.0"), _row("Python 3.11.9 (64-bit)", "3.11.9150.0")]
    for rows in (py, py[::-1]):
        answer()
        db.get(ITAsset, 7).detected_software_json = rows
        db.commit()
        pt._software_cve_findings(db, 1, 7, "pc")
    assert asked == [["Python 3.11.9 (64-bit)"]] * 2


def test_a_tracked_product_installed_from_a_linux_package_takes_its_hosts_findings(pc):
    db, answer, asked = pc
    pg = _row("postgresql-16", "16.4-0ubuntu0.24.04.1", None, "dpkg", promoted_asset_id=10)
    db.add(ITAsset(id=9, tenant_id=1, name="db", asset_type="server", os_family="linux",
                   os_version="Ubuntu 24.04.3 LTS", detected_software_json=[pg]))
    db.add(ITAsset(id=10, tenant_id=1, name="pg", asset_type="application", parent_asset_id=9, os_family="linux",
                   detected_software_json=[_row("PostgreSQL", "16.4", None, "software-agent")]))
    v = Vulnerability(tenant_id=1, vuln_id="AIPT-LINUX-9-pkg-CVE-2025-9", cve_id="CVE-2025-9", severity="high", status="open",
                      title="CVE-2025-9 in postgresql-16 16.4-0ubuntu0.24.04.1", source="software:packages")
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=9))
    db.commit()
    answer(_hit("CVE-2025-1"))
    assert pt._software_cve_findings(db, 1, 10, "db") == 1
    db.commit()
    assert asked == []
    assert db.query(VulnerabilityAssetLink).filter_by(asset_id=10).one().vulnerability_id == v.id


def test_cves_over_the_row_limit_are_not_called_fixed(pc, monkeypatch):
    from grc.modules.pentest import repo_scan_tools as rt
    db, answer, _ = pc
    hits = [_hit(f"CVE-2025-{i}") for i in range(1, 6)]
    answer(*hits)
    pt._software_cve_findings(db, 1, 7, "pc")
    _age(db)
    monkeypatch.setattr(rt, "_MAX_ROWS_PER_TOOL", 2)
    answer(*hits[:4])
    start = datetime.utcnow()
    assert pt._software_cve_findings(db, 1, 7, "pc") == 2
    pt._close_fixed_agent_findings(db, 1, 7, start)      # the agent path's own closing step runs after it
    assert _open(db) == ["CVE-2025-1", "CVE-2025-2", "CVE-2025-3", "CVE-2025-4"]


def test_a_hostile_program_name_costs_nothing():
    start = time.perf_counter()
    assert sw.cpes(_row("(" + " x64" * 20000, "1.0")) == []
    assert time.perf_counter() - start < 0.5


def test_a_tracked_product_without_its_own_system_uses_its_hosts(pc):
    db, answer, asked = pc
    db.add(ITAsset(id=9, tenant_id=1, name="db", asset_type="server", os_family="linux"))
    db.add(ITAsset(id=10, tenant_id=1, name="ssl", asset_type="application", parent_asset_id=9,
                   detected_software_json=[_row("openssl", "3.0.2", None, "crowdstrike")]))
    db.commit()
    answer(_hit("CVE-2025-1"))
    assert pt._software_cve_findings(db, 1, 10, "db") == 0 and asked == []
