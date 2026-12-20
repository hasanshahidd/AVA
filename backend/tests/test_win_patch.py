"""Missing Windows updates are judged by the exact build, the same for the agent and the agentless scan, and a check
that could not be done is never shown as clean and never closes a finding. Hosts here are made up."""
import gzip
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("SESSION_SECRET", "test-win-patch")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc.models import Base, ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.compliance_plugins.services import agentless_inventory as inv
from grc.modules.pentest import service as pt
from grc.modules.pentest import win_patch as wp
from grc.modules.pentest import win_scan_tools as wst

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_windows_patch_data as builder  # noqa: E402

TODAY = date(2026, 12, 20)


def _table(**products):
    cves = {c: [f"Windows flaw {c[-4:]}", int(c.endswith("0009"))] for p in products.values() for c in p["cves"]}
    return {"built": "2026-12-20", "newest_release": "2026-12", "products": products, "cves": cves}


def _product(cves, last="2026-12", hot=()):
    return {"last": last, "hotpatch_kbs": list(hot), "cves": cves}


# [fixed revision, KB, hotpatch revision, severity]; 26100 and 17763 exist as client AND server, as in real life
DATA = _table(
    C26300=_product({"CVE-2026-0001": [9974, "5000001", 9911, "Important"],
                     "CVE-2026-0002": [10251, "5000002", 10187, "Critical"],
                     "CVE-2026-0009": [10251, "5000002", None, "Moderate"]}, hot=["5000099"]),
    C26100=_product({"CVE-2026-0002": [10251, "5000002", None, "Critical"]}),
    S26100=_product({"CVE-2026-0002": [34034, "5000003", None, "Critical"]}),
    C17763=_product({"CVE-2026-0002": [9625, "5000004", None, "Critical"]}),
    S17763=_product({"CVE-2026-0002": [9625, "5000004", None, "Critical"],
                     "CVE-2026-0003": [9487, "5000005", None, "Important"]}),
    C19045=_product({"CVE-2025-0001": [6456, "5000006", None, "Important"],
                     "CVE-2026-0002": [7943, "5000007", None, "Critical"]}),
    # serviced by Monthly Rollups: third value = the other updates that fix the CVE
    S9600={"last": "2026-12", "hotpatch_kbs": [], "rollups": {"5030001": 20100, "5030002": 20200, "5030003": 20300},
           "cves": {"CVE-2023-0001": [20100, "5030001", ["5039001"], "Important"],
                    "CVE-2023-0002": [20200, "5030002", ["5039002"], "Important"],
                    "CVE-2023-0003": [20300, "5030003", ["5039003"], "Critical"]}},
    C22000=_product({"CVE-2023-0001": [2538, "5000008", None, "Important"]}, last="2023-10"),
)


def _win(build, edition="Windows 11 Pro", kbs=()):
    return {"os_build": build, "os_edition": edition, "hotfixes": list(kbs)}


def _judge(*a, today=TODAY, **k):
    return wp.judge(_win(*a, **k), data=DATA, today=today)


def _missing(*a, **k):
    v = _judge(*a, **k)
    assert v["checked"], v["reason"]
    return [m["cve"] for m in v["missing"]]


# ── the judgement ──────────────────────────────────────────────────────────

def test_an_updated_host_misses_nothing_and_an_old_one_is_still_reported():
    assert _missing("26300.10251") == []
    assert _missing("26300.9974") == ["CVE-2026-0009", "CVE-2026-0002"]          # exploited first, then critical
    assert _missing("26300.9000") == ["CVE-2026-0009", "CVE-2026-0002", "CVE-2026-0001"]


def test_client_and_server_of_the_same_build_are_judged_apart():
    assert _missing("26100.10251", "Windows 11 Enterprise LTSC") == []
    assert _missing("26100.10251", "Windows Server 2025 Standard") == ["CVE-2026-0002"]
    assert _missing("26100.34034", "Windows Server 2025 Standard") == []
    assert _missing("17763.9000", "Windows 10 Enterprise LTSC 2019") == ["CVE-2026-0002"]
    assert _missing("17763.9000", "Windows Server 2019 Datacenter") == ["CVE-2026-0002", "CVE-2026-0003"]


