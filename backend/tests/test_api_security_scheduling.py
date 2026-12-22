"""API scans: depth, scan all / selected with a parallel limit, schedules, the OWASP API Top 10 summary and the
Report Builder "api" category. SQLite, fake container runs, no network."""
import importlib
import ipaddress
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AssetRelationship, AuditLog, Base, CredentialProfile, ITAsset, PentestScanJob, Vulnerability,
                        VulnerabilityAssetLink)
from grc.modules.api_security import router as R, runner, scheduling as SC, service as S, summary as SM
from grc.modules.api_security import test_users as TU
from grc.modules.api_security.models import ApiCatalogueSettings, ApiSpec, ApiTestUser
from grc.modules.pentest import api_scan_tools as T
from grc.modules.pentest import service as svc

TID = 1
OPENAPI = {"openapi": "3.0.3", "info": {"title": "Payments API", "version": "2"},
           "paths": {"/v2/accounts": {"get": {"responses": {"200": {"description": "ok"}}},
                                      "post": {"responses": {"201": {"description": "made"}}}}}}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    monkeypatch.setattr(S, "_resolve", lambda host, port: [(2, 1, 6, "", (
        "127.0.0.1" if host.startswith("loop") else "203.0.113.10", 0))])
    monkeypatch.setattr(S, "_own_addresses", lambda: {ipaddress.ip_address("198.51.100.7")})
    monkeypatch.setattr(runner, "_login_get", lambda url, headers, query=None, pin=None: (200 if headers else 401, ""))   # no real login check


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng, tables=[ITAsset.__table__, ApiSpec.__table__, AssetRelationship.__table__,
                                          Vulnerability.__table__, VulnerabilityAssetLink.__table__,
                                          PentestScanJob.__table__, CredentialProfile.__table__, AuditLog.__table__,
                                          ApiTestUser.__table__, ApiCatalogueSettings.__table__])
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


def _api(db, host="api.bank.test", test_env=False):
    return S.create_api(db, TID, text=json.dumps({**OPENAPI, "info": {"title": host, "version": "2"}}),
                        base_url=f"https://{host}", test_environment=test_env)


def _job(db, a, depth):
    j = PentestScanJob(tenant_id=TID, asset_id=a.id, target="t", lane="api", find_mcp="api-lane",
                       find_tool=f"api-lane:{depth}", status="queued")
    db.add(j)
    db.commit()
    return j


def _run(engine, db, a, depth):
    """Run one job at a depth with a fake container; returns (tool scripts run, files, job)."""
    job, seen = _job(db, a, depth), {"argv": [], "files": {}}

    def fake_run(lane, argv, *, timeout, phase, subtype, workdir, cred=None, add_hosts=()):
        import os
        seen["argv"].append(argv[-1])
        for n in os.listdir(workdir):
            seen["files"][n] = open(os.path.join(workdir, n), encoding="utf-8").read()
        return {"stdout": ""}

    runner.run_api_scan(engine, job.id, container_run=fake_run)
    db.expire_all()
    return seen, db.get(PentestScanJob, job.id)


def _tools_run(argvs):
    marks = {"spectral": "spectral lint", "zap": "zaproxy", "nuclei": "nuclei -l", "schemathesis": "schemathesis run",
             "cats": "cats -c", "ffuf": "ffuf -request", "checks": "ava_api_checks.py", "hadrian": "hadrian test"}
    return {n for n, m in marks.items() if any(m in a for a in argvs)}


# ── depth ───────────────────────────────────────────────────────────────────────────────────────

def test_basic_runs_spec_review_zap_and_nuclei_only(engine, db):
    seen, job = _run(engine, db, _api(db), "basic")
    assert job.status == "done" and _tools_run(seen["argv"]) == {"spectral", "zap", "nuclei"}


def test_medium_adds_the_read_only_tools_and_light_checks(engine, db):
    seen, _ = _run(engine, db, _api(db), "medium")
    assert _tools_run(seen["argv"]) == {"spectral", "zap", "nuclei", "schemathesis", "cats", "ffuf", "checks"}
    assert json.loads(seen["files"]["checks.json"])["checks"] == ["jwt", "old_version"]


def test_deep_without_test_users_says_so(engine, db):
    seen, job = _run(engine, db, _api(db), "deep")
    assert "id_swap" in json.loads(seen["files"]["checks.json"])["checks"]
    assert "ID swap and role checks skipped" in (job.error or "")


