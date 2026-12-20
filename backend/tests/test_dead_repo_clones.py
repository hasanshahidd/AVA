"""A repo checkout whose scan was killed is removed by the periodic sweep; one that may be in use is not."""
import os
import tempfile
import time

from grc.modules.pentest import service


def test_only_old_checkouts_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    for name, hours in (("ava-repo-dead", 25), ("ava-repo-running", 23), ("other", 99)):
        (tmp_path / name / "repo").mkdir(parents=True)
        (tmp_path / name / "repo" / "code.py").write_text("x")
        old = time.time() - hours * 3600
        os.utime(tmp_path / name, (old, old))
    service.reconcile_zombie_scans(None)            # no database: the sweep still never raises
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ava-repo-running", "other"]
