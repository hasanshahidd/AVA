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


def test_every_linux_recipe_passes_the_read_only_ssh_gate():
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
    from grc.routers.software_agents_router import LIB
    specs = [e["spec"] for e in LIB.values() if e.get("level") == "app" and (e.get("spec") or {}).get("linux")]
    assert len(specs) > 20
    for sp in specs:
        assert _is_command_safe(aa.linux_script(sp)) == (True, ""), sp["key"]
    s = aa.linux_script({"linux": {"packages": ["google-chrome-stable"], "procs": ["chrome"], "policy": ["/etc/opt/chrome/policies/managed/*.json"]}})
    assert s.startswith("PKGS='google-chrome-stable'\nPROCS='chrome'\n") and "POLICY='/etc/opt/chrome/policies/managed/*.json'" in s
    assert aa._sh("it's") == "'it'\\''s'"


def test_linux_lines_become_the_agents_facts():
    import base64
    pol = base64.b64encode(json.dumps({"BrowserSignin": 0, "Ext": {"Allow": True}}).encode()).decode()
    out = "\n".join([
        "PKG\tgoogle-chrome-stable\t131.0-1\tChrome Linux <x@google.com>\tdpkg\tinstalled",
        "PKG\told\t1\tX\tdpkg\tconfig-files",
        "RUN\t812\tchrome\t/opt/google/chrome/chrome", "PORT\t9222", "PORT\t9222",
        "SVC\tchrome-updater.service\tenabled\tactive", "AUTO\t/etc/xdg/autostart/chrome.desktop",
        "BIN\t/opt/google/chrome/chrome", f"POL\t/etc/opt/chrome/policies/managed/a.json\t{pol}",
        "POL\t/etc/x/bad.json\tbm90IGpzb24=",
        "EXT\tali\tDefault\t" + "a" * 32 + "\t1.2\tuBlock"])
    f = aa.linux_facts(out)
    assert [p["name"] for p in f["packages"]] == ["google-chrome-stable"] and f["ports"] == [9222]
    assert f["policies"] == {"a.json.BrowserSignin": "0", "a.json.Ext.Allow": "true"}
    assert f["autostart"] == [{"entry": "chrome.desktop", "key": "/etc/xdg/autostart/chrome.desktop"}]
    r = aa.report({"name": "Google Chrome", "kind": "browser"}, f)
    s = r["properties"]["summary"]["data"]
    assert r["version"] == "131.0-1" and s["running"] is True and s["auto_update"] == "on (chrome-updater.service service)"
    assert r["properties"]["extensions"]["data"][0]["name"] == "uBlock"


def test_linux_reads_skip_a_failing_product(monkeypatch):
    host = NS(ip_address="10.0.0.7", platform_properties={}, detected_software_json=[
        {"name": "google-chrome-stable", "version": "131"}, {"name": "firefox", "version": "133"}, {"name": "postgresql-16"}])
    calls = []

    def run(script):
        calls.append(script)
        if "chrome" in script.split("\n", 1)[0]:
            raise RuntimeError("timed out")
        return "PKG\tfirefox\t133.0\tMozilla\tdpkg\tinstalled\n"
    assert aa.read_linux_apps(run, host) == 1 and len(calls) == 2           # Chrome failed, Firefox read, no DB
    assert host.platform_properties[FACTS]["firefox"]["version"] == "133.0"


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
