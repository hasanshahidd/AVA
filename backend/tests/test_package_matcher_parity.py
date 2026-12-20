"""One package matcher for the agent and the agentless scan (agent 1.5.3): the same packages give the same
findings, whichever way the host was read."""
import json
import os
import re

os.environ.setdefault("SESSION_SECRET", "test-package-matcher")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc.models import Base, ITAsset, Tenant, Vulnerability
from grc.modules.ai_inventory.service import ingest_ai_items
from grc.modules.compliance_plugins.services import agentless_inventory as inv, software_normaliser as sn
from grc.modules.pentest import linux_scan_tools as lst, pkg_match as pm, service as pt
from grc.routers import agents_router as ar

SSL = {"name": "libssl3", "version": "3.0.2-0ubuntu1.10", "source": "dpkg",
       "source_package": "openssl", "source_version": "3.0.2-0ubuntu1.10"}
TRIVY = json.dumps({"Metadata": {"OS": {"Family": "ubuntu", "Name": "22.04"}}, "Results": [{
    "Class": "os-pkgs", "Type": "ubuntu",
    "Packages": [{"Name": "libssl3", "Version": "3.0.2", "Release": "0ubuntu1.10", "SrcName": "openssl",
                  "SrcVersion": "3.0.2", "SrcRelease": "0ubuntu1.10"}],
    "Vulnerabilities": [{"VulnerabilityID": "CVE-2023-0001", "PkgName": "libssl3", "Severity": "LOW"}]}]})


def _match(vid, name="libssl3", src="openssl", related=(), sev="Medium", fix="3.0.2-0ubuntu1.12"):
    return {"vulnerability": {"id": vid, "severity": sev, "fix": {"versions": [fix] if fix else []}},
            "relatedVulnerabilities": [{"id": r} for r in related],
            "artifact": {"name": name, "version": "3.0.2-0ubuntu1.10", "type": "deb", "upstreams": [{"name": src}]}}


def _grype(*matches):
    """grype's answer; like the real one it flags the probe package that goes into every list."""
    probe = {"vulnerability": {"id": "CVE-2000-1", "severity": "High"}, "artifact": {"name": "openssl", "version": "0-0.ava"}}
    return {"stdout": json.dumps({"matches": [probe, *matches]})}


@pytest.fixture
def host(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Tenant(id=1, name="T", slug="t"))
    db.add(ITAsset(id=7, tenant_id=1, name="lab", asset_type="server", host_name="lab", os_version="Ubuntu 22.04.5 LTS"))
    db.commit()
    monkeypatch.setattr(pt, "_agent_wesng_findings", lambda *a: 0)
    monkeypatch.setattr(pt, "_software_cve_findings", lambda *a: 0)
    yield db, SimpleNamespace(id=1, asset_id=7, tenant_id=1, target="lab", credentialed=True)
    db.close()


def _age(db):
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.commit()


# ── what the matcher is told ────────────────────────────────────────────────────────────────────────────

def _purl(pkg, os_name, fam="linux"):
    return json.loads(pm.sbom([pkg], os_name, fam))["components"][0]["purl"]


def test_deb_purl_names_the_source_package():
    assert _purl(SSL, "Ubuntu 22.04.5 LTS") == ("pkg:deb/ubuntu/libssl3@3.0.2-0ubuntu1.10?distro=ubuntu-22.04"
                                                "&upstream=openssl%403.0.2-0ubuntu1.10")


def test_rpm_purl_carries_release_epoch_source_and_module():
    p = {"name": "nodejs", "version": "10.24.0", "release": "1.module+el8", "epoch": "1", "source_package": "nodejs",
         "source_version": "10.24.0-1.module+el8", "module": "nodejs:10:803:229f"}
    assert _purl(p, "Red Hat Enterprise Linux 8.6") == (
        "pkg:rpm/rhel/nodejs@10.24.0-1.module+el8?distro=rhel-8&epoch=1"
        "&upstream=nodejs-10.24.0-1.module%2Bel8.src.rpm&rpmmod=nodejs%3A10%3A803%3A229f")


@pytest.mark.parametrize("os_name,distro", [
    ("redhat 9.3", "rhel-9"), ("CentOS Linux 7 (Core)", "centos-7"), ("Rocky Linux 9.2", "rocky-9"),
    ("AlmaLinux 9.4", "almalinux-9"), ("Oracle Linux Server 8.9", "oracle-8"), ("Amazon Linux 2023", "amazon-2023"),
    ("SUSE Linux Enterprise Server 15 SP5", "sles-15.5"), ("suse linux enterprise server 15.5", "sles-15.5")])
def test_rpm_distros(os_name, distro):
    assert f"distro={distro}" in _purl({"name": "x", "version": "1", "release": "2"}, os_name)


