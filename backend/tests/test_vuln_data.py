"""The refreshed CVE databases: which folder a scan container gets, and when a tool must not run."""
import json
import os
from datetime import date

import pytest

from grc.modules.pentest import service, vuln_data as vd, win_patch

GRYPE = ["grype", "sbom:/work/sbom.json"]
TRIVY = ["sh", "-c", "trivy --cache-dir /opt/trivy-cache rootfs /x"]


def _release(root, name, built="2026-12-20T00:00:00Z"):
    files = {"grype/6/vulnerability.db": b"g" * 9, "trivy/db/trivy.db": b"t" * 7, "trivy/java-db/trivy-java.db": b"j" * 5}
    for f, data in files.items():
        p = root / "releases" / name / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (root / "releases" / name / "manifest.json").write_text(json.dumps({
        "files": {f: {"size": len(d), "sha256": "-"} for f, d in files.items()},
        "databases": {k: {"schema": s, "built": built} for k, s in
                      (("grype", 6), ("trivy/db", 2), ("trivy/java-db", 1))}}))
    return root / "releases" / name


@pytest.fixture
def use(tmp_path, monkeypatch):
    """Make a release the current one (os.symlink needs admin rights on Windows, so the link is faked)."""
    monkeypatch.setenv("AVA_VULNDATA", str(tmp_path))
    real = os.path.realpath

    def _use(rel):
        (tmp_path / "current").touch()
        monkeypatch.setattr(vd.os.path, "realpath", lambda p: str(rel) if str(p).endswith("current") else real(p))
        return rel
    return _use


def _run(monkeypatch, argv):
    """What _lane_container_run does with argv: (docker commands started, result, the job's partial notes)."""
    started = []

    class Proc:
        returncode, stdout, stderr = 0, "{}", ""
    monkeypatch.setattr(service.subprocess, "run", lambda cmd, *a, **k: (started.append(" ".join(cmd)), Proc())[1])
    service._scan_watch_start()
    res = service._lane_container_run("repo", argv, timeout=5, phase="scan")
    notes = sorted(service._scan_tool_watch.partial)
    service._scan_watch_stop()
    return [c for c in started if "docker run" in c], res, notes


def test_each_tool_gets_its_own_databases_from_the_release_folder_itself(tmp_path, monkeypatch, use):
    rel = use(_release(tmp_path, "2026-12-20"))
    started, res, notes = _run(monkeypatch, GRYPE)
    assert f"{(rel / 'grype').as_posix()}:/opt/grype-cache:ro" in started[0] and "/current" not in started[0]
    assert "trivy" not in started[0] and not res["error"]
    started, _, _ = _run(monkeypatch, TRIVY)
    assert "trivy/db:/opt/trivy-cache/db:ro" in started[0] and "java-db:/opt/trivy-cache/java-db:ro" in started[0]
    started, _, _ = _run(monkeypatch, ["semgrep", "."])
    assert str(tmp_path) not in started[0] and "ava-vulndata" not in started[0]


def test_the_next_scan_uses_the_new_release_without_a_restart(tmp_path, monkeypatch, use):
    use(_release(tmp_path, "2026-11-20"))
    assert "2026-11-20" in _run(monkeypatch, GRYPE)[0][0]
    use(_release(tmp_path, "2026-12-20"))
    assert "2026-12-20" in _run(monkeypatch, GRYPE)[0][0]


def test_a_refresh_during_a_scan_does_not_mix_two_versions(tmp_path, monkeypatch, use):
    asked = []
    real = vd.mounts
    monkeypatch.setattr(vd, "mounts", lambda argv, rel=...: (asked.append(rel), real(argv, rel))[1])
    old = use(_release(tmp_path, "2026-11-20"))
    monkeypatch.setattr(service.subprocess, "run", lambda *a, **k: type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})())
    service._scan_watch_start()
    service._lane_container_run("repo", GRYPE, timeout=5, phase="scan")
    use(_release(tmp_path, "2026-12-20"))
    service._lane_container_run("repo", TRIVY, timeout=5, phase="scan")
    service._scan_watch_stop()
    assert len(asked) >= 2 and {str(r) for r in asked} == {str(old)}


def test_without_the_folder_the_built_in_databases_are_used(tmp_path, monkeypatch):
    for root in (tmp_path / "absent", tmp_path):              # never made / made empty by docker
        monkeypatch.setenv("AVA_VULNDATA", str(root))
        assert vd.mounts(GRYPE) == ([], "") and vd.stale(GRYPE) == "" and vd.optional_file("kev.json") is None