def test_write_calls_only_at_super_deep_on_a_test_api(engine, db):
    a = _api(db, test_env=True)
    seen, _ = _run(engine, db, a, "deep")
    spec = json.loads(seen["files"]["spec.json"])
    assert {m for item in spec["paths"].values() for m in item} == {"get"}      # test API, deep: still read-only
    assert "-X GET,HEAD" in next(x for x in seen["argv"] if "cats -c" in x)
    TU.add_test_user(db, TID, a.id, role="customer", role_level=1, label="A", token="tA")
    TU.add_test_user(db, TID, a.id, role="admin", role_level=9, label="Z", token="tZ")
    seen, _ = _run(engine, db, a, "super")
    spec = json.loads(seen["files"]["spec.json"])
    assert "post" in spec["paths"]["/v2/accounts"] and "hadrian" in _tools_run(seen["argv"])
    assert "-X GET,HEAD" not in next(x for x in seen["argv"] if "cats -c" in x)


def test_super_deep_refused_on_a_production_api(db):
    a = _api(db)
    with pytest.raises(S.CatalogueError, match="test environment"):
        runner.start_api_scan(db, TID, a.id, "super")
    r = SC.enqueue(db, TID, [a.id], "super")
    assert r["queued"] == [] and "test environment" in r["refused"][0]["reason"]


def test_checks_script_runs_only_the_depths_checks(monkeypatch):
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(runner.__file__), "container", "ava_api_checks.py")
    spec = importlib.util.spec_from_file_location("ava_api_checks", path)
    chk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chk)
    ran = []
    for n in ("check_unsigned_jwt", "check_id_swap", "check_function_level", "check_old_version", "check_rate_limit"):
        monkeypatch.setattr(chk, n, lambda *a, _n=n: ran.append(_n) or [])
    chk.run({"base_url": "https://api.bank.test", "checks": ["old_version"], "get_ops": []})
    assert ran == ["check_old_version"]


# ── queue + parallel limit ──────────────────────────────────────────────────────────────────────

def test_scan_selected_queues_each_and_starts_at_most_the_limit(engine, db):
    apis = [_api(db, f"a{i}.bank.test") for i in range(3)]
    bad = _api(db, "later.bank.test")
    props = dict(bad.platform_properties)
    props["base_url"] = "https://loop.bank.test"            # now resolves to loopback
    bad.platform_properties = props
    db.commit()
    r = SC.enqueue(db, TID, [a.id for a in apis] + [bad.id], "medium")
    assert r["queued"] == [a.id for a in apis] and r["refused"][0]["id"] == bad.id
    assert db.query(PentestScanJob).count() == 0                       # queued = a mark, not a job row
    started = []
    assert len(SC.dispatch(engine, TID, started.append)) == 2 == len(started)
    assert SC.dispatch(engine, TID, started.append) == []              # limit reached
    assert SC.enqueue(db, TID, [apis[0].id], "medium")["refused"][0]["reason"] == "already queued or running"
    db.expire_all()
    first = db.get(PentestScanJob, started[0])
    first.status = "done"
    db.commit()
    assert len(SC.dispatch(engine, TID, started.append)) == 1          # a slot freed: the third starts
    db.expire_all()
    assert {j.find_tool for j in db.query(PentestScanJob)} == {"api-lane:medium"}
    assert not any((db.get(ITAsset, a.id).platform_properties or {}).get("scan_queued_at") for a in apis)


def test_parallel_limit_is_a_setting(engine, db):
    assert SC.update_settings(db, TID, {"max_parallel": 9})["max_parallel"] == SC.MAX_PARALLEL
    SC.update_settings(db, TID, {"max_parallel": 1})
    for i in range(2):
        SC.enqueue(db, TID, [_api(db, f"b{i}.bank.test").id], "basic")
    assert len(SC.dispatch(engine, TID, lambda j: None)) == 1


def test_a_finished_scan_starts_the_next_queued_one(engine, db, monkeypatch):
    a1, a2 = _api(db, "c1.bank.test"), _api(db, "c2.bank.test")
    SC.update_settings(db, TID, {"max_parallel": 1})
    SC.enqueue(db, TID, [a1.id, a2.id], "basic")
    started = []
    SC.dispatch(engine, TID, started.append)
    runner.run_api_scan(engine, started[0], container_run=lambda *a, **k: {"stdout": ""}, start_next=started.append)
    assert len(started) == 2
    db.expire_all()
    assert db.get(PentestScanJob, started[1]).asset_id == a2.id