def test_an_older_agent_without_source_names_still_matches():
    assert _purl({"name": "wget", "version": "1.21.2-2ubuntu1"}, "Ubuntu 22.04") == \
        "pkg:deb/ubuntu/wget@1.21.2-2ubuntu1?distro=ubuntu-22.04"


def test_trivy_package_list_reads_like_the_agents():
    pkgs, os_name = pm.trivy_packages(TRIVY)
    assert os_name == "ubuntu 22.04"
    assert pm.sbom(pkgs, os_name, "linux") == pm.sbom([SSL], "Ubuntu 22.04.5 LTS", "linux")
    rpm = {"Metadata": {"OS": {"Family": "oracle", "Name": "8.9"}}, "Results": [{"Class": "os-pkgs", "Packages": [
        {"Name": "openssl-libs", "Version": "1.1.1k", "Release": "5.el8", "Epoch": 1, "SrcName": "openssl",
         "SrcVersion": "1.1.1k", "SrcRelease": "5.el8", "Modularitylabel": ""}]}]}
    pkgs, os_name = pm.trivy_packages(json.dumps(rpm))
    agent = {"name": "openssl-libs", "version": "1.1.1k", "release": "5.el8", "epoch": "1",
             "source_package": "openssl", "source_version": "1.1.1k-5.el8"}
    assert pm.sbom(pkgs, os_name, "linux") == pm.sbom([agent], "Oracle Linux Server 8.9", "linux")
    assert pm.trivy_packages("") == ([], "") and pm.trivy_packages("not json") == ([], "")


# ── what comes back ─────────────────────────────────────────────────────────────────────────────────────

def test_one_row_per_cve_names_every_package_and_its_fix():
    rows = pm.rows(_grype(_match("CVE-2023-1"), _match("CVE-2023-1", name="openssl"))["stdout"], "lab", 7)
    assert len(rows) == 1
    f = rows[0]["fields"]
    assert rows[0]["cve_id"] == "CVE-2023-1" and f["affected_component"] == "openssl" and f["severity"] == "medium"
    assert "pkg=libssl3" in f["evidence"] and "pkg=openssl" in f["evidence"] and "fixed=3.0.2-0ubuntu1.12" in f["evidence"]


def test_a_vendor_advisory_becomes_one_row_per_cve():
    rows = pm.rows(_grype(_match("ELSA-2022-5818", related=("CVE-2022-1292", "CVE-2022-2068")))["stdout"], "lab", 7)
    assert sorted(r["cve_id"] for r in rows) == ["CVE-2022-1292", "CVE-2022-2068"]
    assert all("ELSA-2022-5818" in r["title"] for r in rows) and len({r["vid"] for r in rows}) == 2


def test_every_match_is_kept_on_an_unpatched_host():
    assert len(pm.rows(_grype(*[_match(f"CVE-2020-{i}") for i in range(1200)])["stdout"], "lab", 7)) == 1200


def test_no_answer_is_not_zero_findings():
    assert pm.rows("", "lab", 7) is None and pm.rows("grype: db missing", "lab", 7) is None
    assert pm.rows(json.dumps({"matches": []}), "lab", 7) is None      # the probe was not flagged: no data for the distro
    assert pm.rows(_grype()["stdout"], "lab", 7) == []


# ── the kernel: thousands of CVEs, several copies installed ─────────────────────────────────────────────
def _k(name, version, src, sv=None, **kw):
    return {"name": name, "version": version, "source": "dpkg", "source_package": src, "source_version": sv or version, **kw}


def _purls(packages, os_name, kernel=""):
    return [c["purl"] for c in json.loads(pm.sbom(packages, os_name, "linux", kernel))["components"][:-1]]      # without the probe


def test_only_the_newest_kernel_itself_is_matched():
    packages = [_k("linux-image-6.8.0-9-generic", "6.8.0-9.9", "linux-signed"),
                _k("linux-image-6.8.0-90-generic", "6.8.0-90.91", "linux-signed"),
                _k("linux-modules-6.8.0-90-generic", "6.8.0-90.91", "linux"), _k("linux-headers-6.8.0-90", "6.8.0-90.91", "linux"),
                _k("linux-libc-dev", "6.8.0-90.91", "linux"), _k("linux-generic", "6.8.0-90.91", "linux-meta"),
                _k("linux-firmware", "20240318", "linux-firmware"), _k("libatm1t64", "1:2.5.1-5.1build1", "linux-atm")]
    assert _purls(packages, "Ubuntu 24.04.1 LTS") == [
        "pkg:deb/ubuntu/linux-firmware@20240318?distro=ubuntu-24.04&upstream=linux-firmware%4020240318",
        "pkg:deb/ubuntu/libatm1t64@1:2.5.1-5.1build1?distro=ubuntu-24.04&upstream=linux-atm%401%3A2.5.1-5.1build1",
        "pkg:deb/ubuntu/linux-image-6.8.0-90-generic@6.8.0-90.91?distro=ubuntu-24.04&upstream=linux"]


