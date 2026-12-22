"""Agent 1.3.6 in-depth software read: parse (Windows JSON / Linux + macOS tagged lines), secret masking, lookup."""
import base64
import json
from types import SimpleNamespace

from grc.services import software_details as sd


def _b64(t: str) -> str:
    return base64.b64encode(t.encode()).decode()


WIN = json.dumps([
    {"name": "Ollama", "version": "0.4", "publisher": "Ollama", "install_location": "C:\\Ollama",
     "files": {"file": "ollama.exe", "signature": "Valid", "signer": "CN=Ollama Inc., O=Ollama Inc."},   # one item: not a list
     "running": [{"name": "ollama", "pid": 9, "path": "C:\\Ollama\\ollama.exe"}], "ports": 11434,
     "folders": [{"path": "C:\\Users\\a\\.ollama", "kind": "data", "items": {"name": "models"},
                  "configs": [{"file": "config.json", "text": '{"api_key": "sk-live-123", "host": "0.0.0.0"}'}]}]},
    {"name": "7-Zip 24.08 (x64)", "version": "24.08"},
])

LINUX = "\n".join([
    "LST\t100\t22", "PROC\t100\t/usr/sbin/sshd", "UNIT\tssh.service\tenabled", "ACT\tssh.service",
    "F\topenssh-server\tbin\t/usr/sbin/sshd", "F\topenssh-server\tunit\t/lib/systemd/system/ssh.service",
    "F\topenssh-server\tetc\t/etc/ssh/sshd_config",
    "CFG\topenssh-server\t/etc/ssh/sshd_config\t4\t2026-01-01\t" + _b64("PermitRootLogin no\nPassword=hunter2\n"),
    "DIR\tgit\t/root/.config/git\t2", "ITEM\tgit\t/root/.config/git\tconfig", "garbage line",
])

MAC = "\n".join([
    "APP\tSlack\t/Applications/Slack.app\tcom.tinyspeck.slackmacgap\t4.41", "SIG\t/Applications/Slack.app\tDeveloper ID Application: Slack\tBQR82RBBHL",
    "PROC\t55\t/Applications/Slack.app/Contents/MacOS/Slack", "LST\t55\t8080",
    "LAUNCH\t/Library/LaunchAgents/com.slack.plist\t/Applications/Slack.app/Contents/MacOS/Slack", "EXT\tSlack\t.slack",
])


def test_redact_masks_secret_values_keys_and_urls():
    t = sd.redact('password=hunter2\napi_key: "abc"\nurl=postgres://u:pw@h/db\nAuthorization: Bearer abcdefghijklmnop\n'
                  "tok=" + "a1" * 30 + "\nscopes: user:sessions:read\n-----BEGIN RSA PRIVATE KEY-----\nxx\n-----END RSA PRIVATE KEY-----")
    for leak in ("hunter2", '"abc"', ":pw@", "abcdefghijklmnop", "a1a1a1", "\nxx\n"):
        assert leak not in t
    assert "user:sessions:read" in t          # a key name inside a value is not a key


def test_windows_parse_lists_one_item_arrays_and_masks_config_again():
    p = sd.parse("windows", WIN)
    o = p["ollama"]
    assert o["files"][0]["signer"].startswith("CN=Ollama") and o["ports"] == [11434]
    cfg = o["folders"][0]["configs"][0]["text"]
    assert "sk-live-123" not in cfg and "0.0.0.0" in cfg
    s = sd.summary(o)
    assert s["signed"] is True and s["signer"] == "Ollama Inc." and s["running"] == 1 and s["configs"] == 1


def test_linux_parse_joins_processes_ports_units_and_configs():
    p = sd.parse("linux", LINUX)
    o = p["openssh-server"]
    assert o["running"][0]["path"] == "/usr/sbin/sshd" and o["ports"] == [22]
    assert o["services"] == [{"name": "ssh.service", "start_mode": "enabled", "state": "running"}]
    etc = next(f for f in o["folders"] if f["path"] == "/etc")
    assert etc["configs"][0]["file"] == "ssh/sshd_config" and "hunter2" not in etc["configs"][0]["text"]
    assert sd.summary(o)["signed"] is None                       # no signatures on Linux files: not "unsigned"
    assert p["git"]["folders"][0]["items"] == [{"name": "config"}]


def test_macos_parse_signature_launch_and_running():
    o = sd.parse("darwin", MAC)["Slack"]
    assert o["files"][0]["signer"].startswith("Developer ID") and o["ports"] == [8080]
    assert o["autostart"][0]["key"].endswith("com.slack.plist") and o["file_types"] == [".slack"]


