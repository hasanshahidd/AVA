"""A Rescan of an agent-managed Linux host matches its packages against its own distro, and never closes a
port that is still open (agent/agentless parity 2026-12-20)."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-agent-rescan")

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc.models import Base, ITAsset, Tenant, Vulnerability
from grc.modules.pentest import service as pt
from grc.routers import agents_router as ar

RECON = {"os_family": "linux", "packages": [{"name": "wget", "version": "1.21.2-2ubuntu1"}],
         "open_ports": [{"port": 22, "proto": "tcp", "service": "sshd", "version": None}]}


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
    yield db, SimpleNamespace(id=1, asset_id=7, tenant_id=1, target="lab")
    db.close()


def test_rescan_gives_the_matcher_the_hosts_distro(host, monkeypatch):
    db, job = host
    seen = []

    def grype(lane, argv, **kw):
        with open(os.path.join(kw["workdir"], "sbom.json"), encoding="utf-8") as fh:
            seen.append(json.load(fh)["components"][0]["purl"])
        return {"stdout": ""}
    monkeypatch.setattr(pt, "_lane_container_run", grype)
    pt._ingest_agent_recon(db, job, RECON)
    assert seen == ["pkg:deb/ubuntu/wget@1.21.2-2ubuntu1?distro=ubuntu-22.04"]


def test_rescan_closes_only_the_ports_that_are_gone(host, monkeypatch):
    db, job = host
    old = RECON["open_ports"] + [{"port": 23, "proto": "tcp", "service": "telnetd", "version": None}]
    ar._ingest_recon_findings(db, 1, 7, "lab", {"open_ports": old})
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.commit()

    def one_package_cve(db_, job_, recon):
        return pt._write_rows(db_, 1, 7, [{"vid": "PKG-1", "fields": {
            "title": "CVE-2024-38428 in wget", "severity": "medium", "source": "agent:recon", "status": "open"}}])
    monkeypatch.setattr(pt, "_agent_pkg_cve_findings", one_package_cve)
    pt._ingest_agent_recon(db, job, RECON)
    status = {v.title: v.status for v in db.query(Vulnerability).all()}
    assert status["Open port 22/tcp: sshd"] == "open"
    assert status["Open port 23/tcp: telnetd"] == "auto_closed_fixed"


def _grype_finds(*cves):
    matches = [{"vulnerability": {"id": c, "severity": "Medium", "namespace": "ubuntu:distro:ubuntu:22.04"},
                "artifact": {"name": "wget", "version": "1.21.2-2ubuntu1", "type": "deb"}} for c in cves]
    return lambda *a, **kw: {"stdout": json.dumps({"matches": matches})}


def test_rescan_closes_a_fixed_package_cve_and_keeps_a_present_one(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", _grype_finds("CVE-2024-38428", "CVE-2021-31879"))
    assert pt._ingest_agent_recon(db, job, RECON) == 2
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.commit()
    monkeypatch.setattr(pt, "_lane_container_run", _grype_finds("CVE-2021-31879"))
    pt._ingest_agent_recon(db, job, RECON)
    status = {v.cve_id: v.status for v in db.query(Vulnerability).all()}
    assert status == {"CVE-2024-38428": "auto_closed_fixed", "CVE-2021-31879": "open"}


def test_a_host_with_no_known_os_is_not_matched_and_closes_nothing(host, monkeypatch):
    db, job = host
    monkeypatch.setattr(pt, "_lane_container_run", _grype_finds("CVE-2024-38428"))
    pt._ingest_agent_recon(db, job, RECON)
    db.query(Vulnerability).update({Vulnerability.last_seen: datetime.utcnow() - timedelta(minutes=40)})
    db.get(ITAsset, 7).os_version = None
    db.commit()
    monkeypatch.setattr(pt, "_lane_container_run", _grype_finds("CVE-1999-0001"))   # must not be asked
    assert pt._ingest_agent_recon(db, job, RECON) == 0
    assert [(v.cve_id, v.status) for v in db.query(Vulnerability).all()] == [("CVE-2024-38428", "open")]