@pytest.mark.parametrize("name, src, os_name, upstream", [
    ("linux-image-6.8.0-1021-aws", "linux-signed-aws", "Ubuntu 24.04", "linux-aws"),
    ("linux-image-6.8.0-45-generic", "linux-signed-hwe-6.8", "Ubuntu 22.04", "linux-hwe-6.8"),
    ("linux-image-6.1.0-18-amd64", "linux-signed-amd64", "Debian GNU/Linux 12", "linux")])
def test_a_signed_kernel_is_matched_under_the_name_the_feed_knows(name, src, os_name, upstream):
    assert _purls([_k(name, "6.1.76-1", src, "6.1.76+1")], os_name)[0].endswith(f"&upstream={upstream}")


def test_rpm_kernel_is_matched_once():
    packages = [_k(n, "4.18.0", "kernel", "4.18.0-" + r, release=r) for n in ("kernel", "kernel-core", "kernel-modules", "kernel-devel")
                for r in ("372.9.1.el8", "553.el8_10")] + [_k("python3-perf", "4.18.0", "kernel", release="553.el8_10")]
    assert [p.split("?")[0] for p in _purls(packages, "Rocky Linux 8.6")] == ["pkg:rpm/rocky/kernel-core@4.18.0-553.el8_10"]


def test_a_kernel_cve_with_an_update_comes_before_one_without():
    none, some = _match("CVE-2026-1", "kernel", "kernel", fix=""), _match("CVE-2026-2", "kernel", "kernel")
    none["vulnerability"]["epss"] = [{"epss": 0.9}]
    worse = _match("CVE-2026-3", "kernel", "kernel", sev="High", fix="")
    assert [r["cve_id"] for r in pm.rows(_grype(none, some, worse)["stdout"], "lab", 7)] == ["CVE-2026-3", "CVE-2026-2", "CVE-2026-1"]


UBU = [_k(f"linux-image-6.8.0-{n}-generic", f"6.8.0-{n}.{n}", "linux-signed") for n in (9, 90)]
ORA = [_k(n, v, n, release=r) for n, v, r in (("kernel-core", "4.18.0", "553.el8_10"), ("kernel-uek-core", "5.15.0", "327.el8uek"),
                                               ("kernel-uek-core", "5.15.0", "400.el8uek"))]


@pytest.mark.parametrize("packages, os_name, running, matched, note", [
    (UBU, "Ubuntu 24.04", "6.8.0-9-generic", "@6.8.0-9.9?", "runs Linux kernel 6.8.0-9.9, the newer 6.8.0-90.90 is installed: restart"),
    (UBU, "Ubuntu 24.04", "6.8.0-90-generic", "@6.8.0-90.90?", ""),
    (UBU, "Ubuntu 24.04", "6.6.1-microsoft-standard-WSL2", "@6.8.0-90.90?", "6.6.1-microsoft-standard-WSL2 is not among the installed"),
    (UBU, "Ubuntu 24.04", "", "@6.8.0-90.90?", "only the newest installed Linux kernel (6.8.0-90.90)"),
    (ORA, "Oracle Linux Server 8.10", "4.18.0-553.el8_10.x86_64", "kernel-core@4.18.0-553.el8_10?", ""),      # UEK is another kernel, not its update
    (ORA, "Oracle Linux Server 8.10", "5.15.0-327.el8uek.x86_64", "kernel-uek-core@5.15.0-327.el8uek?", "the newer 5.15.0-400.el8uek is installed"),
    ([_k("kernel-default", "5.14.21", "kernel-default", release="150500.55.7.1")], "SUSE Linux Enterprise Server 15 SP5",
     "5.14.21-150500.55.7-default", "kernel-default@5.14.21-150500.55.7.1?", "")])
def test_the_running_kernel_is_the_one_matched(packages, os_name, running, matched, note):
    purls = _purls(packages, os_name, running)
    assert len(purls) == 1 and matched in purls[0]
    assert (note in pm.kernel_note(packages, running)) if note else pm.kernel_note(packages, running) == ""


def test_both_paths_read_the_running_kernel(host, monkeypatch):
    db, job = host
    asked = []

    def run(lane, argv, **kw):
        asked.append(open(os.path.join(kw["workdir"], "sbom.json"), encoding="utf-8").read())
        return _grype()
    monkeypatch.setattr(pt, "_lane_container_run", run)
    trivy = json.dumps({"Metadata": {"OS": {"Family": "ubuntu", "Name": "22.04"}}, "Results": [{"Class": "os-pkgs", "Packages": [
        {"Name": p["name"], "Version": p["version"], "SrcName": "linux-signed", "SrcVersion": p["version"]} for p in UBU]}]})
    pt._agent_pkg_cve_findings(db, job, {"os_family": "linux", "packages": UBU, "kernel": "6.8.0-9-generic"})
    pt._with_pkg_matcher(db, job, [], trivy + "\nAVA-KERNEL 6.8.0-9-generic\n")
    db.get(ITAsset, 7).platform_properties = {"identity": {"status": "discovered", "data": {"kernel": "6.8.0-9-generic"}}}
    pt._with_pkg_matcher(db, job, [], trivy)
    assert "6.8.0-9.9" in asked[0] and asked[0] == asked[1] == asked[2]


