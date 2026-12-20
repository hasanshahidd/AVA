"""The daily bulk enrich / MSRC tasks: they commit per row (the old server cursor died on that), take never-synced and
oldest-synced rows first, stop cleanly at their time budget so the next day continues, and let Celery's soft limit through."""
from datetime import datetime, timedelta

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from grc.models import Tenant, Vulnerability
from grc.tasks import vulnerabilities as vt
from tests.pg_scratch import scratch_session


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
        assert vt.bulk_enrich_open_vulns.run("ava", db=db, budget_seconds=0) == {
            "status": "ok", "total": 30, "done": 0, "enriched": 0, "failed": 0, "stopped_early": True}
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
            vuln.psirt_synced_at = datetime(2026, 12, 20); db.commit()
            return {"errors": ["not_a_microsoft_cve"] if vuln.vuln_id == "V-1" else []}
        monkeypatch.setattr("grc.modules.vuln_management.patch_intel.sync_patch_intel", sync)
        assert pt.bulk_sync_msrc.run("ava", db=db, budget_seconds=0)["stopped_early"]
        out = pt.bulk_sync_msrc.run("ava", db=db)
        assert out == {"status": "ok", "total": 5, "done": 5, "synced": 4, "non_microsoft": 1, "failed": 0,
                       "stopped_early": False}
