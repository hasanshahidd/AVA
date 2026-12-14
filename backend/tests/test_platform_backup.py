"""Administration → Backups: ONE bank's own data + the files its records point to, checksummed — never another bank's."""
import datetime as dt
import hashlib
import importlib.util
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from grc.modules.platform_backup import service

T = "ava"
OWN_DB = ("cyber_ava", "postgresql://u:p@h/cyber_ava")
OTHERS = [("cyber_jsbl", "postgresql://u:p@h/cyber_jsbl")]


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
    (a / "e1.pdf").write_bytes(b"evidence one")         # ava's
    (b / "adv.pdf").write_bytes(b"advisory pdf")        # ava's
    (a / "jsbl.pdf").write_bytes(b"another bank")       # jsbl's
    (a / "orphan.pdf").write_bytes(b"nobody's")         # no bank's record points to it
    return [a.parent, b.parent]


def _refs(dbs):
    names = {n for n, _ in dbs}
    out = {}
    if "cyber_ava" in names:
        out.update({"e1.pdf": ["cyber_ava.grc_evidence.file_path#7"], "adv.pdf": ["cyber_ava.grc_advisories.file_path#2"]})
    if "cyber_jsbl" in names:
        out.update({"jsbl.pdf": ["cyber_jsbl.grc_evidence.file_path#1"]})
    return out


def _go(tmp_path, tenant=T, data=True, files=True, **kw):
    st = service.start_backup(tenant, trigger="manual", by="admin@caiva.io", data=data, files=files)
    args = dict(dump=_fake_dump, db=OWN_DB, others=OTHERS, roots=_roots(tmp_path), sizes=lambda url: 10, refs=_refs)
    return service.run_backup(tenant, st["id"], **{**args, **kw})


def test_archive_holds_only_this_banks_data_and_files_with_matching_checksums(tmp_path, bdir):
    st = _go(tmp_path)
    assert st["status"] == "done" and st["tenant"] == T and st["file_count"] == 2 and st["linked_files"] == 2
    assert [d["name"] for d in st["databases"]] == ["cyber_ava"]
    assert (bdir / T / st["archive"]).is_file()
    with tarfile.open(bdir / T / st["archive"]) as tar:
        names = tar.getnames()
        m = json.load(tar.extractfile("manifest.json"))
        for d in m["databases"]:
            assert hashlib.sha256(tar.extractfile(d["path"]).read()).hexdigest() == d["sha256"]
        for f in m["files"]:
            assert hashlib.sha256(tar.extractfile("files/" + f["path"]).read()).hexdigest() == f["sha256"]
    assert m["tenant"] == T and ".env" in m["note"]
    assert not any("jsbl" in n or "orphan" in n or "master" in n for n in names)   # never another bank's, nor nobody's
    assert not (bdir / T / service.LOCK).exists() and not list((bdir / T).glob(".*.work"))


def test_a_file_named_by_another_banks_records_too_is_left_out(tmp_path, bdir):
    def shared(dbs):
        return {**_refs(dbs), "e1.pdf": ["x"]}
    st = _go(tmp_path, refs=shared)
    assert st["file_count"] == 1   # e1.pdf is claimed by jsbl as well -> not in ava's backup


def test_banks_never_see_each_others_backups(tmp_path, bdir):
    st = _go(tmp_path)
    assert service.list_backups("jsbl") == []
    assert service.read_status("jsbl", st["id"]) is None and service.archive_path("jsbl", st["id"]) is None
    assert service.archive_path(T, st["id"]) is not None


def test_restore_script_verifies_the_archive_and_spots_damage(tmp_path, bdir):
    st = _go(tmp_path)
    restore = _restore_module()
    with tarfile.open(bdir / T / st["archive"]) as tar:
        m = json.load(tar.extractfile("manifest.json"))
        assert restore.verify(tar, m) == 0
        m["files"][0]["sha256"] = "0" * 64
        assert restore.verify(tar, m) == 1
        out = tmp_path / "restored"
        restore.restore_files(tar, m, out)
    assert (out / m["files"][1]["path"]).read_bytes() in (b"evidence one", b"advisory pdf")