OLD_OK = {"os_family": "linux", "packages": [{**SSL, "name": "openssl-libs", "release": "5.el9", "source": "rpm"}]}


@pytest.mark.parametrize("answer, packages, os_name, status", [
    ("none left", OLD_OK["packages"], "Oracle Linux Server 9.4", "auto_closed_fixed"),
    ("no data", OLD_OK["packages"], "Oracle Linux Server 9.4", "open"),            # the probe was not flagged
    ("no answer", OLD_OK["packages"], "Oracle Linux Server 9.4", "open"),
    ("none left", [{"name": "openssl-libs", "version": "3.0.2"}], "Oracle Linux Server 9.4", "open"),      # an older agent's short list
    ("none left", OLD_OK["packages"], "Alpine Linux 3.19", "open")])
@pytest.mark.parametrize("path", ["agent", "agentless"])
def test_a_fully_patched_host_closes_its_old_findings(host, monkeypatch, path, answer, packages, os_name, status):
    db, job = host
    db.add(Vulnerability(id=5, tenant_id=1, vuln_id="AIPT-LINUX-7-pkg-CVE-2024-1", title="old", cve_id="CVE-2024-1", status="open",
                         source=pm.SOURCE, severity="high"))
    db.add(pt.VulnerabilityAssetLink(asset_id=7, vulnerability_id=5))
    db.get(ITAsset, 7).os_version = os_name
    db.get(ITAsset, 7).detected_software_json = packages
    db.commit(); _age(db)
    start = datetime.utcnow()
    run = {"none left": _grype() if "Alpine" not in os_name else {"stdout": json.dumps({"matches": []})},
           "no data": {"stdout": json.dumps({"matches": []})}, "no answer": {"stdout": "", "error": "killed"}}[answer]
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: run)
    if path == "agent":
        pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": packages})
    else:
        pt._with_pkg_matcher(db, job, [], "")
        pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None)
    db.expire_all()
    assert db.get(Vulnerability, 5).status == status


def test_a_cve_the_kernel_shares_with_another_package_is_never_left_out():
    many = [_match(f"CVE-2026-{i}", "kernel-core", "kernel", sev="High") for i in range(1000, 1600)]
    shared = [_match("CVE-2022-3606", n, n2, sev="Low") for n, n2 in (("kernel-core", "kernel"), ("libbpf", "libbpf"))]
    kept, left_out = pm.top(pm.rows(_grype(*many, *shared)["stdout"], "lab", 7))
    assert len(left_out) == 100 and kept[-1]["cve_id"] == "CVE-2022-3606" and kept[-1]["affected_component"] == "libbpf"


def test_epoch_zero_reads_the_same_as_no_epoch():
    p = {"name": "perl-IO", "version": "1.38", "release": "423.el8", "source_package": "perl"}
    assert _purl({**p, "epoch": "0"}, "Rocky Linux 8.6") == _purl(p, "Rocky Linux 8.6")


def test_several_kernels_are_named_on_the_scan():
    two = [_k(f"linux-image-6.8.0-{n}-generic", f"6.8.0-{n}.{n}", "linux-signed") for n in (9, 90)]
    assert "(6.8.0-90.90)" in pm.kernel_note(two) and pm.kernel_note(two[:1]) == "" and pm.kernel_note([None, {}]) == ""


def test_trivy_lists_the_packages_when_its_cve_check_dies():
    first, second = lst._trivy_creds_argv("10.0.0.5")[2].split("|| trivy ")
    assert "--scanners vuln" in first and "--ignore-policy" in first and "--scanners license" in second


@pytest.mark.parametrize("os_id, known", [("ubuntu", True), ('"rocky"', True), ('"ol"', True), ('"opensuse-leap"', False), ("alpine", False)])
def test_trivy_keeps_the_kernel_on_a_distro_the_matcher_does_not_know(os_id, known):
    rx = re.search(r'grep -qsE "([^"]+)"', lst._trivy_creds_argv("10.0.0.5")[2]).group(1)
    assert bool(re.search(rx, f"NAME=x\nID={os_id}\nVERSION_ID=1", re.M)) is known


def test_no_kernel_installed_means_no_kernel_cves():
    assert _purls([_k("linux-libc-dev", "6.8.0-90.91", "linux")], "Ubuntu 24.04") == []