def test_bulk_scan_route_needs_the_scan_permission():
    route = next(r for r in R.router.routes if getattr(r, "path", "") == "/api-security/scan")
    assert any(d.dependency is R._require_scan for d in route.dependencies)


# ── schedules ───────────────────────────────────────────────────────────────────────────────────

def test_api_and_catalogue_schedules_queue_when_due(db):
    own, rest, test_api = _api(db, "d1.bank.test"), _api(db, "d2.bank.test"), _api(db, "d3.bank.test", test_env=True)
    SC.set_api_schedule(db, TID, own.id, 7 * 86400, "deep")
    with pytest.raises(S.CatalogueError):
        SC.set_api_schedule(db, TID, rest.id, 86400, "super")            # super: test environment only
    with pytest.raises(S.CatalogueError):
        SC.set_api_schedule(db, TID, rest.id, 60, "basic")               # at most hourly
    SC.update_settings(db, TID, {"schedule_seconds": 86400, "schedule_depth": "basic"})
    now = datetime.utcnow()
    assert SC.queue_due(db, TID, now) == 0                              # nothing due yet
    later = now + timedelta(days=8)
    assert SC.queue_due(db, TID, later) == 3
    db.expire_all()
    p = {a.id: db.get(ITAsset, a.id).platform_properties for a in (own, rest, test_api)}
    assert p[own.id]["scan_queued_depth"] == "deep" and p[rest.id]["scan_queued_depth"] == "basic"
    assert datetime.fromisoformat(p[own.id]["scan_next_run_at"]) > later
    assert SC.queue_due(db, TID, later) == 0                             # advanced: no double queue


def test_scheduled_super_scan_of_a_no_longer_test_api_leaves_a_note(db):
    a = _api(db, "e1.bank.test", test_env=True)
    SC.set_api_schedule(db, TID, a.id, 86400, "super")
    S.update_api(db, TID, a.id, test_environment=False)
    assert SC.queue_due(db, TID, datetime.utcnow() + timedelta(days=2)) == 0
    db.expire_all()
    assert "test environment" in db.get(ITAsset, a.id).platform_properties["last_scan_note"]


def test_beat_tick_queues_and_starts_like_discovery(engine, db):
    from grc import celery_app
    from grc.tasks import api_security as task
    a = _api(db, "f1.bank.test")
    SC.set_api_schedule(db, TID, a.id, 86400, "medium")
    started = []
    assert task.fan_out_one_tenant(db, "t", datetime.utcnow() + timedelta(days=2), start=started.append) == 1
    assert db.get(PentestScanJob, started[0]).find_tool == "api-lane:medium"
    beat = celery_app.celery_app.conf.beat_schedule["api-scan-scheduled-fan-out"]
    assert beat["task"] == "grc.tasks.api_security.api_scan_fan_out"
    assert "grc.tasks.api_security" in celery_app.celery_app.conf.include


def test_api_scan_tasks_go_to_their_own_queue_only_when_the_env_names_one(monkeypatch):
    from grc.tasks import api_security as task
    sent = []
    monkeypatch.setattr(task.run_api_scan_task, "delay", lambda **kw: sent.append(("default", kw)))
    monkeypatch.setattr(task.run_api_scan_task, "apply_async", lambda kwargs, queue: sent.append((queue, kwargs)))
    monkeypatch.delenv(task.API_SCAN_QUEUE_ENV, raising=False)
    task.start_scan_task("t", 7)
    monkeypatch.setenv(task.API_SCAN_QUEUE_ENV, "api_scans")
    task.start_scan_task("t", 8)
    monkeypatch.setenv(task.API_SCAN_QUEUE_ENV, "  ")              # blank = not set
    task.start_scan_task("t", 9)
    assert sent == [("default", {"tenant_slug": "t", "job_id": 7}), ("api_scans", {"tenant_slug": "t", "job_id": 8}),
                    ("default", {"tenant_slug": "t", "job_id": 9})]
    assert task.run_api_scan_task.queue == "parsing"                # the default is unchanged


# ── OWASP API Top 10 summary ────────────────────────────────────────────────────────────────────

