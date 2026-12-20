"""A failed backup reaches the bank's Administrators as a bell (and e-mail when mail is on), not only the Backups page."""
import grc.db
from grc.models import GRCUser, Role, Tenant, UserRole, WorkflowNotification
from grc.modules.platform_backup import service, tasks
from tests.pg_scratch import scratch_session


class _Kept:  # the task closes its session; keep the scratch one open for the asserts
    def __init__(self, db): self._db = db
    def __getattr__(self, k): return getattr(self._db, k)
    def close(self): pass


def test_a_failed_backup_alerts_active_administrators_only(monkeypatch):
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="Bank A", slug="ava", settings={})); db.flush()
        admin_role, viewer_role = Role(name="Administrator", tenant_id=1), Role(name="Viewer", tenant_id=1)
        admin, gone, viewer = (GRCUser(username=u, email=f"{u}@bank.test") for u in ("admin", "gone", "viewer"))
        gone.is_active = False
        db.add_all([admin_role, viewer_role, admin, gone, viewer]); db.flush()
        db.add_all([UserRole(user_id=admin.id, role_id=admin_role.id, tenant_id=1),
                    UserRole(user_id=gone.id, role_id=admin_role.id, tenant_id=1),
                    UserRole(user_id=viewer.id, role_id=viewer_role.id, tenant_id=1)])
        db.commit()
        monkeypatch.setattr(grc.db, "open_tenant_session", lambda slug: _Kept(db))
        monkeypatch.setattr(service, "read_status", lambda tenant, bid: {"id": bid, "status": "queued"})
        monkeypatch.setattr(service, "run_backup", lambda tenant, bid: {
            "id": bid, "status": "failed", "trigger": "daily", "started_at": "2026-12-19T21:00:00+00:00",
            "error": "Not enough disk space for the backup."})

        assert tasks.run_platform_backup("ava", "b1")["status"] == "failed"

        rows = db.query(WorkflowNotification).all()
        assert [r.user_id for r in rows] == [admin.id]
        assert rows[0].notification_type == "error" and "daily backup failed" in rows[0].subject
        assert "Not enough disk space" in rows[0].message


def test_a_backup_that_worked_alerts_nobody(monkeypatch):
    called = []
    monkeypatch.setattr(service, "read_status", lambda tenant, bid: {"id": bid, "status": "queued"})
    monkeypatch.setattr(service, "run_backup", lambda tenant, bid: {"id": bid, "status": "done"})
    monkeypatch.setattr(tasks, "alert_failed", lambda *a: called.append(a))
    assert tasks.run_platform_backup("ava", "b1")["status"] == "done" and called == []


def test_a_backup_whose_worker_died_is_stored_failed_and_alerted_once(tmp_path, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(service, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(service, "active_tenants", lambda: ["ava"])
    monkeypatch.setattr(service, "daily_due", lambda tenant: False)
    st = service.start_backup("ava", trigger="daily", by="Daily schedule")   # queued, then the worker dies
    later = service._now() + dt.timedelta(seconds=service.STALE_SECONDS + 60)
    monkeypatch.setattr(service, "_now", lambda: later)
    alerted = []
    monkeypatch.setattr(tasks, "alert_failed", lambda tenant, s: alerted.append((tenant, s["id"], s["status"])))

    tasks.platform_backup_daily_tick()
    tasks.platform_backup_daily_tick()

    assert alerted == [("ava", st["id"], "failed")]
    assert service.read_status("ava", st["id"])["status"] == "failed"


def test_a_redelivered_message_of_an_already_failed_backup_alerts_nobody(monkeypatch):
    stored = {"id": "b1", "status": "failed", "error": "The backup stopped (its worker was restarted). Start a new one."}
    monkeypatch.setattr(service, "read_status", lambda tenant, bid: stored)
    monkeypatch.setattr(service, "run_backup", lambda tenant, bid: stored)   # run_backup hands the stored status back
    called = []
    monkeypatch.setattr(tasks, "alert_failed", lambda *a: called.append(a))
    assert tasks.run_platform_backup("ava", "b1")["status"] == "failed" and called == []