def test_the_worst_kernel_cves_are_stored_and_the_rest_stay_open(host, monkeypatch):
    db, job = host
    low = [_match(f"CVE-2026-{i}", "linux-image-6.8.0-90-generic", "linux", sev="Low") for i in range(1000, 1600)]
    db.add(Vulnerability(id=5, tenant_id=1, vuln_id="AIPT-LINUX-7-pkg-CVE-2026-1599", title="old", cve_id="CVE-2026-1599",
                         status="open", source=pm.SOURCE, severity="low"))
    db.add(pt.VulnerabilityAssetLink(asset_id=7, vulnerability_id=5)); db.commit()
    _age(db)
    known = _match("CVE-2026-9999", "linux-image-6.8.0-90-generic", "linux", sev="Low")
    known["vulnerability"]["knownExploited"] = [{"cve": "CVE-2026-9999"}]
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(*low, known, _match("CVE-2026-1")))
    pt._scan_watch_start()
    try:
        pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
        note = pt._scan_gap_verdict(1)[1]
    finally:
        pt._scan_watch_stop()
    stored = {v.cve_id: v.status for v in db.query(Vulnerability)}
    assert len(stored) == pm.KERNEL_MAX + 2 and {"CVE-2026-9999", "CVE-2026-1"} <= set(stored)   # + the package CVE + the old one
    assert stored["CVE-2026-1599"] == "open"
    assert "worst 500 of 601 CVEs are listed; 101 of the others have an update available" in note


def test_a_matcher_that_gives_no_answer_is_said_on_the_job(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: {"stdout": "", "error": "timed out"})
    pt._scan_watch_start()
    try:
        assert pt._agent_pkg_cve_findings(db, job, {"os_family": "linux", "packages": [SSL]}) == 0
        assert "could not be fully checked" in pt._scan_gap_verdict(0)[1]
    finally:
        pt._scan_watch_stop()


# ── both scan paths ─────────────────────────────────────────────────────────────────────────────────────

def _snap(db):
    return sorted((v.cve_id, v.title, v.severity, v.affected_component, v.source, v.evidence)
                  for v in db.query(Vulnerability).filter(Vulnerability.cve_id.isnot(None)))


def test_agent_and_agentless_give_the_same_findings(host, monkeypatch):
    db, job = host
    asked = []

    def run(lane, argv, **kw):
        asked.append(open(os.path.join(kw["workdir"], "sbom.json"), encoding="utf-8").read())
        return _grype(_match("CVE-2023-1"), _match("CVE-2023-2", sev="High"))
    monkeypatch.setattr(pt, "_lane_container_run", run)
    pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
    agent = _snap(db)
    db.query(pt.VulnerabilityAssetLink).delete(); db.query(Vulnerability).delete(); db.commit()
    trivy = lst._parse_trivy(TRIVY, "lab", 7, "")
    other = {"vid": "N-1", "source_slug": "nmap", "title": "Open port 22", "fields": {"title": "Open port 22"}}
    out = pt._with_pkg_matcher(db, job, [other] + trivy, TRIVY)
    assert out[0] is other and not [r for r in out if r["source_slug"] == "trivy"]
    pt._write_rows(db, 1, 7, pt._dedup_findings(out[1:]))
    assert _snap(db) == agent and len(agent) == 2
    assert asked[0] == asked[1]


def test_agentless_keeps_trivy_when_the_matcher_cannot_run(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: {"stdout": "", "error": "image not built"})
    trivy = lst._parse_trivy(TRIVY, "lab", 7, "")
    assert pt._with_pkg_matcher(db, job, trivy, TRIVY) == trivy


def test_a_key_login_host_is_matched_from_its_stored_package_list(host, monkeypatch):
    db, job = host
    db.get(ITAsset, 7).detected_software_json = [SSL, {"name": "Firefox", "version": "1", "source": "registry"}]
    db.commit()
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    assert [r["cve_id"] for r in pt._with_pkg_matcher(db, job, [], None)] == ["CVE-2023-1"]


def test_a_distro_the_matcher_does_not_know_keeps_trivys_findings(host, monkeypatch):
    """Alpine: trivy knows it, the matcher answers "no matches". No finding may vanish or be called fixed."""
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-0001"), _match("CVE-2023-9")))
    pt._write_rows(db, 1, 7, pt._with_pkg_matcher(db, job, [], TRIVY))
    _age(db)
    start = datetime.utcnow()
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: {"stdout": json.dumps({"matches": []})})
    kept = pt._with_pkg_matcher(db, job, lst._parse_trivy(TRIVY, "lab", 7, ""), TRIVY)
    pt._write_rows(db, 1, 7, kept)
    pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None)
    assert {(v.cve_id, v.status) for v in db.query(Vulnerability)} == {("CVE-2023-0001", "open"), ("CVE-2023-9", "open")}