def test_windows_10_without_extended_updates_is_reported_and_says_why():
    v = _judge("19045.6456", "Windows 10 Pro")
    assert [m["cve"] for m in v["missing"]] == ["CVE-2026-0002"]
    assert any("Extended Security Updates" in n for n in v["notes"])
    assert _missing("19045.7943", "Windows 10 Pro") == []


def test_a_hotpatched_host_counts_only_when_its_hotpatch_is_installed():
    assert _missing("26300.10187", kbs=["KB5000099"]) == ["CVE-2026-0009"]
    assert _missing("26300.10187") == ["CVE-2026-0009", "CVE-2026-0002"]


@pytest.mark.parametrize("build,edition,said", [
    ("26400.1", "Windows 11 Pro", "does not know"), ("26300", "Windows 11 Pro", "only the major build"),
    ("26300.", "Windows 11 Pro", "only the major build"), ("", "Windows 11 Pro", "build could not be read"),
    ("26100.10251", "", "edition could not be read")])
def test_what_cannot_be_judged_says_so(build, edition, said):
    v = _judge(build, edition)
    assert not v["checked"] and said in v["reason"] and v["missing"] == []
    row = wp.finding_rows(v, _win(build, edition), "pc", 7, data=DATA)
    assert len(row) == 1 and row[0]["title"].startswith("Windows updates could not be checked")


def test_no_patch_data_is_could_not_check(monkeypatch, tmp_path):
    monkeypatch.setenv("AVA_WIN_PATCH_DATA", str(tmp_path / "absent.json.gz"))
    assert not wp.judge(_win("26300.10251"))["checked"]
    (tmp_path / "bad.json.gz").write_bytes(b"not gzip")
    monkeypatch.setenv("AVA_WIN_PATCH_DATA", str(tmp_path / "bad.json.gz"))
    assert not wp.judge(_win("26300.10251"))["checked"]


def test_limits_are_said_and_the_known_cves_still_judged():
    newer = _judge("26300.10300")
    assert newer["checked"] and any("newer than the patch data" in n for n in newer["notes"])
    assert "limited" in wp.finding_rows(newer, _win("26300.10300"), "pc", 7, data=DATA)[0]["title"]
    stale = _judge("26300.9974", today=TODAY + timedelta(days=60))
    assert stale["missing"] and any("needs a refresh" in n for n in stale["notes"])
    assert any("out of support" in n for n in _judge("22000.2538")["notes"])
    assert _judge("26300.9000")["older_than_data"] and not _judge("26300.9974")["older_than_data"]
    assert _judge("26300.10251")["notes"] == []


def test_the_cut_list_is_counted_and_keeps_every_exploited_cve():
    many = {f"CVE-2026-{i}": [100, "5000001", None, "Critical"] for i in range(10000, 11000)}
    data = _table(C26300=_product(many))
    for i, c in enumerate(many):
        data["cves"][c][1] = int(i < 450)
    v = wp.judge(_win("26300.1"), data=data, today=TODAY)
    rows = wp.finding_rows(v, _win("26300.1"), "pc", 7, data=data)
    assert len(v["missing"]) == 1000 and len(rows) == 451
    assert "showing 450 of 1000" in rows[0]["title"]
    for c in many:
        data["cves"][c][1] = 0
    v = wp.judge(_win("26300.1"), data=data, today=TODAY)
    assert "showing 400 of 1000" in wp.finding_rows(v, _win("26300.1"), "pc", 7, data=data)[0]["title"]


# ── reading the host ───────────────────────────────────────────────────────

SYSTEMINFO = """
Microsoft Windows [Version 10.0.26300.9974]

Host Name:                     LAB-PC
OS Name:                       Microsoft Windows 11 Pro
OS Version:                    10.0.26300 N/A Build 26300
BIOS Version:                  Example Ver. 01.25.00, 13/06/2026
Hotfix(s):                     2 Hotfix(s) Installed.
                               [01]: KB5000001
                               [02]: KB5137299
"""


