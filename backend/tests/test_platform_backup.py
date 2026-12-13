"""Administration → Backups: one archive with every database and every uploaded file, checksummed."""
import datetime as dt
import hashlib
import importlib.util
import json
import tarfile
from pathlib import Path

import pytest
from types import SimpleNamespace

from grc.modules.platform_backup import service


@pytest.fixture()
def bdir(tmp_path, monkeypatch):
    d = tmp_path / "backups"
    monkeypatch.setattr(service, "BACKUP_DIR", d)
    monkeypatch.setattr(service, "SPACE_MARGIN", 0)
    return d


def _fake_dump(url, out):
    Path(out).write_bytes(b"PGDMP fake dump of " + url.encode())


def _roots(tmp_path):
    a = tmp_path / "app" / "backend" / "uploads" / "evidence"
    b = tmp_path / "app" / "backend" / "grc" / "uploads" / "advisories"
    a.mkdir(parents=True, exist_ok=True); b.mkdir(parents=True, exist_ok=True)
    (a / "e1.pdf").write_bytes(b"evidence one")
    (b / "adv.pdf").write_bytes(b"advisory pdf")
    return [a.parent, b.parent]


def _run(tmp_path, **kw):
    st = service.start_backup(trigger="manual", by="admin@caiva.io")
    return service.run_backup(st["id"], dump=_fake_dump, dbs=[("cyber_master", "postgresql://u:p@h/cyber_master"),
                                                               ("cyber_ava", "postgresql://u:p@h/cyber_ava")],
                              roots=_roots(tmp_path), sizes=lambda url: 10,
                              refs=lambda dbs: {"e1.pdf": ["cyber_ava.grc_evidence.file_path#7"]}, **kw)


def test_archive_holds_every_database_and_file_with_matching_checksums(tmp_path, bdir):
    st = _run(tmp_path)
    assert st["status"] == "done" and st["file_count"] == 2 and st["linked_files"] == 1
    assert [d["name"] for d in st["databases"]] == ["cyber_master", "cyber_ava"]
    with tarfile.open(bdir / st["archive"]) as tar:
        m = json.load(tar.extractfile("manifest.json"))
        for d in m["databases"]:
            assert hashlib.sha256(tar.extractfile(d["path"]).read()).hexdigest() == d["sha256"]
        for f in m["files"]:
            assert hashlib.sha256(tar.extractfile("files/" + f["path"]).read()).hexdigest() == f["sha256"]
    ev = next(f for f in m["files"] if f["path"].endswith("e1.pdf"))
    assert ev["records"] == ["cyber_ava.grc_evidence.file_path#7"]
    assert ".env" in m["note"]
    assert not (bdir / service.LOCK).exists() and not list(bdir.glob(".*.work"))


def test_restore_script_verifies_the_archive_and_spots_damage(tmp_path, bdir):
    st = _run(tmp_path)
    spec = importlib.util.spec_from_file_location("restore", service.BACKEND_DIR / "scripts" / "restore_platform_backup.py")
    restore = importlib.util.module_from_spec(spec); spec.loader.exec_module(restore)
    with tarfile.open(bdir / st["archive"]) as tar:
        m = json.load(tar.extractfile("manifest.json"))
        assert restore.verify(tar, m) == 0
        m["files"][0]["sha256"] = "0" * 64
        assert restore.verify(tar, m) == 1
        out = tmp_path / "restored"
        restore.restore_files(tar, m, out)
    assert (out / m["files"][1]["path"]).read_bytes() in (b"evidence one", b"advisory pdf")


def test_only_one_backup_runs_at_a_time(tmp_path, bdir):
    service.start_backup(trigger="manual", by="a")
    with pytest.raises(service.AlreadyRunning):
        service.start_backup(trigger="manual", by="b")


def test_failed_dump_is_recorded_and_frees_the_slot(tmp_path, bdir):
    def boom(url, out):
        raise service.BackupError("pg_dump of cyber_ava failed: no password")
    st = service.start_backup(trigger="manual", by="a")
    st = service.run_backup(st["id"], dump=boom, dbs=[("cyber_ava", "postgresql://u:p@h/cyber_ava")], roots=[],
                            sizes=lambda url: 1, refs=lambda dbs: {})
    assert st["status"] == "failed" and "no password" in st["error"]
    assert not (bdir / service.LOCK).exists() and not list(bdir.glob("*.tar*"))
    service.start_backup(trigger="manual", by="b")   # the slot is free again


def test_not_enough_disk_space_fails_before_dumping(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "SPACE_MARGIN", 10 ** 18)
    called = []
    st = service.start_backup(trigger="manual", by="a")
    st = service.run_backup(st["id"], dump=lambda u, o: called.append(u), dbs=[("x", "postgresql://u:p@h/x")],
                            roots=[], sizes=lambda url: 1, refs=lambda dbs: {})
    assert st["status"] == "failed" and "disk space" in st["error"] and called == []


