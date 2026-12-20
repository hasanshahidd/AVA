"""The daily bulk enrich / MSRC tasks: they commit per row (the old server cursor died on that), take never-synced and
oldest-synced rows first, stop cleanly at their time budget so the next day continues, and let Celery's soft limit through."""
from datetime import datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from grc.models import Tenant, Vulnerability
from grc.tasks import vulnerabilities as vt
from tests.pg_scratch import scratch_session


@pytest.fixture(autouse=True)
def queued(monkeypatch):
    """Follow-up passes are recorded, never sent to a broker."""
    from grc.tasks import patch_intel as pt
    got = []
    for task in (vt.bulk_enrich_open_vulns, pt.bulk_sync_msrc):
        monkeypatch.setattr(task, "apply_async", lambda kwargs=None, _t=task.name, **kw: got.append((_t, kwargs)))
    return got


def _register(db, n):
    db.add(Tenant(id=1, name="Bank A", slug="ava", settings={})); db.flush()
    old = datetime(2026, 1, 1)
    rows = [Vulnerability(tenant_id=1, vuln_id=f"V-{i}", title=str(i), severity="high", cve_id=f"CVE-2026-{i:04d}",
                          status="open", nvd_last_synced_at=None if i % 3 == 0 else old + timedelta(days=i))
            for i in range(1, n + 1)]
    db.add_all(rows); db.commit()
    return rows


def _fake_enrich(seen):
    def enrich(vuln, db):
        seen.append(vuln.vuln_id)
        vuln.nvd_last_synced_at = datetime(2026, 12, 20) + timedelta(seconds=len(seen))
        db.commit()   # what the real enrich does per row
    return enrich


def test_every_open_row_is_walked_never_synced_first_then_oldest(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 450)
        seen = []
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", _fake_enrich(seen))
        out = vt.bulk_enrich_open_vulns.run("ava", db=db)
        assert out["done"] == out["total"] == 450 and not out["stopped_early"]
        never = [f"V-{i}" for i in range(3, 451, 3)]
        assert seen[:len(never)] == never and seen[len(never)] == "V-1" and len(set(seen)) == 450


def test_a_spent_budget_stops_cleanly_and_the_next_run_continues(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 30)
        seen = []
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", _fake_enrich(seen))
        assert vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=0, passes_left=0) == {
            "status": "ok", "total": 30, "done": 0, "enriched": 0, "failed": 0, "stopped_early": True,
            "next_pass_queued": False}
        tick = iter(range(10_000))
        monkeypatch.setattr(vt.time, "monotonic", lambda: next(tick))   # each row costs one "second"
        first = vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=11)
        assert first["done"] == 10 and first["stopped_early"]
        done_first = set(seen)
        seen.clear()
        second = vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=21)
        assert second["done"] == 20 and set(seen[:20]).isdisjoint(done_first)   # the rows not done come first


def test_celerys_soft_time_limit_is_not_swallowed(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 3)

        def stuck(vuln, db):
            raise SoftTimeLimitExceeded()
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", stuck)
        with pytest.raises(SoftTimeLimitExceeded):
            vt.bulk_enrich_open_vulns.run("ava", db=db)


def test_a_failing_row_is_counted_and_the_rest_still_run(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 6)
        seen = []
        good = _fake_enrich(seen)

        def flaky(vuln, db):
            if vuln.vuln_id == "V-3":
                raise RuntimeError("NVD down")
            good(vuln, db)
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", flaky)
        out = vt.bulk_enrich_open_vulns.run("ava", db=db)
        assert out["failed"] == 1 and out["enriched"] == 5 and out["done"] == 6


def test_the_msrc_sync_uses_the_same_walk(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 5)
        from grc.tasks import patch_intel as pt
        calls = []

        def sync(vuln, db):
            calls.append(vuln.vuln_id)
            if vuln.vuln_id == "V-2":   # network error: no stamp, no raise
                return {"errors": ["msrc_unavailable"]}
            vuln.psirt_synced_at = datetime(2026, 12, 20); db.commit()
            return {"errors": ["not_a_microsoft_cve"] if vuln.vuln_id == "V-1" else []}
        monkeypatch.setattr("grc.modules.vuln_management.patch_intel.sync_patch_intel", sync)
        assert pt.bulk_sync_msrc.run("ava", db=db, budget_seconds=0)["stopped_early"]
        out = pt.bulk_sync_msrc.run("ava", db=db)
        assert out == {"status": "ok", "total": 5, "done": 5, "synced": 3, "non_microsoft": 1,
                       "msrc_unavailable": 1, "failed": 0,
                       "stopped_early": False, "next_pass_queued": False}


def test_a_pass_that_stops_early_queues_exactly_one_more_with_one_pass_less(monkeypatch, queued):
    with scratch_session(full_schema=True) as db:
        _register(db, 5)
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", _fake_enrich([]))
        out = vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=0, passes_left=4)
        assert out["next_pass_queued"] and queued == [
            ("grc.tasks.vulnerabilities.bulk_enrich_open_vulns",
             {"tenant_slug": "ava", "only_with_cve": True, "passes_left": 3})]


def test_no_pass_is_queued_when_none_are_left_or_the_walk_finished(monkeypatch, queued):
    with scratch_session(full_schema=True) as db:
        _register(db, 5)
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", _fake_enrich([]))
        assert not vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=0, passes_left=0)["next_pass_queued"]
        assert not vt.bulk_enrich_open_vulns.run("ava", db=db)["next_pass_queued"]   # finished
        assert queued == []


def test_a_real_failed_flush_and_a_row_deleted_meanwhile_do_not_kill_the_job(monkeypatch):
    with scratch_session(full_schema=True) as db:
        _register(db, 6)
        seen = []
        good = _fake_enrich(seen)

        def bad(vuln, db):
            if vuln.vuln_id == "V-3":        # a real failed flush: status is varchar(50)
                vuln.status = "x" * 60
                db.commit()
            if vuln.vuln_id == "V-6":        # deleted by someone else while the job ran
                db.execute(Vulnerability.__table__.delete().where(Vulnerability.id == vuln.id)); db.commit()
                vuln.title                   # expired + gone -> ObjectDeletedError
            good(vuln, db)
        monkeypatch.setattr("grc.modules.vuln_management.enrichment.enrich_vulnerability", bad)
        ids = {v.vuln_id: v.id for v in db.query(Vulnerability)}
        out = vt.bulk_enrich_open_vulns.run("ava", db=db)
        assert out["failed"] == 2 and out["enriched"] == 4 and out["done"] == 6
        assert sorted(seen) == ["V-1", "V-2", "V-4", "V-5"]
        assert db.query(Vulnerability).filter_by(id=ids["V-3"]).one().status == "open"   # rolled back, not lost
