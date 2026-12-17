"""Agentless connect starts the first CIS + vulnerability scan once, like the agent's enrolment — and never for an
agent-managed asset, a tracked-software child, or an asset that was scanned before."""
import os

os.environ.setdefault("SESSION_SECRET", "test-agentless-first-scans")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, ComplianceAgent, ITAsset, PentestScanJob
from grc.models._37_artifact_catalog_tenant_artifacts import CompliancePluginRun
from grc.services import agentless_first_scans as afs


@pytest.fixture()
def eng():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ITAsset.__table__.metadata.create_all(e, tables=[ITAsset.__table__, PentestScanJob.__table__,
                                                     CompliancePluginRun.__table__, ComplianceAgent.__table__,
                                                     AuditLog.__table__])
    return e


@pytest.fixture()
def db(eng):
    s = sessionmaker(bind=eng, expire_on_commit=False)()
    yield s
    s.close()


@pytest.fixture()
def calls(monkeypatch):
    seen = {"cis": [], "vuln": []}

    def cis(db, t, a):   # like the real scan: leaves CIS run rows behind
        seen["cis"].append(a)
        db.add(CompliancePluginRun(tenant_id=t, asset_id=a, plugin_id=1, status="passed"))
        db.commit()
        return "queued:537"

    def vuln(db, t, a):  # like the real scan: leaves a scan job behind
        seen["vuln"].append(a)
        db.add(PentestScanJob(tenant_id=t, asset_id=a, target="192.168.1.3", lane="windows", status="done"))
        db.commit()
        return {"vuln": "done", "vuln_job_id": 9}
    monkeypatch.setattr(afs, "_cis", cis)
    monkeypatch.setattr(afs, "_vuln", vuln)
    return seen


def _host(db, **kw):
    a = ITAsset(tenant_id=1, name=kw.pop("name", "HP-PC"), asset_type=kw.pop("asset_type", "infrastructure"),
                host_name="HP-PC", ip_address="192.168.1.3", **kw)
    db.add(a)
    db.commit()
    return a


def test_first_connect_runs_cis_then_vuln_once_and_records_it(eng, db, calls):
    a = _host(db)
    afs._run(eng, 1, a.id, "connect_wizard:windows_winrm", None)
    afs._run(eng, 1, a.id, "reconnect", None)           # a second connect does nothing
    assert calls == {"cis": [a.id], "vuln": [a.id]}
    db.expire_all()
    mark = db.get(ITAsset, a.id).platform_properties[afs.KEY]
    assert mark["reason"] == "connect_wizard:windows_winrm" and mark["cis"] == "queued:537" and mark["vuln"] == "done"


def test_a_skipped_cis_is_retried_on_the_next_connect_and_the_vuln_scan_is_not_repeated(eng, db, calls, monkeypatch):
    a = _host(db)
    real_cis = afs._cis
    monkeypatch.setattr(afs, "_cis", lambda *x: "no_benchmark_key")   # OS not known yet at the first connect
    afs._run(eng, 1, a.id, "connect_wizard:windows_winrm", None)
    monkeypatch.setattr(afs, "_cis", real_cis)
    afs._run(eng, 1, a.id, "reconnect", None)
    assert calls == {"cis": [a.id], "vuln": [a.id]}
    db.expire_all()
    assert db.get(ITAsset, a.id).platform_properties[afs.KEY]["cis"] == "queued:537"


def test_agent_managed_asset_is_left_to_the_agent(eng, db, calls):
    a = _host(db)
    db.add(ComplianceAgent(tenant_id=1, asset_id=a.id, hostname="HP-PC", agent_name="HP-PC", status="active"))
    db.commit()
    afs._run(eng, 1, a.id, "connect_wizard:windows_winrm", None)
    assert calls == {"cis": [], "vuln": []}


def test_tracked_software_child_is_scanned_by_its_setup_flow_not_here(eng, db, calls):
    host = _host(db)
    child = _host(db, name="Git @ HP-PC", asset_type="application", parent_asset_id=host.id)
    afs._run(eng, 1, child.id, "connect_wizard:postgresql", None)
    assert calls == {"cis": [], "vuln": []}