@pytest.mark.parametrize("os_name, status", [("ubuntu 22.04", "open"), ("alpine 3.19", "auto_closed_fixed")])
def test_a_scan_that_did_not_check_the_kernel_does_not_call_it_fixed(host, monkeypatch, os_name, status):
    """trivy leaves the kernel to the matcher on a distro it knows; the matcher gave no answer. On other distros trivy
    checks the kernel itself, so what it no longer reports is fixed."""
    db, job = host
    fam, ver = os_name.split()
    trivy = json.dumps({**json.loads(TRIVY), "Metadata": {"OS": {"Family": fam, "Name": ver}}})
    old = lst._lrow(7, "lab", "trivy", "old kernel", "high", component="linux-image-5.15.0-25-generic", cve="CVE-2022-1", key="CVE-2022-1:k")
    gone = lst._lrow(7, "lab", "trivy", "old curl", "high", component="curl", cve="CVE-2022-2", key="CVE-2022-2:curl")
    pt._write_rows(db, 1, 7, [old, gone])
    _age(db)
    start = datetime.utcnow()
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: {"stdout": "", "error": "timeout"})
    pt._write_rows(db, 1, 7, pt._with_pkg_matcher(db, job, lst._parse_trivy(trivy, "lab", 7, ""), trivy))
    pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None)
    db.expire_all()
    by = {v.cve_id: v.status for v in db.query(Vulnerability)}
    assert by["CVE-2022-1"] == status and by["CVE-2022-2"] == "auto_closed_fixed"


def test_severity_is_the_cvss_rating_when_there_is_one():
    m = _match("CVE-2023-1", sev="Low")
    m["vulnerability"]["cvss"] = [{"version": "3.1", "vector": "CVSS:3.1/AV:N", "metrics": {"baseScore": 9.8}}]
    f = pm.rows(_grype(m)["stdout"], "lab", 7)[0]["fields"]
    assert (f["severity"], f["cvss_score"]) == ("critical", 9.8)


def test_package_findings_have_a_category():
    for src in (pm.SOURCE, "ai-pentest:nmap+packages"):
        assert pt._finding_category({"source": src, "title": "CVE-2023-1 in openssl"}) == "Host / Service CVE"


@pytest.mark.parametrize("vid,source", [("AIPT-LINUX-7-trivy-abc", "ai-pentest:trivy"), ("AIPT-REPO-7-grype-abc", "agent:recon")])
def test_findings_from_before_keep_their_row_and_fixed_ones_close(host, monkeypatch, vid, source):
    db, job = host
    pt._write_rows(db, 1, 7, [{"vid": v, "fields": {"title": c, "cve_id": c, "severity": "low", "source": source, "status": "open"}}
                              for v, c in ((vid, "CVE-2023-1"), (vid + "2", "CVE-2019-9"))])
    _age(db)
    start = datetime.utcnow()
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    if source == "agent:recon":
        pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
    else:
        pt._write_rows(db, 1, 7, pt._with_pkg_matcher(db, job, [], TRIVY))
        pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None)
    assert {(v.vuln_id, v.cve_id, v.status) for v in db.query(Vulnerability)} == {
        (vid, "CVE-2023-1", "open"), (vid + "2", "CVE-2019-9", "auto_closed_fixed")}


def _scan_then(db, job, monkeypatch, rows, run):
    """Findings on file from an earlier scan, then one new scan."""
    pt._write_rows(db, 1, 7, rows)
    _age(db)
    run()
    return {(v.vuln_id, v.cve_id, v.status) for v in db.query(Vulnerability)}


def _old(vid, cve, source, **kw):
    return {"vid": vid, "fields": {"title": cve, "cve_id": cve, "severity": "low", "source": source, "status": "open", **kw}}


@pytest.mark.parametrize("source", ["ai-pentest:trivy", pm.SOURCE])
def test_an_older_agents_short_answer_never_closes_the_full_scans_findings(host, monkeypatch, source):
    """Agent 1.5.2 sends no source names, so most packages cannot be matched: not reported is not fixed."""
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    old = [_old("AIPT-LINUX-7-trivy-a", "CVE-2023-1", source), _old("AIPT-LINUX-7-trivy-b", "CVE-2023-2", source)]
    recon = {"os_family": "linux", "packages": [{"name": "libssl3", "version": "3.0.2-0ubuntu1.10", "source": "dpkg"}]}
    assert _scan_then(db, job, monkeypatch, old, lambda: pt._ingest_agent_recon(db, job, recon)) == {
        ("AIPT-LINUX-7-trivy-a", "CVE-2023-1", "open"), ("AIPT-LINUX-7-trivy-b", "CVE-2023-2", "open")}


def test_a_second_finding_of_a_cve_that_is_still_there_is_not_called_fixed(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    old = [_old("AIPT-LINUX-7-trivy-a", "CVE-2023-1", "ai-pentest:trivy"), _old("AIPT-REPO-7-grype-b", "CVE-2023-1", "agent:recon"),
           _old("AIPT-REPO-7-grype-c", "CVE-2019-9", "agent:recon")]
    got = _scan_then(db, job, monkeypatch, old, lambda: pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]}))
    assert {(v, s) for v, _, s in got} == {("AIPT-LINUX-7-trivy-a", "open"), ("AIPT-REPO-7-grype-b", "open"),
                                          ("AIPT-REPO-7-grype-c", "auto_closed_fixed")}