def test_systeminfo_gives_the_same_state_as_the_agent():
    assert wp.parse_systeminfo(SYSTEMINFO) == _win("26300.9974", kbs=["KB5000001", "KB5137299"])
    french = SYSTEMINFO.replace("OS Name:   ", "Nom du système d’exploitation:").replace("[Version", "[version")
    assert wp.parse_systeminfo(french)["os_edition"] == "Windows 11 Pro"
    assert wp.parse_systeminfo(SYSTEMINFO.replace("[Version 10.0.26300.9974]", ""))["os_build"] == "26300"
    assert wp.parse_systeminfo("[-] LAB\\user STATUS_LOGON_FAILURE") is None


def test_the_inventory_reads_the_revision_and_can_read_only_what_the_check_needs():
    assert "CurrentVersion' -ErrorAction SilentlyContinue).UBR" in inv._WIN_DEEP_PS
    script = "\n".join(inv._win_deep_batches(only=("os", "windows_update")))
    assert script.count("= S {") == 2 and "$out.os = S {" in script and "$out.windows_update = S {" in script
    assert all(len(b) <= 2400 for b in inv._win_deep_batches(only=("os", "windows_update")))


def _sections(build="26300", ubr="9974", edition="Microsoft Windows 11 Pro", kbs=("KB5000001",)):
    return {"os": {"status": "discovered", "data": {"build": build, "ubr": ubr, "edition": edition}},
            "windows_update": {"status": "discovered", "data": {"installed_hotfixes": [{"id": k} for k in kbs]}}}


# ── both scan paths, against a database ────────────────────────────────────

@pytest.fixture
def host(monkeypatch, tmp_path):
    f = tmp_path / "t.json.gz"
    f.write_bytes(gzip.compress(json.dumps({**DATA, "built": date.today().isoformat()}).encode()))
    monkeypatch.setenv("AVA_WIN_PATCH_DATA", str(f))
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Tenant(id=1, name="T", slug="t"))
    db.add(ITAsset(id=7, tenant_id=1, name="lab", asset_type="server", host_name="lab", os_family="windows"))
    db.commit()
    monkeypatch.setattr(pt, "_software_cve_findings", lambda *a: 0)
    monkeypatch.setattr(pt, "_agent_pkg_cve_findings", lambda *a: 0)
    monkeypatch.setattr(pt, "_drop_nonexistent_cve_rows", lambda rows: rows)
    yield db, SimpleNamespace(id=1, asset_id=7, tenant_id=1, target="lab", credentialed=True)
    db.close()


def _recon(win):
    return {"os_family": "windows", "windows": win, "open_ports": []}


def _later(db):
    """Make everything saved so far look like an earlier scan."""
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.commit()


def _state(db):
    db.expire_all()
    return {v.cve_id: v.status for v in db.query(Vulnerability).filter(Vulnerability.cve_id.isnot(None))}


def _status_title(db):
    db.expire_all()
    (v,) = [v for v in db.query(Vulnerability) if v.title.startswith("Windows updates")]
    return v.title


def _agentless(db, job, monkeypatch, live=None, arsenal=(), saved=None):
    db.get(ITAsset, 7).platform_properties = saved or {}
    db.commit()
    monkeypatch.setattr(pt, "_read_windows_live", lambda *a: live or {})
    start, still = datetime.utcnow(), set()
    rows = pt._agentless_patch_rows(db, job, list(arsenal), None, still)
    pt._write_rows(db, 1, 7, pt._dedup_findings(rows))
    pt._close_fixed_agent_findings(db, 1, 7, start, _src_filter=None, _still_there=still)
    return rows


def test_agent_and_agentless_give_the_same_rows(host, monkeypatch):
    db, job = host
    kept = []
    monkeypatch.setattr(pt, "_write_rows", lambda db_, t, a, rows: kept.append(rows) or len(rows))
    win = _win("26300.9974", "Windows 10 Pro", kbs=["KB5000001"])       # what the registry says on Windows 11
    pt._agent_wesng_findings(db, job, _recon(win), set())
    monkeypatch.setattr(pt, "_read_windows_live", lambda *a: _sections(edition="Microsoft Windows 11 Pro"))
    rows = pt._agentless_patch_rows(db, job, [], None, set())
    assert {r["fields"]["source"] for r in kept[0]} == {"agent:patches"}
    key = lambda rs: [(r["vid"], r["title"], r["cve_id"], r["fields"]["severity"], r["fields"]["evidence"]) for r in rs]
    assert key(kept[0]) == key(rows) and len(rows) == 3
    assert "Windows 11 Pro build 26300.9974" in rows[0]["fields"]["evidence"]
    assert {pt._finding_category(r) for r in kept[0] + rows} == {"Host / Service CVE"}


