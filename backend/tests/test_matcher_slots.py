"""At most N package-matcher containers at once; waiting is shown as waiting, never as failed or as a clean result."""
import threading
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from grc.models import Base, ITAsset, PentestScanJob, Tenant
from grc.modules.pentest import matcher_slots as ms
from grc.modules.pentest import service as pt
from grc.routers import agents_router as ar

OLD = datetime.utcnow() - timedelta(minutes=10)       # before this process started
RECON = {"recon": {"os_family": "linux", "packages": [
    {"name": "openssl", "version": "3.0.2", "source_package": "openssl", "source_version": "3.0.2"}]}}


@pytest.mark.parametrize("raw, size", [("", 2), ("0", 2), ("-1", 2), ("two", 2), ("1", 1), (" 3 ", 3)])
def test_the_setting(raw, size):
    assert ms.configured_size(raw) == size


def _wait(check, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_a_slot_comes_back_after_an_error_and_is_counted_once_per_thread():
    slots = ms.MatcherSlots(1)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            with slots.around_container():
                raise RuntimeError("killed")
    slots.take(job=True)
    with slots.around_container():          # the job's own container: no second slot, no deadlock
        pass
    assert slots._used == 1
    slots.give()
    slots.give()                            # a second one in a `finally` does no harm
    assert slots._used == 0


def test_a_scan_underway_goes_first_but_a_waiting_agent_gets_its_turn():
    slots, order, threads = ms.MatcherSlots(1), [], []
    slots.take()

    def run(name, job):
        slots.take(job=job)
        order.append(name)
        slots.give()
    for i, (name, job) in enumerate([("agent", True)] + [("scan", False)] * 6):
        threads.append(threading.Thread(target=run, args=(name, job)))
        threads[-1].start()
        assert _wait(lambda: len(slots._jobs) + len(slots._scans) == i + 1)
    slots.give()
    for t in threads:
        t.join(10)
    assert order == ["scan"] * 4 + ["agent"] + ["scan"] * 2 and slots._used == 0


@pytest.fixture()
def fleet(tmp_path, monkeypatch):
    """10 hosts with an agent, a real connection pool, and a matcher that holds its container until `release`."""
    engine = create_engine(f"sqlite:///{tmp_path}/t.db", poolclass=QueuePool, pool_size=20,
                           connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine)
    Sess = sessionmaker(bind=engine)
    with Sess() as db:
        db.add(Tenant(id=1, name="T", slug="t"))
        for i in range(1, 11):
            db.add(ITAsset(id=i, tenant_id=1, name=f"h{i}", asset_type="server", host_name=f"h{i}",
                           os_version="Ubuntu 22.04.5 LTS", platform_properties=RECON))
        db.commit()
    state = {"now": 0, "most": 0, "ran": 0, "release": threading.Event()}
    lock = threading.Lock()

    def container(*a, **k):
        with lock:
            state["now"] += 1
            state["ran"] += 1
            state["most"] = max(state["most"], state["now"])
        state["release"].wait(30)
        with lock:
            state["now"] -= 1
        return {"stdout": "", "error": "killed"}
    monkeypatch.setattr(pt, "_lane_container_run", container)
    monkeypatch.setattr(pt, "_agent_wesng_findings", lambda *a: 0)
    monkeypatch.setattr(pt, "_ensure_scan_job_columns", lambda db: None)
    for name in ("_enrich_cve_metadata", "_arm_cve_signals", "_arm_service_version_signals", "llm_classify"):
        monkeypatch.setattr(pt, name, lambda *a, **k: None)
    monkeypatch.setattr(ms, "slots", ms.MatcherSlots(2))
    yield engine, Sess, state
    state["release"].set()


def _rows(Sess):
    with Sess() as db:
        return [(j.status, j.stage, j.started_at) for j in db.query(PentestScanJob).order_by(PentestScanJob.id)]


@pytest.mark.parametrize("path", ["first report", "rescan"])
def test_ten_agents_at_once(fleet, path):
    engine, Sess, state = fleet
    for i in range(1, 11):
        if path == "first report":
            ar._auto_vuln_first_scan(engine, 1, i)
        else:
            with Sess() as db:
                pt.start_scan(db, tenant_id=1, asset_id=i, target=f"h{i}", lane="internal", find_mcp="hexstrike", credentialed=False)
    waiting = lambda: [r for r in _rows(Sess) if r[:2] == ("queued", ms.WAITING)]
    assert _wait(lambda: state["now"] == 2 and len(waiting()) == 8)
    assert all(r[2] is None for r in waiting())                       # not started, so no time limit runs
    assert _wait(lambda: engine.pool.checkedout() == 0), "a waiting or running matcher holds a database connection"
    with Sess() as db:                                                # an hour later: still waiting, not failed
        for j in db.query(PentestScanJob).filter(PentestScanJob.stage == ms.WAITING):
            j.created_at = datetime.utcnow() - timedelta(minutes=pt.SCAN_WALLCLOCK_CEILING_MIN + 60)
        db.commit()
        assert pt.reconcile_zombie_scans(db) == 0
    assert len(waiting()) == 8
    state["release"].set()
    assert _wait(lambda: [r[0] for r in _rows(Sess)] == ["done"] * 10)
    assert state["most"] == 2 and state["ran"] == 10
    assert _wait(lambda: ms.slots._used == 0)


def test_a_host_deleted_while_it_waits_gives_the_slot_back(fleet):
    engine, Sess, state = fleet
    ms.slots.take()
    ms.slots._used += 1                                               # both slots busy
    ar._auto_vuln_first_scan(engine, 1, 1)
    assert _wait(lambda: ms.slots._jobs)
    with Sess() as db:
        db.delete(db.get(ITAsset, 1))
        db.commit()
    ms.slots.give()
    assert _wait(lambda: _rows(Sess)[0][0] == "failed") and state["ran"] == 0
    assert _wait(lambda: ms.slots._used == 1)


def test_after_a_restart_only_what_never_started_runs_again_and_only_once(fleet, monkeypatch):
    engine, Sess, state = fleet
    import grc.db
    monkeypatch.setattr(grc.db, "open_tenant_session", lambda slug: Sess())
    monkeypatch.setattr(grc.db, "PROCESS_STARTED_AT", datetime.utcnow())
    with Sess() as db:
        db.add(ITAsset(id=20, tenant_id=1, name="no agent", asset_type="server"))
        for id_, asset, status, stage in ((1, 1, "queued", ms.WAITING),          # an agent host that still waited
                                          (2, 2, "running", "host-cve"),         # one whose scan had started
                                          (3, 20, "queued", ms.WAITING),         # a host without an agent report
                                          (4, 3, "queued", ms.WAITING), (5, 3, "queued", ms.WAITING)):     # two of one host
            db.add(PentestScanJob(id=id_, tenant_id=1, asset_id=asset, target="x", lane="host", find_mcp="agent",
                                  status=status, stage=stage, created_at=OLD, started_at=OLD if status == "running" else None))
        db.commit()
    state["release"].set()
    for _ in range(2):                                                # two backend processes start
        pt.resume_inflight_scans("t")
    assert _wait(lambda: [j[0] for j in _rows(Sess)] == ["done", "failed", "failed", "failed", "done"]), _rows(Sess)
    assert _wait(lambda: ms.slots._used == 0) and state["ran"] == 2 and state["most"] <= 2
    with Sess() as db:
        assert "newer scan" in db.get(PentestScanJob, 4).error


def test_a_job_one_process_took_from_the_queue_is_not_failed_by_the_next_one(fleet, monkeypatch):
    engine, Sess, state = fleet
    import grc.db
    monkeypatch.setattr(grc.db, "open_tenant_session", lambda slug: Sess())
    monkeypatch.setattr(grc.db, "PROCESS_STARTED_AT", datetime.utcnow())
    with Sess() as db:
        db.add(PentestScanJob(id=1, tenant_id=1, asset_id=1, target="x", lane="host", find_mcp="agent", status="queued",
                              stage=ms.WAITING, created_at=OLD))
        db.add(PentestScanJob(id=2, tenant_id=1, asset_id=2, target="x", lane="host", find_mcp="agent", status="running",
                              stage="host-cve", created_at=OLD, started_at=OLD))
        db.commit()
    pt.resume_inflight_scans("t")                       # process A
    assert _wait(lambda: state["now"] == 1)
    pt.resume_inflight_scans("t")                       # process B, a moment later
    pt._run_scan_job(engine, 1)                         # and even if B had already taken it from its own list
    assert [r[0] for r in _rows(Sess)] == ["running", "failed"] and state["ran"] == 1
    state["release"].set()
    assert _wait(lambda: [r[0] for r in _rows(Sess)] == ["done", "failed"] and ms.slots._used == 0)


@pytest.mark.parametrize("newer, older", [("queued", "failed"), ("done", "failed"), ("failed", "done")])
def test_after_a_restart_an_older_waiting_scan_only_gives_way_to_one_that_counts(fleet, monkeypatch, newer, older):
    engine, Sess, state = fleet
    import grc.db
    monkeypatch.setattr(grc.db, "open_tenant_session", lambda slug: Sess())
    monkeypatch.setattr(grc.db, "PROCESS_STARTED_AT", datetime.utcnow())
    with Sess() as db:
        db.add(PentestScanJob(id=1, tenant_id=1, asset_id=1, target="x", lane="host", find_mcp="agent", status="queued", stage=ms.WAITING,
                              created_at=OLD))
        db.add(PentestScanJob(id=2, tenant_id=1, asset_id=1, target="x", lane="host", find_mcp="agent", status=newer, created_at=OLD,
                              stage=ms.WAITING if newer == "queued" else "done"))
        db.commit()
    state["release"].set()
    pt.resume_inflight_scans("t")
    assert _wait(lambda: [j[0] for j in _rows(Sess)] == [older, "done" if newer == "queued" else newer]), _rows(Sess)
    assert _wait(lambda: ms.slots._used == 0)


def test_a_job_left_waiting_for_days_by_a_dead_worker_is_closed(fleet):
    _, Sess, _ = fleet
    with Sess() as db:
        for id_, days in ((1, 1), (2, pt.MATCHER_WAIT_MAX_DAYS + 1)):
            db.add(PentestScanJob(id=id_, tenant_id=1, asset_id=id_, status="queued", stage=ms.WAITING,
                                  created_at=datetime.utcnow() - timedelta(days=days)))
        db.commit()
        assert pt.reconcile_zombie_scans(db) == 1 and db.get(PentestScanJob, 1).status == "queued"


def test_one_waiting_job_is_run_by_one_process_only(fleet):
    _, Sess, _ = fleet
    with Sess() as db:
        db.add(PentestScanJob(id=1, tenant_id=1, asset_id=1, status="queued", stage=ms.WAITING))
        db.commit()
    got = []

    def process():
        with Sess() as db:
            got.append(pt.wait_for_matcher(db, 1, "host-cve"))
            time.sleep(0.2)
            ms.slots.give()
    threads = [threading.Thread(target=process) for _ in range(5)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(got) == [False] * 4 + [True] and ms.slots._used == 0