def test_one_backup_at_a_time_per_bank_but_banks_do_not_block_each_other(tmp_path, bdir):
    service.start_backup(T, trigger="manual", by="a")
    with pytest.raises(service.AlreadyRunning):
        service.start_backup(T, trigger="manual", by="b")
    service.start_backup("jsbl", trigger="manual", by="c")


def test_failed_dump_is_recorded_and_frees_the_slot(tmp_path, bdir):
    def boom(url, out):
        raise service.BackupError("pg_dump of cyber_ava failed: no password")
    st = _go(tmp_path, dump=boom, files=False)
    assert st["status"] == "failed" and "no password" in st["error"]
    assert not (bdir / T / service.LOCK).exists() and not list((bdir / T).glob("*.tar*"))
    service.start_backup(T, trigger="manual", by="b")   # the slot is free again


def test_not_enough_disk_space_fails_before_dumping(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "SPACE_MARGIN", 10 ** 18)
    called = []
    st = _go(tmp_path, dump=lambda u, o: called.append(u))
    assert st["status"] == "failed" and "disk space" in st["error"] and called == []


def test_a_redelivered_task_does_not_run_a_finished_backup_again(tmp_path, bdir):
    st = _go(tmp_path)
    again = service.run_backup(T, st["id"], dump=lambda u, o: pytest.fail("ran twice"))
    assert again["status"] == "done"


def test_only_the_newest_backups_are_kept(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "KEEP", 2)
    ids = [_go(tmp_path)["id"] for _ in range(3)]
    kept = [s["id"] for s in service.list_backups(T) if s["status"] == "done"]
    assert len(kept) == 2 and ids[0] not in kept
    assert not (bdir / T / f"{ids[0]}.tar").exists()


def _status(tenant, bid, status, started, updated):
    service._write_status({"id": bid, "tenant": tenant, "status": status, "started_at": started, "updated_at": updated})


def test_daily_backup_is_due_once_per_day_per_bank_and_catches_up(bdir, monkeypatch):
    monkeypatch.setattr(service, "DAILY_HOUR_UTC", 21)
    utc = dt.timezone.utc
    assert service.daily_due(T, dt.datetime(2026, 12, 12, 22, 0, tzinfo=utc))
    _status(T, "caiva-backup-20261212T210500Z-abcd", "done", "2026-12-12T21:05:00+00:00", "2026-12-12T21:09:00+00:00")
    assert not service.daily_due(T, dt.datetime(2026, 12, 12, 23, 0, tzinfo=utc))
    assert service.daily_due("jsbl", dt.datetime(2026, 12, 12, 23, 0, tzinfo=utc))   # ava's backup is not jsbl's
    assert not service.daily_due(T, dt.datetime(2026, 12, 13, 20, 0, tzinfo=utc))
    assert service.daily_due(T, dt.datetime(2026, 12, 13, 21, 15, tzinfo=utc))
    assert service.daily_due(T, dt.datetime(2026, 12, 15, 9, 0, tzinfo=utc))   # server was down: catch up


def test_the_daily_tick_backs_up_each_bank_separately(bdir, monkeypatch):
    from grc.modules.platform_backup import tasks
    queued = []
    monkeypatch.setattr(service, "active_tenants", lambda: ["ava", "jsbl"])
    monkeypatch.setattr(tasks.run_platform_backup, "apply_async", lambda args, queue: queued.append(tuple(args)))
    assert tasks.platform_backup_daily_tick()["started"] == ["ava", "jsbl"]
    assert [t for t, _ in queued] == ["ava", "jsbl"] and all(service.read_status(t, i) for t, i in queued)