def test_updating_the_host_closes_its_findings(host):
    db, job = host
    pt._ingest_agent_recon(db, job, _recon(_win("26300.9974")))
    assert _state(db) == {"CVE-2026-0002": "open", "CVE-2026-0009": "open"}
    _later(db)
    pt._ingest_agent_recon(db, job, _recon(_win("26300.10251")))
    assert set(_state(db).values()) == {"auto_closed_fixed"}
    assert _status_title(db) == "Windows updates: up to date"


@pytest.mark.parametrize("win", [None, _win("26400.1"), _win("26300"), _win("26300.9974", edition="")])
def test_a_failed_check_closes_nothing_on_an_agent_host(host, win):
    db, job = host
    pt._ingest_agent_recon(db, job, _recon(_win("26300.9974")))
    _later(db)
    pt._ingest_agent_recon(db, job, _recon(win))
    assert set(_state(db).values()) == {"open"}
    assert _status_title(db).startswith("Windows updates could not be checked")


def _old(db, vid, source, cve=None, evidence="x"):
    v = Vulnerability(tenant_id=1, vuln_id=vid, title=vid, cve_id=cve, severity="high", status="open", source=source,
                      evidence=evidence, last_seen=datetime.utcnow() - timedelta(days=1))
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=7))
    db.commit()


def _status(db, vid):
    db.expire_all()
    return db.query(Vulnerability).filter_by(vuln_id=vid).one().status


@pytest.mark.parametrize("old_source", ["agent:recon", "ai-pentest:wesng"])
@pytest.mark.parametrize("path", ["agent", "agentless"])
def test_nothing_missing_closes_the_old_patch_findings_and_only_those(host, monkeypatch, path, old_source):
    """A fully updated host writes no CVE row at all: the "up to date" row alone says the check ran. Rows saved by an
    older release or by the other scan path close too; another check's finding with the old source name stays."""
    db, job = host
    _old(db, "AIPT-WIN-7-wesng-old", old_source, "CVE-2020-9999")
    _old(db, "AIPT-WINRECON-7-smbv1", "agent:recon")
    _old(db, "AIPT-WIN-7-nxc-x", "ai-pentest:nxc")
    if path == "agent":
        start, still = datetime.utcnow(), set()
        pt._agent_wesng_findings(db, job, _recon(_win("26300.10251")), still)
        pt._close_fixed_agent_findings(db, 1, 7, start, _still_there=still)
    else:
        _agentless(db, job, monkeypatch, live=_sections(ubr="10251"))
    assert _status_title(db) == "Windows updates: up to date"
    assert _status(db, "AIPT-WIN-7-wesng-old") == "auto_closed_fixed"
    assert _status(db, "AIPT-WINRECON-7-smbv1") == "open" and _status(db, "AIPT-WIN-7-nxc-x") == "open"


def test_an_agent_report_without_windows_details_closes_no_other_finding(host):
    db, job = host
    _old(db, "AIPT-WINRECON-7-smbv1", "agent:recon")
    pt._ingest_agent_recon(db, job, _recon(None))
    assert _status_title(db).startswith("Windows updates could not be checked")
    assert _status(db, "AIPT-WINRECON-7-smbv1") == "open"


def test_a_failed_check_closes_nothing_agentless_and_marks_the_scan(host, monkeypatch):
    db, job = host
    _agentless(db, job, monkeypatch, live=_sections())
    assert set(_state(db).values()) == {"open"}
    _later(db)
    pt._scan_watch_start()
    try:
        _agentless(db, job, monkeypatch)
        assert "Windows updates not checked" in (pt._scan_gap_verdict(1)[1] or "")
    finally:
        pt._scan_watch_stop()
    assert set(_state(db).values()) == {"open"}