def test_a_redelivered_task_does_not_run_a_finished_backup_again(tmp_path, bdir):
    st = _run(tmp_path)
    again = service.run_backup(st["id"], dump=lambda u, o: pytest.fail("ran twice"))
    assert again["status"] == "done"


def test_only_the_newest_backups_are_kept(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "KEEP", 2)
    ids = []
    for _ in range(3):
        ids.append(_run(tmp_path)["id"])
    kept = [s["id"] for s in service.list_backups() if s["status"] == "done"]
    assert len(kept) == 2 and ids[0] not in kept
    assert not (bdir / f"{ids[0]}.tar").exists()


def test_daily_backup_is_due_once_per_day_and_catches_up(bdir, monkeypatch):
    monkeypatch.setattr(service, "DAILY_HOUR_UTC", 21)
    utc = dt.timezone.utc
    assert service.daily_due(dt.datetime(2026, 12, 12, 22, 0, tzinfo=utc))
    service._write_status({"id": "caiva-backup-20261212T210500Z-abcd", "status": "done",
                           "started_at": "2026-12-12T21:05:00+00:00", "updated_at": "2026-12-12T21:09:00+00:00"})
    assert not service.daily_due(dt.datetime(2026, 12, 12, 23, 0, tzinfo=utc))
    assert not service.daily_due(dt.datetime(2026, 12, 13, 20, 0, tzinfo=utc))
    assert service.daily_due(dt.datetime(2026, 12, 13, 21, 15, tzinfo=utc))
    assert service.daily_due(dt.datetime(2026, 12, 15, 9, 0, tzinfo=utc))   # server was down: catch up


def test_upload_roots_find_every_uploads_folder_once_and_skip_the_venv(tmp_path):
    base = tmp_path / "backend"
    for p in ("uploads/evidence", "backend/uploads/helpdesk", "grc/uploads/advisories", "venv/lib/uploads", "evidence"):
        (base / p).mkdir(parents=True)
    roots = {r.relative_to(base.resolve()).as_posix() for r in service.upload_roots([base])}
    assert roots == {"uploads", "backend/uploads", "grc/uploads", "evidence"}


def test_bad_backup_ids_are_refused(bdir):
    for bad in ("../../etc/passwd", "caiva-backup-x", ".running.lock", ""):
        with pytest.raises(service.BackupError):
            service.read_status(bad)


def test_a_backup_stuck_running_after_a_restart_shows_as_failed(bdir):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).isoformat(timespec="seconds")
    service._write_status({"id": "caiva-backup-20261212T010000Z-abcd", "status": "running", "started_at": old, "updated_at": old})
    (st,) = service.list_backups()
    assert st["status"] == "failed" and "restarted" in st["error"]


def test_only_the_operator_tenants_administrators_may_back_up(monkeypatch):
    from types import SimpleNamespace
    from grc.modules.platform_backup import router as R

    monkeypatch.setattr(R.service, "operator_tenant_slug", lambda: "ava")
    monkeypatch.setattr(R, "get_user_primary_tenant", lambda user, db: 1)

    class Q:
        def __init__(self, hit): self.hit = hit
        def join(self, *a, **k): return self
        def filter(self, *a, **k): return self
        def first(self): return (1,) if self.hit else None

    def db(hit): return SimpleNamespace(query=lambda *a, **k: Q(hit))
    req = lambda slug: SimpleNamespace(state=SimpleNamespace(tenant_slug=slug))
    user = SimpleNamespace(id=3)
    assert R._is_platform_admin(req("ava"), user, db(True))
    assert not R._is_platform_admin(req("ava"), user, db(False))      # operator tenant, not an Administrator
    assert not R._is_platform_admin(req("jsbl"), user, db(True))      # a bank's own Administrator
    paths = {r.path for r in R.router.routes}
    assert paths == {"/platform-backups/access", "/platform-backups", "/platform-backups/options",
                     "/platform-backups/{backup_id}", "/platform-backups/{backup_id}/download"}


def test_celery_registers_the_backup_tasks_and_the_daily_tick():
    from grc.celery_app import celery_app
    import grc.modules.platform_backup.tasks  # noqa: F401
    assert "grc.modules.platform_backup.tasks" in celery_app.conf.include
    tick = celery_app.conf.beat_schedule["platform-backup-daily-tick"]
    assert tick["task"] == "grc.modules.platform_backup.tasks.platform_backup_daily_tick"
    assert {"grc.modules.platform_backup.tasks.run_platform_backup",
            "grc.modules.platform_backup.tasks.platform_backup_daily_tick"} <= set(celery_app.tasks)