def test_upload_roots_find_every_uploads_folder_once_and_skip_the_venv(tmp_path):
    base = tmp_path / "backend"
    for p in ("uploads/evidence", "backend/uploads/helpdesk", "grc/uploads/advisories", "venv/lib/uploads", "evidence"):
        (base / p).mkdir(parents=True)
    roots = {r.relative_to(base.resolve()).as_posix() for r in service.upload_roots([base])}
    assert roots == {"uploads", "backend/uploads", "grc/uploads", "evidence"}


def test_bad_backup_ids_and_tenants_are_refused(bdir):
    for bad in ("../../etc/passwd", "caiva-backup-x", ".running.lock", ""):
        with pytest.raises(service.BackupError):
            service.read_status(T, bad)
    for bad in ("../ava", "", "a/b", ".."):
        with pytest.raises(service.BackupError):
            service.list_backups(bad)


def test_a_backup_stuck_running_after_a_restart_shows_as_failed(bdir):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).isoformat(timespec="seconds")
    _status(T, "caiva-backup-20261212T010000Z-abcd", "running", old, old)
    (st,) = service.list_backups(T)
    assert st["status"] == "failed" and "restarted" in st["error"]


def test_any_banks_own_administrators_may_back_up_that_bank_only(monkeypatch):
    from grc.modules.platform_backup import router as R
    monkeypatch.setattr(R, "get_user_primary_tenant", lambda user, db: 1)

    class Q:
        def __init__(self, hit): self.hit = hit
        def join(self, *a, **k): return self
        def filter(self, *a, **k): return self
        def first(self): return (1,) if self.hit else None

    def db(hit): return SimpleNamespace(query=lambda *a, **k: Q(hit))
    req = lambda slug: SimpleNamespace(state=SimpleNamespace(tenant_slug=slug))
    user = SimpleNamespace(id=3)
    assert R._tenant_admin_slug(req("ava"), user, db(True)) == "ava"
    assert R._tenant_admin_slug(req("jsbl"), user, db(True)) == "jsbl"     # a bank's own Administrator -> its own bank
    assert R._tenant_admin_slug(req("ava"), user, db(False)) is None      # not an Administrator
    assert R._tenant_admin_slug(req(None), user, db(True)) is None        # no bank on the request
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


def test_an_old_single_argument_task_message_does_nothing(bdir):
    from grc.modules.platform_backup import tasks
    assert tasks.run_platform_backup.run("caiva-backup-20261212T210500Z-abcd")["status"] == "skipped"