def test_a_missing_cve_outside_the_shown_list_stays_open(host, monkeypatch):
    db, job = host
    pt._ingest_agent_recon(db, job, _recon(_win("26300.9000")))
    _later(db)
    monkeypatch.setattr(wp, "SHOWN_MAX", 1)
    pt._ingest_agent_recon(db, job, _recon(_win("26300.9974")))
    assert _state(db) == {"CVE-2026-0001": "auto_closed_fixed", "CVE-2026-0002": "open", "CVE-2026-0009": "open"}


def test_an_earlier_finding_keeps_its_id_and_dotnet_is_never_called_fixed(host):
    db, job = host
    for vid, cve, ev in (("AIPT-WIN-7-wesng-old1", "CVE-2026-0002", "AffectedProduct: Windows 11 Version 25H2"),
                         ("AIPT-WIN-7-wesng-old2", "CVE-2020-9999", "AffectedProduct: Windows 11 Version 25H2"),
                         ("AIPT-WIN-7-wesng-net", "CVE-2025-8888", "AffectedProduct: Microsoft .NET Framework 4.8.1")):
        v = Vulnerability(tenant_id=1, vuln_id=vid, title=cve, cve_id=cve, severity="high", status="open",
                          source="agent:recon", evidence=ev, last_seen=datetime.utcnow() - timedelta(days=1))
        db.add(v)
        db.flush()
        db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=7))
    db.commit()
    pt._ingest_agent_recon(db, job, _recon(_win("26300.9974")))
    assert [v.vuln_id for v in db.query(Vulnerability).filter_by(cve_id="CVE-2026-0002")] == ["AIPT-WIN-7-wesng-old1"]
    st = _state(db)
    assert st["CVE-2026-0002"] == "open" and st["CVE-2025-8888"] == "open"
    assert st["CVE-2020-9999"] == "auto_closed_fixed"          # a false row from the old list closes by itself


def test_agentless_prefers_winrm_then_smb_then_the_saved_inventory(host, monkeypatch):
    db, job = host
    smb = wst.parse_tool("wesng-creds", SYSTEMINFO, "lab", 7, "http://lab")
    other = {"source_slug": "nmap", "title": "port", "cve_id": None, "vid": "P", "fields": {"title": "port"}}
    title = lambda **k: [r["title"] for r in pt._agentless_patch_rows(db, job, k.pop("arsenal"), None, set())
                         if r["title"].startswith("Windows updates")]
    monkeypatch.setattr(pt, "_read_windows_live", lambda *a: _sections(ubr="10251"))
    assert title(arsenal=smb + [other]) == ["Windows updates: up to date"]
    monkeypatch.setattr(pt, "_read_windows_live", lambda *a: {})
    rows = pt._agentless_patch_rows(db, job, smb + [other], None, set())
    assert other in rows and not any(r.get("win_state") for r in rows)
    assert title(arsenal=smb) == ["Windows updates: 2 missing fixes"]
    db.get(ITAsset, 7).platform_properties = _sections(ubr="9000")
    db.commit()
    assert title(arsenal=[]) == ["Windows updates: 3 missing fixes"]


R2 = "Windows Server 2012 R2 Standard"


def _r2(*kbs, build="9600.20000", edition=R2):
    return _win(build, edition, kbs)


def test_server_2012_is_judged_by_its_newest_monthly_rollup():
    """The registry revision stays a little below the fixed build even when the rollup is in (seen on a real host)."""
    ask = lambda *kbs, **k: wp.judge(_r2(*kbs, **k), data=DATA, today=TODAY)
    cves = lambda v: [m["cve"] for m in v["missing"]]
    newest = ask("KB5030003", build="9600.20296")
    assert newest["checked"] and cves(newest) == [] and "KB5030003" in newest["basis"]
    assert any("ended all support" in n for n in newest["notes"])
    assert cves(ask("KB5030002", build="9600.20190")) == ["CVE-2023-0003"]
    assert cves(ask("KB5030002", "KB5030003")) == []              # an older rollup may still be listed
    assert cves(ask("KB5030002", build="9600")) == ["CVE-2023-0003"]        # no revision in the registry


