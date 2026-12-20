"""trivy that could not check something says so on the job, and none of its findings close as "fixed"."""
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.modules.pentest import kubernetes_scan_tools as k8s, service

JAVA = ("scan error: post analysis error: Unable to initialize the Java DB: Java DB update failed: "
        "'--skip-java-db-update' cannot be specified on the first run token=SECRET")
CVE = {"VulnerabilityID": "CVE-2021-23017", "PkgName": "nginx", "Severity": "CRITICAL", "InstalledVersion": "1.21.0"}


def _report(*errors):
    web = {"Namespace": "default", "Kind": "Deployment", "Name": "web", "Results": [{"Vulnerabilities": [CVE]}]}
    return json.dumps({"ClusterName": "c", "Resources": [web, *({"Kind": "Deployment", "Name": "solr", "Error": e} for e in errors)]})


def _scan(monkeypatch, stdout, error=None):
    """Run the Kubernetes lane with only trivy answering: (rows, job notes, sources that must not close)."""
    def run(lane, argv, **kw):
        mine = "trivy k8s" in " ".join(argv)
        return {"stdout": stdout if mine else "", "stderr": "", "rc": 0, "error": error if mine else None}
    monkeypatch.setattr(service, "_lane_container_run", run)
    service._scan_watch_start()
    rows = service._lane_scan_arsenal_rows("internal", "kubernetes", "10.0.0.1", 1, "https://10.0.0.1", creds_available=True)
    seen = sorted(service._scan_tool_watch.partial), service._scan_tool_watch.incomplete
    service._scan_watch_stop()
    return (rows, *seen)


def test_an_image_trivy_could_not_check_is_named_without_the_raw_text(monkeypatch):
    rows, notes, incomplete = _scan(monkeypatch, _report(JAVA, "unauthorized: SECRET"))
    assert [r["fields"]["cve_id"] for r in rows] == [CVE["VulnerabilityID"]]          # the other image still counts
    assert notes == ["trivy could not check 2 image(s) or resource(s) in the cluster, 1 because the Java vulnerability "
                     "database is missing"]
    assert incomplete == {"ai-pentest:trivy"}


@pytest.mark.parametrize("stdout,error", [("", "container exited non-zero with no output"), ('{"Resources": [', None)])
def test_a_failed_run_is_not_nothing_found(monkeypatch, stdout, error):
    rows, notes, incomplete = _scan(monkeypatch, stdout, error)
    assert rows == [] and "could not be checked" in notes[0] and incomplete == {"ai-pentest:trivy"}


def test_a_full_list_keeps_the_worst_and_says_how_many_there_are(monkeypatch):
    low = [{"VulnerabilityID": f"CVE-2020-{n}", "PkgName": "p", "Severity": "LOW"} for n in range(1000, 1600)]
    doc = {"Resources": [{"Kind": "Deployment", "Name": "web", "Results": [{"Vulnerabilities": [*low, CVE]}]}]}
    rows, notes, incomplete = _scan(monkeypatch, json.dumps(doc))
    assert len(rows) == 500 and rows[0]["fields"]["cve_id"] == CVE["VulnerabilityID"]
    assert notes == ["trivy found 601 problems in the cluster, the worst 500 are listed"] and incomplete


def test_a_complete_run_leaves_no_note(monkeypatch):
    rows, notes, incomplete = _scan(monkeypatch, _report())
    assert rows and notes == [] and incomplete == set()
    assert k8s._trivy_gap('{"Resources": []}') == ""


def test_findings_of_an_incomplete_tool_stay_open():
    from grc.models import Vulnerability as V, VulnerabilityAssetLink
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    V.metadata.create_all(eng)
    db = sessionmaker(bind=eng, expire_on_commit=False)()
    start = datetime.utcnow() - timedelta(minutes=5)
    for tool in ("trivy", "kubescape"):
        for vid, seen in (("now", datetime.utcnow()), ("old", start - timedelta(days=1))):
            v = V(tenant_id=1, vuln_id=f"{tool}-{vid}", title="t", severity="high", status="open",
                  source=f"ai-pentest:{tool}", last_seen=seen)
            db.add(v)
            db.flush()
            db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=7))
    db.commit()
    closed = service._close_fixed_agent_findings(db, 1, 7, start, _src_filter=V.source.notin_({"ai-pentest:trivy"}))
    assert closed == 1 and {v.vuln_id: v.status for v in db.query(V)}["trivy-old"] == "open"
    assert service._close_fixed_agent_findings(db, 1, 7, start, _src_filter=V.source.notin_(())) == 1