@pytest.mark.parametrize("harm,said", [
    (lambda r: (r / "grype/6/vulnerability.db").write_bytes(b"cut"), "wrong size"),
    (lambda r: (r / "grype/6/vulnerability.db").unlink(), "cannot be read"),
    (lambda r: (r / "manifest.json").unlink(), "cannot be read"),
    (lambda r: (r / "manifest.json").write_text("{"), "damaged"),
    (lambda r: (r / "manifest.json").write_text("[]"), "damaged"),
    (lambda r: (r / "manifest.json").write_text((r / "manifest.json").read_text().replace('"schema": 6', '"schema": 7')),
     "schema 7")])
def test_damaged_data_stops_the_tool_and_is_named_on_the_job(tmp_path, monkeypatch, use, harm, said):
    harm(use(_release(tmp_path, "2026-12-20")))
    started, res, notes = _run(monkeypatch, GRYPE)
    assert started == [] and said in res["error"] and "vulnerability data" in res["error"]
    assert notes and "vulnerability data" in notes[0]


def test_old_data_is_named_on_the_job(tmp_path, monkeypatch, use):
    use(_release(tmp_path, "r", built="2026-12-20T00:00:00Z"))
    assert vd.stale(GRYPE, today=date(2027, 1, 20)) == ""
    assert "60 days old (2026-12-20)" in vd.stale(GRYPE, today=date(2027, 2, 18))
    use(_release(tmp_path, "old", built="2020-01-01T00:00:00Z"))
    _, res, notes = _run(monkeypatch, GRYPE)
    assert not res["error"] and "days old (2020-01-01)" in notes[0]


def _edit(rel, database, **change):
    doc = json.loads((rel / "manifest.json").read_text())
    entry = {k: v for k, v in {**doc["databases"][database], **change}.items() if v is not None}
    (rel / "manifest.json").write_text(json.dumps({**doc, "databases": {**doc["databases"], database: entry}}))


@pytest.mark.parametrize("built", [None, "", "soon", 5])
def test_an_unknown_age_is_a_note_and_only_for_the_tool_that_uses_the_database(tmp_path, monkeypatch, use, built):
    _edit(use(_release(tmp_path, "r", built=date.today().isoformat())), "trivy/db", built=built)
    started, res, notes = _run(monkeypatch, TRIVY)
    assert started and not res["error"] and notes == ["the age of the vulnerability data is unknown"]
    started, res, notes = _run(monkeypatch, GRYPE)
    assert started and not res["error"] and notes == []


def test_a_folder_that_goes_away_between_the_two_checks_does_not_raise(tmp_path, monkeypatch, use):
    rel = use(_release(tmp_path, "r"))
    real = vd.mounts
    monkeypatch.setattr(vd, "mounts", lambda argv, r=...: (real(argv, r), (rel / "manifest.json").unlink(missing_ok=True))[0])
    service._lane_container_run_raw("repo", GRYPE, timeout=5, phase="scan")
    assert vd.stale(GRYPE) == "the age of the vulnerability data is unknown"


def test_an_image_without_the_settings_still_uses_the_folder(tmp_path, monkeypatch, use):
    use(_release(tmp_path, "r"))
    assert "TRIVY_CACHE_DIR=/opt/trivy-cache" in _run(monkeypatch, TRIVY)[0][0]
    assert "GRYPE_DB_VALIDATE_AGE=false" in _run(monkeypatch, GRYPE)[0][0]


def test_microsofts_table_is_optional_and_comes_from_the_release(tmp_path, monkeypatch, use):
    monkeypatch.delenv("AVA_WIN_PATCH_DATA", raising=False)
    rel = use(_release(tmp_path, "2026-12-20"))
    name = "windows_fixed_builds.json.gz"
    assert vd.optional_file(name) is None
    doc = json.loads((rel / "manifest.json").read_text())
    (rel / "manifest.json").write_text(json.dumps({**doc, "files": {**doc["files"], name: {"size": 8}}}))
    (rel / name).write_bytes(b"not gzip")
    assert vd.optional_file(name) and win_patch.load_data() is None       # unreadable = "could not check"
    (rel / name).write_bytes(b"cut")
    assert vd.optional_file(name) is None
