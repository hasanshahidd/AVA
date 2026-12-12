"""Administration → Backups: one archive with every database and every uploaded file, checksummed."""
import datetime as dt
import hashlib
import importlib.util
import json
import tarfile
from pathlib import Path

import pytest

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
    assert paths == {"/platform-backups/access", "/platform-backups", "/platform-backups/{backup_id}",
                     "/platform-backups/{backup_id}/download"}