def test_an_asset_scanned_before_gets_no_surprise_scan(eng, db, calls):
    a = _host(db)
    db.add(PentestScanJob(tenant_id=1, asset_id=a.id, target="192.168.1.3", lane="windows", status="done"))
    db.commit()
    afs._run(eng, 1, a.id, "reconnect", None)
    b = _host(db, name="HP-PC-2")
    db.add(CompliancePluginRun(tenant_id=1, asset_id=b.id, plugin_id=1, status="passed"))
    db.commit()
    afs._run(eng, 1, b.id, "reconnect", None)
    assert calls == {"cis": [], "vuln": []}


def test_a_failing_step_never_raises_and_is_recorded(eng, db, monkeypatch):
    a = _host(db)
    monkeypatch.setattr(afs, "_cis", lambda *x: (_ for _ in ()).throw(RuntimeError("boom")))
    afs._run(eng, 1, a.id, "connect_wizard:linux_ssh", None)     # must not raise
    db.expire_all()
    assert "error" in db.get(ITAsset, a.id).platform_properties[afs.KEY]


def test_fire_is_off_switchable_and_dedups_in_process(eng, db, monkeypatch):
    a = _host(db)
    monkeypatch.setenv("AGENTLESS_FIRST_SCAN_DISABLED", "1")
    assert afs.fire_first_scans(eng, 1, a.id, "x") is False
    monkeypatch.delenv("AGENTLESS_FIRST_SCAN_DISABLED")
    submitted = []
    monkeypatch.setattr(afs, "_get_pool", lambda: type("P", (), {"submit": lambda self, *x: submitted.append(x)})())
    assert afs.fire_first_scans(eng, 1, a.id, "x") is True
    assert afs.fire_first_scans(eng, 1, a.id, "x") is False      # already queued in this process
    assert len(submitted) == 1
    afs._pending.clear()


def test_vuln_step_skips_honestly_when_a_login_is_required(eng, db, monkeypatch):
    from fastapi import HTTPException
    import grc.modules.vuln_management.routers.scan as scan
    a = _host(db)
    monkeypatch.setattr(scan, "_launch_find_scan",
                        lambda *x, **k: (_ for _ in ()).throw(HTTPException(409, "The AD lane requires credentials")))
    out = afs._vuln(db, 1, a.id)
    assert out["vuln"].startswith("skipped: The AD lane requires credentials")


def test_network_and_database_lanes_are_left_to_the_rescan_button(eng, db, monkeypatch):
    from grc.modules.pentest import service as pt
    from grc.modules.vuln_management.routers import scan
    a = _host(db)
    started = []
    monkeypatch.setattr(pt, "start_scan", lambda *x, **k: started.append(k) or {"job_id": 1})
    for lane in ("network", "database"):
        monkeypatch.setattr(pt, "assess", lambda *x, _l=lane: {
            "asset": {"ip": "10.0.0.1"}, "credentials": {"action": "reuse", "mode": "optional"},
            "routing": {"lane": _l, "selected_find": "nmap"}})
        monkeypatch.setattr(pt, "_is_agent_managed", lambda *x: False)
        assert afs._vuln(db, 1, a.id)["vuln"] == afs.MANUAL_ONLY
    assert started == []
    # the Rescan button (no refuse_lanes) still scans the same asset
    assert scan._launch_find_scan(db, a.id, [1], allow_uncredentialed=False, coverage="auto") == {"job_id": 1}


def test_a_manual_only_asset_with_cis_done_is_not_reattempted(eng, db, calls, monkeypatch):
    a = _host(db)
    monkeypatch.setattr(afs, "_vuln", lambda *x: {"vuln": afs.MANUAL_ONLY})
    afs._run(eng, 1, a.id, "connect_wizard:snmp", None)
    afs._run(eng, 1, a.id, "reconnect", None)
    db.expire_all()
    assert calls["cis"] == [a.id] and afs.skip_reason(db, db.get(ITAsset, a.id)) == "scanned_before"