def test_a_security_only_update_fixes_its_own_month_and_nothing_before():
    """It carries the same fixed build as the rollup of its month, so the build would call the host clean."""
    v = wp.judge(_r2("KB5030001", "KB5039003", build="9600.20095"), data=DATA, today=TODAY)
    assert [m["cve"] for m in v["missing"]] == ["CVE-2023-0002"]


@pytest.mark.parametrize("win,said", [
    (_r2("KB5039003", build="9600.20150"), "do not show which Monthly Rollup"),       # security-only updates alone
    (_r2("KB5030001", build="9600.20250"), "do not show which Monthly Rollup"),       # the registry says newer
    (_r2("KB4000000", build="9600"), "do not show which Monthly Rollup"),
    ({**_r2(), "hotfixes": None}, "list of installed updates"), (_r2(), "list of installed updates")])
def test_server_2012_without_a_clear_rollup_is_could_not_check(win, said):
    v = wp.judge(win, data=DATA, today=TODAY)
    assert not v["checked"] and said in v["reason"]


def test_server_2012_older_than_every_rollup_misses_them_all():
    v = wp.judge(_r2("KB3000001", build="9600.17031"), data=DATA, today=TODAY)
    assert v["checked"] and len(v["missing"]) == 3 and v["older_than_data"]


def test_a_cut_off_update_list_is_not_used():
    text = ("Microsoft Windows [Version 6.3.9600]\nOS Name:   Microsoft Windows Server 2012 R2 Standard\n"
            "Hotfix(s):                 3 Hotfix(s) Installed.\n                           [01]: KB5030001\n"
            "                           [02]: KB3000001\n")
    assert wp.parse_systeminfo(text)["hotfixes"] is None
    whole = wp.parse_systeminfo(text + "                           [03]: KB5030002\n")
    assert whole == _win("9600", R2, ["KB3000001", "KB5030001", "KB5030002"])
    assert [m["cve"] for m in wp.judge(whole, data=DATA, today=TODAY)["missing"]] == ["CVE-2023-0003"]


def test_server_2012_on_both_scan_paths(host, monkeypatch):
    db, job = host
    pt._ingest_agent_recon(db, job, _recon(_r2("KB5030002", build="9600.20190")))
    assert _state(db)["CVE-2023-0003"] == "open"
    _later(db)
    pt._ingest_agent_recon(db, job, _recon(_r2("KB5039003", build="9600.20190")))
    assert _state(db)["CVE-2023-0003"] == "open" and "could not be checked" in _status_title(db)
    _later(db)
    # the live read has no revision, the saved inventory has one but is older: the live read decides
    _agentless(db, job, monkeypatch, live=_sections("9600", "", "Microsoft " + R2, ("KB5030003",)),
               saved=_sections("9600", "20190", "Microsoft " + R2, ("KB5030002",)))
    assert _state(db)["CVE-2023-0003"] == "auto_closed_fixed"


def test_the_whole_agentless_job_updated_then_unreadable(host, monkeypatch):
    """Through _run_scan_job: an old host is reported, an unreadable rescan keeps that and says so on the job, an
    updated rescan closes it."""
    from grc.models import PentestScanJob
    db, _ = host
    for name, value in (("_ensure_scan_job_columns", None), ("_hexstrike_host_ready", False), ("_lane_find_container", []),
                        ("_internal_subtype", "windows"), ("_scan_credentials_for", (None, None)), ("llm_classify", {}),
                        ("_enrich_cve_metadata", 0), ("_arm_cve_signals", 0), ("_arm_service_version_signals", 0)):
        monkeypatch.setattr(pt, name, lambda *a, _v=value, **k: list(_v) if isinstance(_v, list) else _v)
    monkeypatch.setattr(pt, "_augment_coverage", lambda db_, job, cov, **k: k.get("primary_count", 0))

    def scan(live):
        _later(db)
        job = PentestScanJob(tenant_id=1, asset_id=7, target="lab", lane="internal", find_mcp="hexstrike",
                             find_tool="nuclei_scan", credentialed=True, status="queued", progress=0, stage="queued")
        db.add(job)
        db.commit()
        monkeypatch.setattr(pt, "_read_windows_live", lambda *a: live)
        pt._run_scan_job(db.get_bind(), job.id)
        db.expire_all()
        assert job.status == "done", job.error
        return set(_state(db).values()), _status_title(db), job.error or ""

    assert scan(_sections()) == ({"open"}, "Windows updates: 2 missing fixes", "")
    state, title, note = scan({})
    assert state == {"open"} and "could not be checked" in title and "Windows updates not checked" in note
    assert scan(_sections(ubr="10251")) == ({"auto_closed_fixed"}, "Windows updates: up to date", "")


