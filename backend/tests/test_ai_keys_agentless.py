"""Agentless AI keys: the PowerShell and sh scripts run for real on this machine against fake homes, and must give
exactly the items of the shared cases (tests/fixtures/ai_keys_cases.json), which agent/ai_keys_test.go checks the
agent's Go code against too: same inputs, same items, both ways."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from grc.modules.compliance_plugins.services import ai_keys_agentless as ak

CASES = json.loads((Path(__file__).parent / "fixtures" / "ai_keys_cases.json").read_text(encoding="utf-8"))
FULL = {name: k[0] + k[1] for name, k in CASES["keys"].items()}


def _sub(s: str) -> str:
    for name, key in FULL.items():
        s = s.replace("${" + name + "}", key)
    return s


def _homes(case, root: Path):
    homes = []
    for user, files in sorted(case["homes"].items()):
        for rel, body in files.items():
            p = root / user / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(_sub(body).encode("utf-8"))
        homes.append((user, str(root / user)))
    return homes


def _check(items, case):
    assert items == case["expect"]
    blob = json.dumps(items)
    assert not any(k in blob for k in FULL.values())         # only fingerprints come back


def _cases(*oses):
    return [pytest.param(c, id=c["os"]) for c in CASES["cases"] if c["os"] in oses]


def _sh():
    for p in (r"C:\Program Files\Git\bin\sh.exe", shutil.which("sh")):
        if p and Path(p).exists() and "system32" not in p.lower():
            return p
    return None


@pytest.mark.skipif(shutil.which("powershell") is None, reason="needs Windows PowerShell")
@pytest.mark.parametrize("case", _cases("windows"))
def test_powershell_script_gives_the_shared_items(case, tmp_path):
    env = [(e["scope"], e["user"], e["name"], _sub(e["value"])) for e in case["env"]]
    script = tmp_path / "keys.ps1"
    script.write_text(ak.win_script(homes=_homes(case, tmp_path / "h"), env=env), encoding="utf-8-sig")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                         capture_output=True, timeout=120)
    _check(ak.parse(out.stdout.decode("utf-8", "replace")), case)


@pytest.mark.skipif(_sh() is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("case", _cases("linux", "darwin"))
def test_sh_script_gives_the_shared_items(case, tmp_path):
    homes = [(u, Path(d).as_posix()) for u, d in _homes(case, tmp_path / "h")]
    etc = tmp_path / "etc_environment"
    etc.write_bytes(_sub(case.get("etc_environment", "")).encode("utf-8"))
    script = ak.unix_script(homes=homes, etc=etc.as_posix(), os_key=case["os"])
    out = subprocess.run([_sh(), "-c", script], capture_output=True, timeout=180)
    _check(ak.parse(out.stdout.decode("utf-8", "replace")), case)


def test_real_scripts_pass_the_read_only_filters():
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe as ssh_safe
    from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe as win_safe
    assert win_safe(ak.win_script()) == (True, "")
    assert ssh_safe(ak.unix_script()) == (True, "")


def test_parse_keeps_one_item_per_place_sorted():
    fp = "0" * 32
    text = ("K\topenai\t%s\tabcd\tenv\tOPENAI_API_KEY\tuser\tbob\t\r\n"
            "K\topenai\t%s\tabcd\tenv\tOPENAI_API_KEY\tmachine\t\t\n"
            "noise\nK\topenai\tshort\tabcd\tenv\tX\tuser\t\t\n" % (fp, fp))
    assert ak.parse(text) == [{"provider": "openai", "fp": fp, "hint": "abcd", "kind": "env", "where": "OPENAI_API_KEY",
                               "scope": "machine", "user": None, "app": None}]


def test_collect_stores_the_parsed_items_as_agentless(monkeypatch):
    import grc.modules.ai_keys.service as svc
    seen = {}
    monkeypatch.setattr(ak, "_run", lambda creds, transport, script: "K\tgroq\t%s\twxyz\tfile\t~/.env\tuser\tann\t\n" % ("a" * 32))
    monkeypatch.setattr(svc, "store_sightings", lambda db, tenant_id, host_id, items, origin, scanned_at=None:
                        seen.update(t=tenant_id, h=host_id, items=items, origin=origin) or {"stored": len(items)})
    host = type("H", (), {"tenant_id": 7, "id": 42})()
    assert ak.collect(None, host, {}, "ssh") == {"stored": 1}
    assert seen["origin"] == "agentless" and (seen["t"], seen["h"]) == (7, 42)
    assert seen["items"][0]["provider"] == "groq" and seen["items"][0]["user"] == "ann"


def test_wmi_never_starts_a_read(monkeypatch):
    from grc.services import agentless_jobs
    monkeypatch.setattr(agentless_jobs, "submit", lambda *a, **k: pytest.fail("no read over WMI"))
    ak.start_in_background(None, 1, 1, {}, "wmi")


# ─── the keys sweep: the cases of agent/ai_keys_test.go TestKeysSweep, run through both scripts ──────────────────
_SWEEP_KEY = "sk-proj-Ab3dE6gH9kLm2nP5qR8sT1vW4yZ7"
_ENV = "OPENAI_API_KEY=" + _SWEEP_KEY + "\n"
SWEEP_CASES = [
    ("project env found", {"bankproject/.env": _ENV, "bankproject/app/main.py": "k = '" + _SWEEP_KEY + "'"},
     [("", "")], 100, 6, ["bankproject/.env machine ", "bankproject/app/main.py machine "]),
    ("skipped folders", {"app/node_modules/x/.env": _ENV, "app/.git/config.json": _ENV, "app/.venv/lib/a.py": _ENV,
                         "Windows/a.py": _ENV, "app/Windows/a.py": _ENV}, [("", "")], 100, 6, ["app/Windows/a.py machine "]),
    ("large file skipped", {"app/.env": _ENV + "#" * ak.rules()["max_bytes"]}, [("", "")], 100, 6, []),
    ("other files and placeholders", {"app/notes.md": _ENV, "app/photo.png": _ENV,
                                      "app/.env.local": "OPENAI_API_KEY=sk-proj-your-key-here-123456789\nGROQ=gsk_aaaaaaaaaaaaaaaaaaaaaaaa\n"},
     [("", "")], 100, 6, []),
    ("depth cap", {"d/" * 5 + ".env": _ENV, "d/" * 6 + ".env": _ENV}, [("", "")], 100, 6, ["d/" * 5 + ".env machine "]),
    ("file cap", {"a/.env": _ENV, "b/.env": _ENV, "c/.env": _ENV, "d/.env": _ENV}, [("", "")], 2, 6,
     ["a/.env machine ", "b/.env machine "]),
    ("config files before code", {"a/a.py": _ENV, "b/.env": _ENV}, [("", "")], 1, 6, ["b/.env machine "]),
    ("profile inside a drive root keeps its user; fixed files not twice",
     {"Users/alice/work/.env": _ENV, "Users/alice/.env": _ENV, "top/.env": _ENV},
     [("Users/alice", "alice"), ("", "")], 100, 6, ["Users/alice/work/.env user alice", "top/.env machine "]),
]


def _sweep_setup(files, roots, tmp_path, posix):
    base = tmp_path / "k"
    for rel, body in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body.encode("utf-8"))
    def path(rel):
        p = base / rel if rel else base
        return p.as_posix() if posix else str(p)
    sweep_roots = [(path(d), u) for d, u in roots]
    homes = [(u, path(d)) for d, u in roots if u]
    return base, sweep_roots, homes


def _sweep_got(items, base, posix):
    got = []
    for i in items:
        if i["where"].startswith("~/"):       # the fixed-list read, not the sweep
            continue
        assert (i["provider"], i["kind"], i["hint"], i["app"]) == ("openai", "file", _SWEEP_KEY[-4:], None)
        rel = Path(i["where"]).relative_to(base.as_posix() if posix else base).as_posix()
        got.append(f"{rel} {i['scope']} {i['user'] or ''}")
    assert _SWEEP_KEY not in json.dumps(items)
    return sorted(got)


@pytest.mark.skipif(shutil.which("powershell") is None, reason="needs Windows PowerShell")
@pytest.mark.parametrize("name,files,roots,max_files,depth,want", SWEEP_CASES, ids=[c[0] for c in SWEEP_CASES])
def test_powershell_sweep_matches_the_agent(name, files, roots, max_files, depth, want, tmp_path):
    base, sweep_roots, homes = _sweep_setup(files, roots, tmp_path, posix=False)
    script = tmp_path / "keys.ps1"
    script.write_text(ak.win_script(homes=homes, env=[], sweep=(sweep_roots, max_files, depth, 60)), encoding="utf-8-sig")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                         capture_output=True, timeout=120)
    assert _sweep_got(ak.parse(out.stdout.decode("utf-8", "replace")), base, False) == sorted(want)


@pytest.mark.skipif(_sh() is None, reason="needs a POSIX sh")
@pytest.mark.parametrize("name,files,roots,max_files,depth,want", SWEEP_CASES, ids=[c[0] for c in SWEEP_CASES])
def test_sh_sweep_matches_the_agent(name, files, roots, max_files, depth, want, tmp_path):
    base, sweep_roots, homes = _sweep_setup(files, roots, tmp_path, posix=True)
    etc = tmp_path / "etc_environment"
    etc.write_bytes(b"")
    script = ak.unix_script(homes=homes, etc=etc.as_posix(), os_key="linux", sweep=(sweep_roots, max_files, depth, 60))
    # stdin: Windows would mangle this script's quotes on a command line (ssh sends it as one string)
    out = subprocess.run([_sh()], input=script.encode("utf-8"), capture_output=True, timeout=180)
    assert _sweep_got(ak.parse(out.stdout.decode("utf-8", "replace")), base, True) == sorted(want), out.stdout[-600:] + out.stderr[-600:]


def test_parse_leaves_out_places_the_server_would_refuse():
    fp = "0" * 32
    ok = "K\topenai\t%s\tabcd\tfile\t/home/a/app/.env\tuser\ta\t\n" % fp
    bad = "K\topenai\t%s\tabcd\tfile\t/home/a/sk-proj-Ab3dE6gH9kLm2nP5/.env\tuser\ta\t\n" % fp
    assert [i["where"] for i in ak.parse(ok + bad)] == ["/home/a/app/.env"]