def _restore_module():
    spec = importlib.util.spec_from_file_location("restore", service.BACKEND_DIR / "scripts" / "restore_platform_backup.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def test_restore_refuses_paths_that_climb_out_and_odd_database_names(tmp_path, bdir, monkeypatch):
    st = _go(tmp_path)
    restore = _restore_module()
    with tarfile.open(bdir / T / st["archive"]) as tar:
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
    st = _go(tmp_path)
    path = bdir / T / st["archive"]
    service.verify_archive(path)
    raw = bytearray(path.read_bytes())
    i = raw.find(b"evidence one")
    raw[i] = ord("E")
    path.write_bytes(bytes(raw))
    with pytest.raises(service.BackupError):
        service.verify_archive(path)


def test_a_failed_daily_backup_is_not_retried_all_day(bdir, monkeypatch):
    monkeypatch.setattr(service, "DAILY_HOUR_UTC", 21)
    _status(T, "caiva-backup-20261212T210500Z-abcd", "failed", "2026-12-12T21:05:00+00:00", "2026-12-12T21:06:00+00:00")
    assert not service.daily_due(T, dt.datetime(2026, 12, 12, 23, 0, tzinfo=dt.timezone.utc))
    assert service.daily_due(T, dt.datetime(2026, 12, 13, 21, 0, tzinfo=dt.timezone.utc))


def test_error_text_shown_on_the_page_has_no_credentials_or_server_address():
    raw = ('pg_dump: error: connection to server at "10.0.0.5", port 5432 failed: '
           'FATAL: password authentication failed for user "grc_app" postgresql://grc_app:s3cret@db/cyber_ava password=hunter2')
    out = service.redact(raw)
    assert "s3cret" not in out and "hunter2" not in out and "10.0.0.5" not in out


def test_a_late_run_does_not_free_a_newer_backups_slot(bdir):
    st = service.start_backup(T, trigger="manual", by="a")
    service.release_lock(T, "caiva-backup-20261201T000000Z-0000")   # someone else's id
    with pytest.raises(service.AlreadyRunning):
        service.start_backup(T, trigger="manual", by="b")
    service.release_lock(T, st["id"])
    service.start_backup(T, trigger="manual", by="b")


def test_data_only_files_only_and_nothing_chosen(tmp_path, bdir):
    st = _go(tmp_path, files=False)
    assert st["status"] == "done" and st["scope"] == "partial" and st["file_count"] == 0
    with tarfile.open(bdir / T / st["archive"]) as tar:
        assert not any(n.startswith("files/") for n in tar.getnames())
    st = _go(tmp_path, data=False)
    assert st["status"] == "done" and st["databases"] == [] and st["file_count"] == 2
    with pytest.raises(service.BackupError):
        service.start_backup(T, trigger="manual", by="a", data=False, files=False)


def test_partial_backups_never_push_out_the_last_full_one(tmp_path, bdir, monkeypatch):
    monkeypatch.setattr(service, "KEEP", 2)
    full = _go(tmp_path)["id"]
    for _ in range(3):
        _go(tmp_path, files=False)
    kept = {s["id"]: s["scope"] for s in service.list_backups(T) if s["status"] == "done"}
    assert full in kept and list(kept.values()).count("partial") == 2


def test_tables_are_grouped_into_the_apps_areas():
    assert service.area_of("grc_hd_tickets") == "helpdesk" and service.area_of("grc_audit_logs") == "activity"
    assert service.area_of("grc_audits") == "audits" and service.area_of("grc_compliance_plugins") == "cis"
    assert service.area_of("grc_evidence") == "policies" and service.area_of("zz_new_table") == "other"


def test_chosen_areas_keep_their_rows_and_files_while_the_schema_stays_complete(tmp_path, bdir):
    seen = {}
    def dump(url, out, exclude_data=()):
        seen["skip"] = list(exclude_data); _fake_dump(url, out)
    inv = lambda url: [{"name": "grc_hd_tickets", "area": "helpdesk"}, {"name": "grc_risks", "area": "risk"},
                       {"name": "grc_audit_logs", "area": "activity"}]
    st = service.start_backup(T, trigger="manual", by="a", data_areas=["helpdesk", "risk"], file_areas=["policies"])
    assert st["scope"] == "partial" and st["selection"]["data_areas"] == ["helpdesk", "risk"]
    st = service.run_backup(T, st["id"], dump=dump, db=OWN_DB, others=OTHERS, roots=_roots(tmp_path),
                            sizes=lambda url: 10, refs=_refs, inventory=inv)
    assert st["status"] == "done" and seen["skip"] == ["grc_audit_logs"] and st["databases"][0]["empty_tables"] == 1
    assert st["file_count"] == 1   # e1.pdf (an evidence record) only; adv.pdf belongs to advisories
    with tarfile.open(bdir / T / st["archive"]) as tar:
        m = json.load(tar.extractfile("manifest.json"))
    assert m["databases"][0]["schema"] == "complete" and m["databases"][0]["tables_without_rows"] == ["grc_audit_logs"]


def test_the_full_backup_leaves_no_table_empty_and_odd_areas_are_refused(tmp_path, bdir):
    def dump(url, out, **kw):
        assert not kw, "a full backup dumps every row"
        _fake_dump(url, out)
    assert _go(tmp_path, dump=dump)["scope"] == "full"
    with pytest.raises(service.BackupError):
        service.start_backup(T, trigger="manual", by="a", data_areas=["../../etc"])
    with pytest.raises(service.BackupError):
        service.start_backup(T, trigger="manual", by="a", data_areas=[], file_areas=[])