# ── the data file ──────────────────────────────────────────────────────────

def test_the_builder_reads_a_microsoft_release():
    doc = {"ProductTree": {"FullProductName": [
        {"ProductID": "1", "Value": "Windows 11 Version 24H2 for x64-based Systems"},
        {"ProductID": "2", "Value": "Windows Server 2025"}, {"ProductID": "3", "Value": "Windows 11 Version 24H2 for ARM64-based Systems"},
        {"ProductID": "4", "Value": "Microsoft .NET Framework 4.8.1 on Windows Server 2025"}]},
        "Vulnerability": [{"CVE": "CVE-2026-0001", "Title": {"Value": "Flaw"},
            "Threats": [{"Type": 3, "Description": {"Value": "Critical"}, "ProductID": ["1", "2"]},
                        {"Type": 1, "Description": {"Value": "Publicly Disclosed:No;Exploited:Yes"}}],
            "Remediations": [
                {"Description": {"Value": "5000001"}, "SubType": "Security Update", "FixedBuild": "10.0.26100.100", "ProductID": ["1", "3"]},
                {"Description": {"Value": "5000002"}, "SubType": "Security Hotpatch Update", "FixedBuild": "10.0.26100.90", "ProductID": ["1"]},
                {"Description": {"Value": "5000003"}, "SubType": "Security Update", "FixedBuild": "10.0.26100.900", "ProductID": ["2"]},
                {"Description": {"Value": "5000004"}, "SubType": "Security Update", "FixedBuild": "4.8.9300.0", "ProductID": ["4"]}]}]}
    products, cves = {}, {}
    builder.add_release(doc, "2026-12", products, cves, {})
    out = builder.finish(products, cves, "2026-12", {})
    assert out["products"] == {
        "C26100": {"last": "2026-12", "hotpatch_kbs": ["5000002"], "cves": {"CVE-2026-0001": [100, "5000001", 90, "Critical"]}},
        "S26100": {"last": "2026-12", "hotpatch_kbs": [], "cves": {"CVE-2026-0001": [900, "5000003", None, "Critical"]}}}
    assert out["cves"] == {"CVE-2026-0001": ["Flaw", 1]}
    assert builder.release_month("2026-Dec") == "2026-12" and builder.release_month("Dec-2026") is None


def _r2_release(*updates):
    return {"ProductTree": {"FullProductName": [{"ProductID": "1", "Value": "Windows Server 2012 R2"}]},
            "Vulnerability": [{"CVE": cve, "Title": {"Value": "Flaw"}, "Threats": [], "Remediations": [
                {"Description": {"Value": kb}, "SubType": kind, "FixedBuild": fixed, "ProductID": ["1"]}
                for kb, kind, fixed in fixes]} for cve, fixes in updates]}


def test_the_builder_knows_rollups_from_security_only_updates():
    products, cves, unnumbered = {}, {}, {}
    for month, doc in (
            ("2021-03", _r2_release(("CVE-2021-0001", [("5000100", "Monthly Rollup", "6.3.9600.20000"),
                                                       ("5000101", "Security Only", "6.3.9600.20000")]))),
            ("2021-04", _r2_release(("CVE-2021-0002", [("5000200", "Monthly Rollup", None)]))),
            # named a rollup for one CVE and only "Security Update" for another: still a rollup
            ("2021-05", _r2_release(("CVE-2021-0003", [("5000300", "Security Update", "6.3.9600.20050")]),
                                    ("CVE-2021-0004", [("5000300", "Monthly Rollup", "6.3.9600.20050")]),
                                    ("CVE-2021-0005", [("5000400", "Security Update", "6.3.9600.20060")])))):
        builder.add_release(doc, month, products, cves, unnumbered)
    out = builder.finish(products, cves, "2021-05", unnumbered)["products"]["S9600"]
    assert out["rollups"] == {"5000100": 20000, "5000200": 20000, "5000300": 20050}
    assert out["cves"] == {"CVE-2021-0001": [20000, "5000100", ["5000101"], ""],
                           "CVE-2021-0003": [20050, "5000300", [], ""], "CVE-2021-0004": [20050, "5000300", [], ""],
                           "CVE-2021-0005": [20060, "5000400", ["5000400"], ""]}      # out of band, no rollup named