SPECTRAL = json.dumps([
    {"code": "owasp:api2:2023-no-http-basic", "message": "HTTP Basic.", "severity": 0, "path": ["x"]},
    {"code": "owasp:api4:2023-string-limit", "message": "maxLength.", "severity": 1, "path": ["y"]}])
NUCLEI = json.dumps({"template-id": "sqli", "matched-at": "https://g1.bank.test/v2/a", "info": {
    "name": "SQLi", "severity": "critical", "tags": ["sqli"]}})


def test_owasp_summary_per_api_and_catalogue_worst_first(db):
    mild, bad = _api(db, "g2.bank.test"), _api(db, "g1.bank.test")
    svc._write_rows(db, TID, mild.id, T.parse_tool("spectral", SPECTRAL, "g2", mild.id, "u"))
    svc._write_rows(db, TID, bad.id, T.parse_tool("nuclei", NUCLEI, "g1", bad.id, "u"))
    out = SM.owasp_summary(db, TID)
    assert set(out["categories"]) == {f"API{i}" for i in range(1, 11)}
    assert out["catalogue"]["API2"] == 1 and out["catalogue"]["API4"] == 1 and out["catalogue"]["API8"] == 1
    assert out["total"] == 3 and [a["id"] for a in out["apis"]] == [bad.id, mild.id]   # the critical first
    one = SM.owasp_summary(db, TID, mild.id)
    assert len(one["apis"]) == 1 and one["apis"][0]["total"] == 2


@pytest.mark.parametrize("status,counted", [("open", True), ("risk_accepted", True), ("triaged", True),
                                            ("auto_closed_fixed", False), ("auto_closed_decommissioned", False),
                                            ("false_positive", False), ("resolved", False)])
def test_api_open_counts_use_the_registers_closed_list(db, status, counted):
    mild = _api(db, "g3.bank.test")
    svc._write_rows(db, TID, mild.id, T.parse_tool("spectral", SPECTRAL, "g3", mild.id, "u"))
    for v in db.query(Vulnerability).all():
        v.status = status
    db.commit()
    assert SM.owasp_summary(db, TID, mild.id)["apis"][0]["total"] == (2 if counted else 0)
    assert bool(S._open_findings(db, TID, [mild.id])) is counted


# ── Report Builder ──────────────────────────────────────────────────────────────────────────────

def test_report_builder_has_an_api_asset_category(db):
    rr = importlib.import_module("grc.routers.reporting_router")
    a = _api(db, "h1.bank.test")
    db.add(ITAsset(tenant_id=TID, name="web1", asset_type="web"))
    db.commit()
    assert "api" in rr._ASSET_CATEGORIES
    assert [x.id for x in rr._apply_asset_categories(db.query(ITAsset), ITAsset, ["api"]).all()] == [a.id]


# ── claim + restart (pen-test review) ──

def test_a_job_the_reaper_failed_never_runs_but_the_next_one_starts(engine, db):
    a1, a2 = _api(db, "k1.bank.test"), _api(db, "k2.bank.test")
    SC.update_settings(db, TID, {"max_parallel": 1})
    SC.enqueue(db, TID, [a1.id, a2.id], "basic")
    started = []
    SC.dispatch(engine, TID, started.append)
    db.get(PentestScanJob, started[0]).status = "failed"              # the 45-min reaper got there first
    db.commit()
    ran = []
    runner.run_api_scan(engine, started[0], container_run=lambda *a, **k: ran.append(1) or {"stdout": ""},
                        start_next=started.append)
    db.expire_all()
    assert ran == [] and db.get(PentestScanJob, started[0]).status == "failed"
    assert len(started) == 2 and db.get(PentestScanJob, started[1]).asset_id == a2.id


def test_backend_restart_leaves_api_jobs_alone(engine, db, monkeypatch):
    import contextlib
    a = _api(db, "m1.bank.test")
    job = _job(db, a, "basic")
    job.status, job.created_at = "running", datetime.utcnow() - timedelta(hours=1)
    db.commit()
    import grc.db as gdb
    monkeypatch.setattr(gdb, "open_tenant_session", lambda slug: sessionmaker(bind=engine, expire_on_commit=False)())
    monkeypatch.setattr(gdb, "made_after_this_process_started", lambda t: False)
    svc.resume_inflight_scans("t")
    db.expire_all()
    assert db.get(PentestScanJob, job.id).status == "running"