def test_store_and_lookup_by_name_without_version_suffix():
    host = SimpleNamespace(software_details_json=None)
    assert sd.store(host, "windows", WIN, "host_agent") == 2
    assert sd.details_for(host, "7-Zip 24.08 (x64)")["version"] == "24.08"
    assert sd.details_for(host, "Ollama 0.5")["publisher"] == "Ollama"
    assert sd.details_for(host, "Nothing") is None
    deep = sd.profile_deep(host, "Ollama", None)
    assert deep["install"]["Install folder"] == "C:\\Ollama" and deep["via"] == "host_agent"


def test_agentless_runs_the_agent_file_through_the_ssh_gate():
    from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe
    for os_key in ("linux", "darwin"):
        assert _is_command_safe(sd.script(os_key)) == (True, ""), os_key
    host = SimpleNamespace(software_details_json=None)
    assert sd.read_agentless(lambda s: LINUX, host, "linux") == 2
    assert host.software_details_json["via"] == "credentialed_scan"


def test_icons_are_re_encoded_png_and_junk_is_dropped():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (128, 128), (200, 30, 30, 255)).save(buf, format="PNG")
    good = sd.clean_icon(base64.b64encode(buf.getvalue()).decode())
    im = Image.open(io.BytesIO(base64.b64decode(good)))
    assert im.format == "PNG" and max(im.size) <= 64
    assert sd.clean_icon(_b64("<svg onload=alert(1)>")) is None and sd.clean_icon("not base64!") is None
    p = sd.parse("linux", "F\tgimp\tbin\t/usr/bin/gimp\nICON\tgimp\t" + base64.b64encode(buf.getvalue()).decode())
    assert sd.icon_src(p["gimp"]).startswith("data:image/png;base64,")


def test_installer_parts_fold_under_their_program_and_leave_the_host_list():
    # agent 1.3.7 sends Python's MSI pieces as the program's components; the host's list stops showing them as rows
    from grc.services.software_track import untracked_software
    raw = json.dumps([{"name": "Python 3.12.10 (64-bit)", "version": "3.12.10", "install_date": "20261110",
                       "components": "Python 3.12.10 pip Bootstrap (64-bit)"}])
    host = SimpleNamespace(software_details_json=None, platform_properties={}, detected_software_json=[
        {"name": "Python 3.12.10 (64-bit)"}, {"name": "Python 3.12.10 pip Bootstrap (64-bit)"}, {"name": "Git"}])
    sd.store(host, "windows", raw, "host_agent")
    names = [r["name"] for r in untracked_software(host, rich=False)]
    assert names == ["Git", "Python 3.12.10 (64-bit)"]
    deep = sd.profile_deep(host, "Python 3.12.10 (64-bit)")
    assert deep["components"] == ["Python 3.12.10 pip Bootstrap (64-bit)"]
    assert deep["install"]["Installed on"] == "2026-11-10"


def test_mac_browser_extensions_land_where_the_windows_browser_read_keeps_them():
    """details/macos.sh BPROF / BEXT lines -> software_facts.<browser>.properties.extensions (Shadow AI reads them)."""
    from grc.modules.ai_inventory.shadow import _Rows, _extensions
    raw = "\n".join(["BPROF\tchrome", "BEXT\tchrome\talice\tDefault\t" + "a" * 32 + "\t14.1.0\tGrammarly: AI Writing",
                     "BEXT\tchrome\talice\tProfile 1\t" + "b" * 32 + "\t1.0\tDark Reader",
                     "BPROF\tedge", "BPROF\tsafari", "BEXT\tfirefox\tbob\tx.default\t\t1\tno id"])
    host = SimpleNamespace(id=7, software_details_json=None, platform_properties={"software_facts": {"edge": {"properties": {
        "extensions": {"data": [{"name": "Old one"}]}}}}})
    sd.store(host, "darwin", raw, "host_agent")
    facts = host.platform_properties["software_facts"]
    assert set(facts) == {"chrome", "edge"}                                      # unknown browser and id-less line dropped
    assert [e["name"] for e in facts["chrome"]["properties"]["extensions"]["data"]] == ["Grammarly: AI Writing", "Dark Reader"]
    assert facts["edge"]["properties"]["extensions"]["data"] == []                # nothing installed now: the old one is gone
    rows = _Rows()
    _extensions(rows, [SimpleNamespace(id=7, platform_properties=host.platform_properties)])
    assert [(k[0], k[3]) for k in rows.by] == [("grammarly", "alice")]
    sd.store(host, "linux", raw, "host_agent")                                    # only a Mac read writes browser facts