@pytest.mark.skipif(not wp._DEFAULT_DATA.exists(), reason="the Microsoft data file is built locally, never committed")
@pytest.mark.parametrize("edition,patched,old", [
    ("Windows 11 Pro", "26300.10251", "26300.9974"), ("Windows 11 Pro", "26200.10251", "26200.8246"),
    ("Windows 11 Pro", "26100.10251", "26100.8246"), ("Windows 10 Pro", "19045.7943", "19045.6456"),
    ("Windows 10 Enterprise LTSC 2021", "19044.7943", "19044.7184"),
    ("Windows 10 Enterprise LTSC 2019", "17763.9625", "17763.8644"),
    ("Windows Server 2025 Standard", "26100.34034", "26100.32690"), ("Windows Server 2022 Standard", "20348.6019", "20348.5020"),
    ("Windows Server 2019 Standard", "17763.9625", "17763.8644"), ("Windows Server 2016 Standard", "14393.9784", "14393.9060")])
def test_real_microsoft_data(monkeypatch, edition, patched, old):
    monkeypatch.delenv("AVA_WIN_PATCH_DATA", raising=False)
    if wp.load_data()["newest_release"] != "2026-12":
        pytest.skip("these builds are the December 2026 ones")
    good, bad = wp.judge(_win(patched, edition)), wp.judge(_win(old, edition))
    print(edition, patched, len(good["missing"]), old, len(bad["missing"]), sum(m["exploited"] for m in bad["missing"]), bad["notes"])
    assert good["checked"] and good["missing"] == []
    assert len(bad["missing"]) > 300


@pytest.mark.skipif(not wp._DEFAULT_DATA.exists(), reason="the Microsoft data file is built locally, never committed")
@pytest.mark.parametrize("edition,build,newest,old", [
    (R2, "9600", "KB5126836", "KB5039294"), ("Windows Server 2012 Standard", "9200", "KB5126835", "KB5039260"),
    ("Windows Server 2008 R2 Standard", "7601", "KB5073695", "KB5066872"),
    ("Windows Server 2008 Standard", "6003", "KB5073697", "KB5066874")])
def test_real_microsoft_data_for_rollup_versions(monkeypatch, edition, build, newest, old):
    monkeypatch.delenv("AVA_WIN_PATCH_DATA", raising=False)
    if "S" + build not in wp.load_data()["products"]:
        pytest.skip("data file from before these versions were added")
    good, bad = wp.judge(_win(build, edition, [newest])), wp.judge(_win(build, edition, [old]))
    print(edition, newest, len(good["missing"]), old, len(bad["missing"]), good["notes"])
    assert good["checked"] and good["missing"] == [] and good["notes"]
    assert len(bad["missing"]) > 20


@pytest.mark.skipif(not wp._DEFAULT_DATA.exists(), reason="the Microsoft data file is built locally, never committed")
def test_real_microsoft_data_has_the_out_of_band_wsus_fix(monkeypatch):
    monkeypatch.delenv("AVA_WIN_PATCH_DATA", raising=False)
    product = wp.load_data()["products"].get("S9600") or pytest.skip("data file from before this version was added")
    wsus = "CVE-2025-59287"
    fixed = product["cves"][wsus][0]
    before = max((r, kb) for kb, r in product["rollups"].items() if r < fixed)[1]
    after = min((r, kb) for kb, r in product["rollups"].items() if r >= fixed)[1]
    missing = lambda *kbs: {m["cve"] for m in wp.judge(_win("9600", R2, ["KB" + k for k in kbs]))["missing"]}
    assert wsus in missing(before) and wsus not in missing(before, "5070886") and wsus not in missing(after)