def _restore_module():
    spec = importlib.util.spec_from_file_location("restore", service.BACKEND_DIR / "scripts" / "restore_platform_backup.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def test_restore_refuses_paths_that_climb_out_and_odd_database_names(tmp_path, bdir, monkeypatch):
    st = _run(tmp_path)
    restore = _restore_module()
    with tarfile.open(bdir / st["archive"]) as tar:
        m = json.load(tar.extractfile("manifest.json"))
        evil = {**m, "files": [{**m["files"][0], "path": "backend/uploads/../../../etc/cron.d/x"}]}
        with pytest.raises(SystemExit):
            restore.restore_files(tar, evil, tmp_path / "out")
        evil_abs = {**m, "upload_roots": ["abs/srv/uploads"], "files": [{**m["files"][0], "path": "abs/etc/cron.d/x"}]}
        with pytest.raises(SystemExit):
            restore.restore_files(tar, evil_abs, restore.REPO_DIR)
        monkeypatch.setenv("MASTER_DATABASE_URL", "postgresql://u:p@localhost/cyber_master")
        monkeypatch.setattr(restore, "_admin_exec", lambda sql: pytest.fail("must refuse before any SQL"))
        args = SimpleNamespace(only="", suffix='"; DROP DATABASE x; --', compare=False)
        with pytest.raises(SystemExit):
            restore.restore_databases(tar, m, args)


def test_a_damaged_archive_is_caught_by_its_own_check(tmp_path, bdir):
    st = _run(tmp_path)
    path = bdir / st["archive"]
    service.verify_archive(path)
    raw = bytearray(path.read_bytes())
    i = raw.find(b"evidence one")
    raw[i] = ord("E")
    path.write_bytes(bytes(raw))
    with pytest.raises(service.BackupError):
        service.verify_archive(path)


def test_a_failed_daily_backup_is_not_retried_all_day(bdir, monkeypatch):
    monkeypatch.setattr(service, "DAILY_HOUR_UTC", 21)
    service._write_status({"id": "caiva-backup-20261212T210500Z-abcd", "status": "failed",
                           "started_at": "2026-12-12T21:05:00+00:00", "updated_at": "2026-12-12T21:06:00+00:00"})
    assert not service.daily_due(dt.datetime(2026, 12, 12, 23, 0, tzinfo=dt.timezone.utc))
    assert service.daily_due(dt.datetime(2026, 12, 13, 21, 0, tzinfo=dt.timezone.utc))


def test_error_text_shown_on_the_page_has_no_credentials_or_server_address():
    raw = ('pg_dump: error: connection to server at "10.0.0.5", port 5432 failed: '
           'FATAL: password authentication failed for user "grc_app" postgresql://grc_app:s3cret@db/cyber_ava password=hunter2')
    out = service.redact(raw)
    assert "s3cret" not in out and "hunter2" not in out and "10.0.0.5" not in out


def test_a_late_run_does_not_free_a_newer_backups_slot(bdir):
    st = service.start_backup(trigger="manual", by="a")
    service.release_lock("caiva-backup-20261201T000000Z-0000")   # someone else's id
    with pytest.raises(service.AlreadyRunning):
        service.start_backup(trigger="manual", by="b")
    service.release_lock(st["id"])
    service.start_backup(trigger="manual", by="b")



def _choose(tmp_path, only, files):
    st = service.start_backup(trigger="manual", by="a", only=only, files=files)
    return service.run_backup(st["id"], dump=_fake_dump, dbs=[("cyber_master", "postgresql://u:p@h/cyber_master"),
                                                              ("cyber_jsbl", "postgresql://u:p@h/cyber_jsbl")],
                              roots=_roots(tmp_path), sizes=lambda url: 10, refs=lambda dbs: {})


def test_backing_up_only_the_chosen_bank_without_files(tmp_path, bdir):
    st = _choose(tmp_path, ["cyber_jsbl"], False)
    assert st["status"] == "done" and st["scope"] == "partial" and st["progress"] == 100
    assert [d["name"] for d in st["databases"]] == ["cyber_jsbl"] and st["file_count"] == 0
    assert "seconds" in st["databases"][0]
    with tarfile.open(bdir / st["archive"]) as tar:
        names = tar.getnames()
    assert "db/cyber_jsbl.dump" in names and "db/cyber_master.dump" not in names
    assert not any(n.startswith("files/") for n in names)


def test_files_only_backup_and_nothing_chosen_is_refused(tmp_path, bdir):
    st = _choose(tmp_path, [], True)
    assert st["status"] == "done" and st["databases"] == [] and st["file_count"] == 2
    with pytest.raises(service.BackupError):
        service.start_backup(trigger="manual", by="a", only=[], files=False)


def test_partial_backups_never_push_out_the_last_full_one(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "KEEP", 2)
    full = _run(tmp_path)["id"]
    for _ in range(3):
        _choose(tmp_path, ["cyber_jsbl"], False)
    kept = {s["id"]: s["scope"] for s in service.list_backups() if s["status"] == "done"}
    assert full in kept and list(kept.values()).count("partial") == 2


def test_the_api_refuses_a_database_that_does_not_exist(monkeypatch, bdir):
    from fastapi import HTTPException
    from grc.modules.platform_backup import router as R
    monkeypatch.setattr(R.service, "databases", lambda: [("cyber_master", "x"), ("cyber_jsbl", "y")])
    user = SimpleNamespace(email="a@b", username="a")
    with pytest.raises(HTTPException) as e:
        R.start_platform_backup(SimpleNamespace(), R.BackupChoice(databases=["cyber_other"]), user, None)
    assert e.value.status_code == 400