@pytest.mark.parametrize("status,after", [("risk_accepted", "risk_accepted"), ("false_positive", "false_positive"),
                                          ("in_progress", "in_progress"), ("auto_closed_fixed", "open")])
def test_a_rescan_keeps_the_decision_on_a_finding(host, monkeypatch, status, after):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    old = [_old("AIPT-LINUX-7-trivy-a", "CVE-2023-1", "ai-pentest:trivy")]
    old[0]["fields"]["status"] = status
    run = lambda: pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
    assert _scan_then(db, job, monkeypatch, old, run) == {("AIPT-LINUX-7-trivy-a", "CVE-2023-1", after)}


def test_an_unknown_distro_is_left_to_trivy(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-77")))
    alpine = TRIVY.replace('"ubuntu", "Name": "22.04"', '"alpine", "Name": "3.18.4"')
    trivy = lst._parse_trivy(alpine, "lab", 7, "")
    assert "alpine" in alpine and [r["cve_id"] for r in pt._with_pkg_matcher(db, job, trivy, alpine)] == ["CVE-2023-0001"]


def test_odd_rows_in_the_agents_list_do_not_stop_the_scan():
    assert len(_purls(["x", None, 3, ["y"], SSL], "Ubuntu 22.04")) == 1


def test_a_package_update_that_keeps_the_cve_keeps_the_finding(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(_match("CVE-2023-1")))
    pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
    newer = _match("CVE-2023-1"); newer["artifact"]["version"] = "3.0.2-0ubuntu1.11"
    monkeypatch.setattr(pt, "_lane_container_run", lambda *a, **k: _grype(newer))
    pt._ingest_agent_recon(db, job, {"os_family": "linux", "packages": [SSL]})
    v = db.query(Vulnerability).one()
    assert v.status == "open" and "1.11" in v.title


# ── the software list ───────────────────────────────────────────────────────────────────────────────────

def test_linux_probe_rows_carry_the_agents_fields():
    out = ("===DPKG===\nlibssl3\t3.0.2-0ubuntu1.10\tUbuntu Developers\tinstalled\topenssl\t3.0.2-0ubuntu1.10\n"
           "old\t1\tX\tconfig-files\told\t1\n===RPM===\n"
           "openssl-libs\t1.1.1k\tOracle America\t1700000000\t5.el8\t1\topenssl-1.1.1k-5.el8.src.rpm\t(none)\n"
           "gone\t1\t(none)\t1700000000\t2\t(none)\t(none)\n===LISTEN===\n")
    rows = {r["name"]: r for r in inv._parse_linux(out)}
    assert set(rows) == {"libssl3", "openssl-libs", "gone"}
    assert rows["libssl3"] == {"name": "libssl3", "version": "3.0.2-0ubuntu1.10", "publisher": "Ubuntu Developers",
                               "source": "dpkg", "scope": "package", "source_package": "openssl",
                               "source_version": "3.0.2-0ubuntu1.10"}
    assert rows["openssl-libs"] == {"name": "openssl-libs", "version": "1.1.1k", "publisher": "Oracle America",
                                    "install_date": "2023-11-14", "source": "rpm", "scope": "package", "release": "5.el8",
                                    "epoch": "1", "source_package": "openssl", "source_version": "1.1.1k-5.el8"}
    assert rows["gone"] == {"name": "gone", "version": "1", "install_date": "2023-11-14", "source": "rpm",
                            "scope": "package", "release": "2"}


def test_windows_agentless_keeps_every_program_the_agent_keeps(monkeypatch):
    monkeypatch.setattr(sn, "benchmark_for_software_key", lambda db, key: None)
    raw = [{"name": "Microsoft Visual C++ 2015 Redistributable (x64)", "version": "14.0", "source": "registry", "scope": "machine"},
           {"name": "Microsoft .NET Runtime - 8.0.1 (x64)", "version": "8.0.1", "source": "registry", "scope": "machine"},
           {"name": "Python 3.12 Documentation", "version": "3.12", "source": "registry", "scope": "per-user"},
           {"name": "Git", "version": "2.45", "source": "registry", "scope": "machine"},
           {"name": "Git", "version": "2.46", "source": "registry", "scope": "per-user"},
           {"name": "Git", "version": "2.46", "source": "registry", "scope": "machine"}]
    agentless = sn.enrich_inventory(None, raw)
    agent = sn.annotate_agent_inventory(None, raw[:5], None)
    key = lambda rows: [(r["name"], r["version"], r["software_key"], r["scope"]) for r in rows]
    assert key(agentless) == key(agent)


def test_two_kernels_of_one_version_are_both_kept(monkeypatch):
    monkeypatch.setattr(sn, "benchmark_for_software_key", lambda db, key: None)
    raw = [{"name": "kernel", "version": "5.14.0", "release": r, "source": "rpm"} for r in ("284.el9", "362.el9")]
    assert [r["release"] for r in sn.enrich_inventory(None, raw)] == ["284.el9", "362.el9"]


def test_windows_probe_reads_every_loaded_user_like_the_agent():
    assert "HKEY_USERS" in inv._WIN_PROBE_PS and "HKCU:" not in inv._WIN_PROBE_PS


# ── MAC address and AI results ──────────────────────────────────────────────────────────────────────────

def _cols(network):
    a = ITAsset(name="h", ip_address="10.0.0.5")
    ar._fill_agent_columns(a, {"network": network}, {})
    return a.primary_mac, a.known_ips


def test_agent_mac_without_iproute2():
    assert _cols({"macs": ["02:42:AC:11:00:02"]}) == ("02:42:ac:11:00:02", ["10.0.0.5"])
    assert _cols({"macs": ["02:42:ac:11:00:02", "02:42:ac:11:00:03"]})[0] is None      # which one is not known
    assert _cols({"macs": ["aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02"], "primary_mac": "aa:aa:aa:aa:aa:02"})[0] == "aa:aa:aa:aa:aa:02"


def test_ai_items_without_a_port_list_keep_the_ports_known_before(host):
    db, _ = host
    a = db.get(ITAsset, 7)
    ollama = {"key": "ollama", "name": "Ollama", "running": True, "listen": [{"port": 11434, "bind": "0.0.0.0"}]}
    ingest_ai_items(db, a, [ollama], "agent")
    ingest_ai_items(db, a, [{**ollama, "listen": []}, {"key": "lmstudio", "name": "LM Studio"}], "agent", listen_read=False)
    items = {i["key"]: i for i in a.platform_properties["ai_items"]}
    assert [x["port"] for x in items["ollama"]["listen"]] == [11434] and items["ollama"]["exposed"]
    assert items["lmstudio"]["listen"] == []
    ingest_ai_items(db, a, [{**ollama, "listen": []}], "agent")
    assert next(i for i in a.platform_properties["ai_items"] if i["key"] == "ollama")["listen"] == []


# ── trivy could not check the host ──────────────────────────────────────────────────────────────────────

LIST_ONLY = json.dumps({"Metadata": {"OS": {"Family": "ubuntu", "Name": "22.04"}}, "Results": [
    {k: v for k, v in r.items() if k != "Vulnerabilities"} for r in json.loads(TRIVY)["Results"]]})


@pytest.mark.parametrize("trivy_answer", [{"stdout": "", "error": "container exited non-zero with no output"},
                                          {"stdout": LIST_ONLY, "error": None}], ids=["no login", "packages listed only"])
@pytest.mark.parametrize("matcher_answers", [True, False])
def test_a_failed_trivy_is_only_a_gap_when_the_matcher_failed_too(host, monkeypatch, trivy_answer, matcher_answers):
    db, job = host
    db.get(ITAsset, 7).detected_software_json = [SSL]
    db.commit()
    old = [lst._lrow(7, "lab", "trivy", "old", "high", component=c, cve=cve, key=cve)
           for c, cve in (("curl", "CVE-2022-2"), ("linux-image-5.15.0-25-generic", "CVE-2022-1"))]
    pt._write_rows(db, 1, 7, old)
    _age(db)

    def run(lane, argv, **kw):
        if argv[0] == "grype":
            return _grype(_match("CVE-2023-1")) if matcher_answers else {"stdout": "", "error": "timed out at its 300s cap"}
        return trivy_answer if "trivy" in " ".join(argv) else {"stdout": "", "error": None}
    monkeypatch.setattr(pt, "_lane_container_run", run)
    start, out = datetime.utcnow(), {}
    pt._scan_watch_start()
    rows = pt._lane_scan_arsenal_rows("internal", "linux", "lab", 7, "http://lab", creds_available=True,
                                      cred={"username": "u", "private_key": "k"}, sink=out)
    pt._write_rows(db, 1, 7, pt._with_pkg_matcher(db, job, rows, out.get("trivy")))
    notes, skip = pt._scan_tool_watch.partial, pt._scan_tool_watch.incomplete
    pt._scan_watch_stop()
    pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=Vulnerability.source.notin_(skip or ()))
    states = {v.cve_id: v.status for v in db.query(Vulnerability) if v.cve_id}
    if matcher_answers:       # it checked the same packages: what it no longer reports is fixed
        assert not notes and states == {"CVE-2023-1": "open", "CVE-2022-1": "auto_closed_fixed", "CVE-2022-2": "auto_closed_fixed"}
    else:
        assert notes == {"installed packages could not be fully checked for CVEs"}
        assert states == {"CVE-2022-1": "open", "CVE-2022-2": "open"}
