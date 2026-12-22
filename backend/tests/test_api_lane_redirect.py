"""An API asset (asset_type "api") is scanned only by the API lane, whichever pen-test launcher starts it:
pentest.service.start_scan / start_deeprun hand it to api_security.runner.start_api_scan; every other asset
is unchanged. A refused API (bad / unsafe base URL) is a 400 from the router and a failed row in a batch."""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, ITAsset, PentestRun, PentestRunAsset, PentestScanJob, PentestExploitResult
from grc.modules.api_security import runner as api_runner
from grc.modules.api_security.service import CatalogueError
from grc.modules.pentest import batch, router, service, tasks

TENANT = 1
REFUSED = "The base URL resolves to 169.254.169.254: loopback, link-local, multicast, cloud metadata or this " \
          "server's own address may not be scanned."


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for t in (PentestRun, PentestRunAsset, PentestScanJob, PentestExploitResult, AuditLog, ITAsset):
        t.__table__.create(eng, checkfirst=True)
    s = sessionmaker(bind=eng)()
    monkeypatch.setattr(s, "close", lambda: None)
    monkeypatch.setattr(tasks, "_session", lambda slug: s)
    yield s
    object.__getattribute__(s, "__class__").close(s)


@pytest.fixture()
def no_engine_work(monkeypatch):
    """Record any thread / container the web lane would start; neither may happen for an API asset."""
    started = []

    class Thread:
        def __init__(self, target=None, args=(), **kw):
            started.append((target, args))

        def start(self):
            pass

    monkeypatch.setattr(service.threading, "Thread", Thread)
    monkeypatch.setattr(service, "_lane_container_run", lambda *a, **k: started.append(("container", a)))
    return started


def _asset(db, asset_type, aid=5):
    db.add(ITAsset(id=aid, tenant_id=TENANT, name=f"a{aid}", asset_type=asset_type, host_name="api.bank.test"))
    db.commit()


def _start(db):
    return service.start_scan(db, tenant_id=TENANT, asset_id=5, target="api.bank.test", lane="web",
                              find_mcp="hexstrike", credentialed=False)


def test_an_api_asset_goes_to_the_api_lane_and_never_the_web_lane(db, monkeypatch, no_engine_work):
    _asset(db, "api")
    calls = []
    monkeypatch.setattr(api_runner, "start_api_scan", lambda d, tid, aid: calls.append((tid, aid)) or
                        {"job_id": 42, "status": "running"})
    assert _start(db) == {"job_id": 42, "status": "running"}
    assert service.start_deeprun(db, tenant_id=TENANT, asset_id=5, target="api.bank.test")["job_id"] == 42
    assert calls == [(TENANT, 5), (TENANT, 5)] and no_engine_work == []
    assert db.query(PentestScanJob).count() == 0                     # no web / deep-run job row


def test_a_queued_api_scan_says_why_it_has_no_job_yet(db, monkeypatch, no_engine_work):
    _asset(db, "api")
    monkeypatch.setattr(api_runner, "start_api_scan", lambda d, tid, aid: {"job_id": None, "status": "queued"})
    assert "queued behind" in _start(db)["note"]


def test_every_other_asset_is_unchanged(db, monkeypatch, no_engine_work):
    _asset(db, "web")
    monkeypatch.setattr(api_runner, "start_api_scan", lambda *a: pytest.fail("not an API"))
    out = _start(db)
    job = db.get(PentestScanJob, out["job_id"])
    assert out == {"job_id": job.id, "status": "queued"} and (job.lane, job.find_mcp) == ("web", "hexstrike")
    assert no_engine_work == [(service._run_scan_job, (db.get_bind(), job.id, "auto", None, None))]


def test_an_api_of_another_tenant_is_not_redirected(db, monkeypatch, no_engine_work):
    db.add(ITAsset(id=5, tenant_id=99, name="x", asset_type="api"))
    db.commit()
    monkeypatch.setattr(api_runner, "start_api_scan", lambda *a: pytest.fail("other tenant"))
    assert db.get(PentestScanJob, _start(db)["job_id"]).find_mcp == "hexstrike"


def _route(monkeypatch):
    monkeypatch.setattr(router, "get_user_tenants", lambda user, db: [TENANT])
    monkeypatch.setattr(service, "assess", lambda db, aid, tenants: {
        "routing": {"lane": "web", "selected_find": "hexstrike"}, "asset": {"hostname": "api.bank.test"},
        "credentials": {"action": "none", "mode": "optional"}})
    monkeypatch.setattr(api_runner, "start_api_scan", lambda *a: (_ for _ in ()).throw(CatalogueError(REFUSED)))


def test_a_refused_api_is_a_400_from_the_scan_and_deep_run_endpoints(db, monkeypatch, no_engine_work):
    _asset(db, "api")
    _route(monkeypatch)
    for call in (lambda: router.scan_asset(5, db=db, current_user=object()),
                 lambda: router.deeprun(5, db=db, current_user=object())):
        with pytest.raises(HTTPException) as e:
            call()
        assert (e.value.status_code, e.value.detail) == (400, REFUSED)
    assert no_engine_work == []


def test_a_refused_api_fails_its_batch_row_without_crashing_the_run(db, monkeypatch, no_engine_work):
    _asset(db, "api")
    _route(monkeypatch)
    monkeypatch.setattr(tasks, "_SCAN_POLL_INTERVAL_S", 0)
    run = batch.create_run(db, tenant_id=TENANT, created_by="t@t", asset_ids=[5])
    run.source, run.phase, run.status = "inventory", "scan", "running"
    db.commit()
    ra = db.query(PentestRunAsset).filter(PentestRunAsset.run_id == run.id).first()
    assert tasks.scan_asset.run("ava", run.id, ra.id) == "failed"
    db.refresh(ra)
    assert (ra.scan_status, ra.error) == ("failed", REFUSED) and no_engine_work == []


def test_a_batch_api_row_queued_behind_other_api_scans_is_skipped_not_failed(db, monkeypatch, no_engine_work):
    _asset(db, "api")
    _route(monkeypatch)
    monkeypatch.setattr(api_runner, "start_api_scan", lambda *a: {"job_id": None, "status": "queued"})
    run = batch.create_run(db, tenant_id=TENANT, created_by="t@t", asset_ids=[5])
    run.source, run.phase, run.status = "inventory", "scan", "running"
    db.commit()
    ra = db.query(PentestRunAsset).filter(PentestRunAsset.run_id == run.id).first()
    assert tasks.scan_asset.run("ava", run.id, ra.id) == "skipped"
    db.refresh(ra)
    assert ra.scan_status == "skipped" and ra.scan_status in batch._TERMINAL_SCAN and not ra.error
    assert ra.stage == ("API scan queued behind this tenant's running API scans: its findings land in the "
                        "register when it runs (Assets > APIs).")
    monkeypatch.setattr(service, "start_scan", lambda db, **kw: {"job_id": None})    # any other missing job
    ra.scan_status = "queued"
    db.commit()
    assert tasks.scan_asset.run("ava", run.id, ra.id) == "failed"
    db.refresh(ra)
    assert ra.error == "scan job was not created"
