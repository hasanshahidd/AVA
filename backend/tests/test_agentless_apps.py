"""The credentialed scan reads no-login software with the agent's own recipe (owner rule 2026-12-07)."""
import json
from types import SimpleNamespace as NS

from grc.services import agentless_apps as aa
from grc.services.software_track import FACTS, untracked_software


def test_it_runs_the_agents_own_windows_recipe():
    s = aa.win_script()
    assert "$o.installs=$inst" in s and "ConvertTo-Json" in s
    env = aa.win_env({"win": {"display": "^O'Brien$", "procs": ["a", "b"], "policy": ["X", "Y"]}})
    assert "$env:CAIVA_APP_DISPLAY='^O''Brien$'" in env and "$env:CAIVA_APP_PROCS='a,b'" in env and "$env:CAIVA_APP_POLICY='X;Y'" in env


def test_report_matches_the_agents_summary():
    spec = {"name": "Microsoft Edge", "kind": "browser"}
    f = {"installs": [{"name": "Microsoft Edge", "version": "131.0", "publisher": "Microsoft Corporation", "install_path": r"C:\Edge"}],
         "running": [{"name": "msedge"}], "ports": [], "binary": {"path": r"C:\Edge\msedge.exe", "signature": "Valid", "signer": "CN=Microsoft"},
         "services": [{"name": "edgeupdate", "start_mode": "Auto"}], "autostart": [], "update_tasks": [],
         "policies": {r"SOFTWARE\Policies\Microsoft\EdgeUpdate\UpdateDefault": "0"},
         "extensions": [{"id": "a" * 32, "name": "X", "dir": r"C:\x"}, {"id": "Temp", "dir": r"C:\t"}]}
    r = aa.report(spec, f)
    s = r["properties"]["summary"]["data"]
    assert r["version"] == "131.0" and r["edition"] == "Microsoft Corporation" and r["config_paths"] == [r"C:\Edge"]
    assert s["running"] is True and s["starts_at_boot"] is False                        # an updater is not the app at boot
    assert s["auto_update"].startswith("off by policy")
    assert r["properties"]["extensions"]["data"] == [{"id": "a" * 32, "name": "X"}]       # no folder path, no non-extension


def test_one_failing_product_does_not_stop_the_next(monkeypatch):
    host = NS(ip_address="10.0.0.9", platform_properties={}, detected_software_json=[
        {"name": "Google Chrome", "version": "130"}, {"name": "Microsoft Edge", "version": "131"}, {"name": "PostgreSQL 16"}])
    seen = []

    def fake(_session, script, timeout=0):
        seen.append(script)
        if "Chrome" in script.split("\n", 1)[0]:
            raise RuntimeError("access denied")
        return "noise\n" + json.dumps({"installs": [{"version": "131"}]})

    monkeypatch.setattr(aa, "run_ps_stdin", fake)
    assert aa.read_windows_apps(object(), host) == 1                                     # Edge read; Chrome failed; no DB
    assert len(seen) == 2
    rows = {r["name"]: r for r in untracked_software(host)}
    assert rows["Microsoft Edge"]["read_by"] == "credentialed_scan" and host.platform_properties[FACTS]["edge"]["version"] == "131"
