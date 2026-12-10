"""F3 agentless AI collection + F4 network AI probe.

Parsers are fed canned host output (Linux + Windows); the collect_host hook runs
with every collector monkeypatched; the probe hits a stub HTTP server on 127.0.0.1
(loopback allowed only here)."""
import json
import sys
import threading
import types
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from grc.modules.compliance_plugins.services import ai_agentless as aa
from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe as ssh_safe
from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe as ps_safe

ENTRIES = [
    {"key": "ollama", "name": "Ollama", "category": "local_model_server", "ports": [11434],
     "fingerprint_paths": ["/api/version", "/api/tags"],
     "linux": {"processes": ["ollama"], "paths": ["/usr/local/bin/ollama", "~/.ollama"]},
     "win": {"processes": ["ollama"], "paths": [r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"]}},
    {"key": "lmstudio", "name": "LM Studio", "category": "local_model_server", "ports": [1234],
     "fingerprint_paths": ["/v1/models"], "linux": {"processes": ["lm-studio"]}, "win": {"processes": ["LM Studio"]}},
    {"key": "open-webui", "name": "Open WebUI", "category": "ai_web_ui", "ports": [8080, 3000],
     "fingerprint_paths": []},
    {"key": "claude", "name": "Claude", "category": "desktop_assistant", "ports": [],
     "win": {"processes": ["claude"]}},
    {"key": "transformers", "name": "Transformers", "category": "ai_library", "ports": [],
     "pip": ["transformers"]},
]


class FakeCat:
    @staticmethod
    def get_catalogue():
        return {"version": "t1", "entries": ENTRIES}

    @staticmethod
    def match_port(port):
        return [e for e in ENTRIES if port in e["ports"]]

    @staticmethod
    def match_software(name, publisher):
        return [e["key"] for e in ENTRIES if e["name"].lower() in (name or "").lower()]


@pytest.fixture(autouse=True)
def cat(monkeypatch):
    monkeypatch.setattr(aa, "_cat", lambda: FakeCat)


def _by_key(result):
    return {i["key"]: i for i in result["ai_items"]}


# ───────────────────────── Linux ─────────────────────────
LINUX_OUT = """===AI_PROC===
ollama\tollama\tollama
alice\tpython3\tpython3
alice\tlm-studio\tlm-studio
===AI_LISTEN===
LISTEN 0 4096 0.0.0.0:11434 0.0.0.0:* users:(("ollama",pid=812,fd=3))
LISTEN 0 4096 127.0.0.1:1234 0.0.0.0:*
LISTEN 0 100 [::]:8080 [::]:* users:(("java",pid=9,fd=4))
===AI_HTTP===
@@ 11434 /api/version
{"version":"0.5.7"}
@@ 11434 /api/tags
{"models":[{"name":"llama3:8b","size":4661224676,"digest":"abc"}]}
@@ 1234 /v1/models
{"data":[{"id":"qwen2.5-7b-instruct","object":"model"}]}
@@ 8080 /v1/models
<html><title>Apache Tomcat</title></html>
===AI_PATHS===
/usr/local/bin/ollama
/home/alice/.ollama
===AI_MODELS===
lmstudio\t4920000000\tqwen2.5-7b-instruct-q4.gguf
huggingface\t500000000\tmodel.safetensors
===AI_PIP===
[{"name": "transformers", "version": "4.46.0"}, {"name": "requests", "version": "2.32"}]
===AI_MCP===
claude\talice\tfilesystem\tnpx\t@modelcontextprotocol/server-filesystem
claude\talice\tlocal\tnode\t/home/alice/secret/server.js
===AI_GPU===
NVIDIA GeForce RTX 4090, 24564
===AI_GPUPROC===
/usr/local/bin/ollama
===AI_END===
"""


def test_parse_ai_linux_builds_contract_items():
    res = aa.parse_ai_linux(LINUX_OUT, aa._entries())
    items = _by_key(res)
    assert set(items) == {"ollama", "lmstudio", "transformers", "claude"}  # Tomcat on 8080 is not AI

    o = items["ollama"]
    assert o["source"] == "agentless" and o["running"] is True and o["version"] == "0.5.7"
    assert o["listen"] == [{"port": 11434, "bind": "0.0.0.0"}]
    assert o["models"] == [{"name": "llama3:8b", "size_bytes": 4661224676}]
    assert "path:/usr/local/bin/ollama" in o["evidence"] and "path:~/.ollama" in o["evidence"]
    assert o["users"] == ["ollama", "alice"]  # process owner + home-dir owner, one item
    assert not any("/home/alice" in e for e in o["evidence"])  # user paths redacted

    lm = items["lmstudio"]  # port owned by no visible process → attributed via its fingerprint
    assert lm["listen"] == [{"port": 1234, "bind": "127.0.0.1"}] and lm["users"] == ["alice"]
    assert {"name": "qwen2.5-7b-instruct", "size_bytes": None} in lm["models"]
    assert {"name": "qwen2.5-7b-instruct-q4.gguf", "size_bytes": 4920000000, "root_label": "lmstudio"} in lm["models"]

    assert items["transformers"]["version"] == "4.46.0"
    assert res["gpu"] == [{"model": "NVIDIA GeForce RTX 4090", "vram_mb": 24564, "ai_processes": ["ollama"]}]
    assert set(o) == {"key", "category", "name", "version", "evidence", "running", "listen",
                      "models", "users", "mcp_servers", "source"}


def test_mcp_servers_keep_name_and_package_only():
    c = _by_key(aa.parse_ai_linux(LINUX_OUT, aa._entries()))["claude"]  # MCP config → the client's item
    assert c["mcp_servers"] == [{"name": "filesystem", "command": "npx @modelcontextprotocol/server-filesystem"},
                                {"name": "local", "command": "node"}]  # a path arg never survives
    assert c["running"] is False and "mcp:claude" in c["evidence"] and c["users"] == ["alice"]


def test_linux_script_is_read_only_and_bounded():
    sh = aa.build_linux_script(aa._entries())
    assert ssh_safe(sh) == (True, "")
    assert "curl -s -m 2 http://127.0.0.1:11434/api/tags" in sh
    assert "-X" not in sh and "POST" not in sh and "--data" not in sh
    assert "timeout 15 find" in sh and "-maxdepth 6" in sh and "%f" in sh and "%p" not in sh
    assert "ps -eo user=,comm=,args=" in sh and "split($3,a" in sh  # argv[0] basename only
    for hostile in ("/a b", "/x;rm -rf /", "/x$(id)", "/x`id`", "/x'y"):  # unsafe catalogue values are dropped
        bad = aa._entries()
        bad["ollama"] = dict(bad["ollama"], linux={"paths": [hostile]}, fingerprint_paths=[hostile])
        s = aa.build_linux_script(bad)
        assert hostile not in s


def test_ssh_exec_refuses_unsafe_script_before_connecting():
    with pytest.raises(RuntimeError, match="read-only"):
        aa._ssh_exec({"ssh_host": "10.0.0.1", "ssh_username": "u", "ssh_password": "p"}, "sudo id", 5)


# ───────────────────────── Windows ─────────────────────────
WIN_OUTS = [
    json.dumps({"proc": [{"n": "ollama", "u": "DESKTOP-1\\bob"}, {"n": "claude", "u": ""}, "svchost"],
                "listen": [{"a": "127.0.0.1", "p": 11434, "n": "ollama"}, {"a": "0.0.0.0", "p": 445, "n": "System"}],
                "appx": "Claude"}),  # ConvertTo-Json collapses a 1-element array
    json.dumps({"http": {"p": 11434, "u": "/api/tags", "b": json.dumps({"models": [{"name": "phi3", "size": 2}]})}}),
    json.dumps({"paths": [r"C:\Users\bob\AppData\Local\Programs\Ollama\ollama.exe"]}),
    json.dumps({"models": []}),
    json.dumps({"pip": json.dumps([{"name": "Transformers", "version": "4.40.1"}]),
                "mcp": {"c": "claude", "u": "bob", "n": "shell", "m": "uvx", "a": "mcp-server-shell"},
                "gpu": "NVIDIA RTX A2000, 6138", "gpuproc": "C:\\Program Files\\Ollama\\ollama.exe"}),
    "not json",
]


def test_parse_ai_windows_builds_contract_items():
    items = _by_key(aa.parse_ai_windows(WIN_OUTS, aa._entries()))
    assert set(items) == {"ollama", "claude", "transformers"}
    o = items["ollama"]
    assert o["running"] and o["listen"] == [{"port": 11434, "bind": "127.0.0.1"}]
    assert o["models"] == [{"name": "phi3", "size_bytes": 2}]
    assert r"path:~\AppData\Local\Programs\Ollama\ollama.exe" in o["evidence"] and o["users"] == ["bob"]
    assert items["claude"]["users"] == ["bob"]  # from the MCP config's home dir
    c = items["claude"]
    assert "package:Claude" in c["evidence"] and c["mcp_servers"] == [{"name": "shell", "command": "uvx mcp-server-shell"}]
    assert items["transformers"]["version"] == "4.40.1"


def test_windows_batches_fit_winrm_and_pass_filter():
    many = aa._entries()
    for i in range(60):  # a big catalogue still splits under the budget
        many[f"x{i}"] = {"key": f"x{i}", "ports": [20000 + i], "fingerprint_paths": ["/v1/models", "/api/tags"],
                         "win": {"paths": [rf"%LOCALAPPDATA%\Programs\Tool{i}\tool{i}.exe"]}}
    batches = aa.build_win_batches(many)
    assert len(batches) > 5
    for b in batches:
        assert len(b) < 2400, len(b)
        assert ps_safe(b) == (True, ""), ps_safe(b)
        assert "Method='GET'" in b or "WebRequest" not in b
    pip = next(b for b in batches if "pip list" in b)
    assert "WaitForExit(15000)" in pip and "Kill" not in pip


def test_collect_ai_skips_wmi():
    assert aa.collect_ai({}, "wmi") == {"ai_items": [], "gpu": []}


# ───────────────────────── collect_host hook ─────────────────────────
def _fake_service(monkeypatch, enabled=True, ingest_raises=False):
    calls = []
    svc = types.ModuleType("grc.modules.ai_inventory.service")

    def ingest_ai_items(db, asset, items, source, *, gpu=None):
        calls.append((asset, items, source, gpu))
        if ingest_raises:
            raise RuntimeError("boom")
        return {"created": len(items)}

    svc.ingest_ai_items = ingest_ai_items
    svc.ai_discovery_enabled = lambda db, tenant_id: enabled
    import grc.modules.ai_inventory as pkg   # the real package: the software normaliser imports its catalogue
    monkeypatch.setattr(pkg, "service", svc, raising=False)
    monkeypatch.setitem(sys.modules, "grc.modules.ai_inventory.service", svc)
    return calls


def _run_collect_host(monkeypatch, transport="linux"):
    from grc.models import ITAsset
    from grc.modules.asset_discovery.services import deep_collect as dc
    from grc.modules.compliance_plugins.services import agentless_inventory as ai, os_detector

    monkeypatch.setattr(dc, "decrypt_secret", lambda s: "pw")
    monkeypatch.setattr(ai, "collect_linux", lambda c: ([], {}))
    monkeypatch.setattr(ai, "collect_linux_deep", lambda c: {})
    monkeypatch.setattr(ai, "collect_windows_wmi", lambda c: ([], {"os_version": "Microsoft Windows 11 Pro"}))
    monkeypatch.setattr(ai, "collect_windows_wmi_deep", lambda c: {})
    monkeypatch.setattr(os_detector, "detect_for_runner_full", lambda r, c: (None,) * 5)
    seen = []
    monkeypatch.setattr(aa, "collect_ai", lambda creds, t: seen.append(t) or {
        "ai_items": [{"key": "ollama"}], "gpu": [{"model": "g"}]})

    class P:
        id = 7; username = "svc"; domain = None; secret_encrypted = "x"; secret_kind = "password"; port = 22

    class DB:
        nested = 0
        add = flush = lambda self, *a: None

        def query(self, *a):
            raise RuntimeError("no db")  # connection registration is best-effort

        @contextmanager
        def begin_nested(self):
            DB.nested += 1
            yield

    a = ITAsset(ip_address="10.0.0.7", tenant_id=3)
    dc.collect_host(DB(), a, P(), transport)
    return a, seen, DB.nested


def test_collect_host_ingests_agentless_ai_items(monkeypatch):
    calls = _fake_service(monkeypatch)
    a, seen, nested = _run_collect_host(monkeypatch)
    assert seen == ["linux"] and nested == 1
    assert calls == [(a, [{"key": "ollama"}], "agentless", [{"model": "g"}])]
    assert a.discovery_state == "managed"


def test_collect_host_skips_ai_when_tenant_switch_off(monkeypatch):
    calls = _fake_service(monkeypatch, enabled=False)
    _a, seen, _n = _run_collect_host(monkeypatch)
    assert seen == [] and calls == []


def test_collect_host_skips_ai_over_wmi(monkeypatch):
    calls = _fake_service(monkeypatch)
    _a, seen, _n = _run_collect_host(monkeypatch, transport="wmi")
    assert seen == [] and calls == []


def test_ai_failure_never_fails_the_collect(monkeypatch):
    calls = _fake_service(monkeypatch, ingest_raises=True)
    a, _seen, _n = _run_collect_host(monkeypatch)
    assert len(calls) == 1 and a.discovery_state == "managed" and a.last_seen_source == "agentless"


# ───────────────────────── network probe ─────────────────────────
class _Stub(BaseHTTPRequestHandler):
    methods = []
    routes = {"/api/version": '{"version":"0.6.1"}',
              "/api/tags": '{"models":[{"name":"mistral:7b","size":4100000000}]}',
              "/": "Ollama is running"}

    def do_GET(self):  # noqa: N802
        _Stub.methods.append(("GET", self.path))
        body = self.routes.get(self.path)
        self.send_response(200 if body else 404)
        self.end_headers()
        self.wfile.write((body or "").encode())

    def do_POST(self):  # noqa: N802
        _Stub.methods.append(("POST", self.path))
        self.send_response(405)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def stub(monkeypatch):
    from grc.modules.asset_discovery.services import ai_probe
    srv = HTTPServer(("127.0.0.1", 0), _Stub)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Stub.methods = []
    monkeypatch.setattr(ai_probe, "AI_PORTS", frozenset({port}))
    monkeypatch.setattr(FakeCat, "match_port", staticmethod(lambda p: [ENTRIES[0]] if p == port else []))
    yield ai_probe, port
    srv.shutdown()


def test_probe_identifies_ollama_with_get_only(stub, monkeypatch):
    ai_probe, port = stub
    monkeypatch.setattr(ai_probe, "_ALLOW_LOOPBACK", True)
    items = ai_probe.probe_ai_ports("127.0.0.1", [22, port], timeout=2.0)
    assert len(items) == 1
    it = items[0]
    assert (it["key"], it["source"], it["version"], it["running"]) == ("ollama", "probe", "0.6.1", True)
    assert it["listen"] == [{"port": port, "bind": "127.0.0.1"}]
    assert it["models"] == [{"name": "mistral:7b", "size_bytes": 4100000000}]
    assert {m for m, _p in _Stub.methods} == {"GET"}


def test_probe_ignores_a_non_ai_web_server(stub, monkeypatch):
    ai_probe, port = stub
    monkeypatch.setattr(ai_probe, "_ALLOW_LOOPBACK", True)
    monkeypatch.setattr(_Stub, "routes", {"/": "<html><title>Apache Tomcat</title></html>"})
    assert ai_probe.probe_ai_ports("127.0.0.1", [port]) == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "168.63.129.16", "fe80::1", "0.0.0.0", "nope"])
def test_probe_refuses_loopback_link_local_and_metadata(stub, ip):
    ai_probe, port = stub
    assert ai_probe.probe_ai_ports(ip, [port]) == []
    assert _Stub.methods == []


def test_enrich_surface_stores_ai_services_only_when_ai_port_open(monkeypatch):
    from grc.modules.asset_discovery.services import ai_probe, surface_enrich
    monkeypatch.setattr(surface_enrich, "service_versions", lambda *a, **k: [])
    monkeypatch.setattr(surface_enrich, "snmp_host_resources", lambda *a, **k: {})
    calls = []
    monkeypatch.setattr(ai_probe, "probe_ai_ports", lambda ip, ports, t: calls.append(ports) or [{"key": "ollama"}])
    out = surface_enrich.enrich_surface("10.0.0.9", [22, 11434])
    assert out["ai_services"] == [{"key": "ollama"}] and calls == [[22, 11434]]
    calls.clear()
    assert "ai_services" not in surface_enrich.enrich_surface("10.0.0.9", [22])
    assert calls == []


def test_enrich_surface_sends_no_ai_probe_when_switched_off(monkeypatch):
    from grc.modules.asset_discovery.services import ai_probe, surface_enrich
    monkeypatch.setattr(surface_enrich, "service_versions", lambda *a, **k: [])
    calls = []
    monkeypatch.setattr(ai_probe, "probe_ai_ports", lambda *a: calls.append(a) or [{"key": "ollama"}])
    assert "ai_services" not in surface_enrich.enrich_surface("10.0.0.9", [11434], ai_probe=False)
    assert calls == []


# ───────────────────────── sweep flag + tenant switch ─────────────────────────
def test_sweep_scans_ai_ports_and_threads_the_switch(monkeypatch):
    from grc.modules.asset_discovery.services import executor, surface_enrich
    assert {11434, 1234, 7860, 8188} <= set(executor.NETWORK_SWEEP_PORTS)
    seen = []
    monkeypatch.setattr(surface_enrich, "enrich_surface",
                        lambda ip, ports, t, ai_probe=True: seen.append((ip, ai_probe)) or {})

    def up(ip, port, t):
        return {"status": "reachable" if port in (22, 11434) else "unreachable"}

    res = executor._sweep_targets(["10.0.0.1"], probe=up, timeout_s=0.01, max_workers=1, ai_probe=False)
    assert 11434 in res[0]["open_ports"] and seen == [("10.0.0.1", False)]
    executor._sweep_targets(["10.0.0.2"], probe=up, timeout_s=0.01, max_workers=1)
    assert seen[-1] == ("10.0.0.2", True)


def test_ai_discovery_on_reads_the_tenant_switch(monkeypatch):
    from grc.modules.asset_discovery.services.ai_probe import ai_discovery_on
    monkeypatch.setitem(sys.modules, "grc.modules.ai_inventory.service", None)  # module absent → on
    assert ai_discovery_on(None, 1) is True
    _fake_service(monkeypatch, enabled=False)
    assert ai_discovery_on(None, 1) is False
    sys.modules["grc.modules.ai_inventory.service"].ai_discovery_enabled = lambda db, t: 1 / 0
    assert ai_discovery_on(None, 1) is False  # an unreadable switch never probes


def _resolver_obs(items):
    return types.SimpleNamespace(id=5, tenant_id=3, resolved_asset_id=42,
                                 raw={"fingerprint": {"surface_scan": {"ai_services": items}}})


class _ResolverDB:
    def __init__(self):
        self.nested = 0

    def get(self, model, id_):
        return types.SimpleNamespace(id=id_)

    @contextmanager
    def begin_nested(self):
        self.nested += 1
        yield


def test_resolver_hands_probed_ai_to_ingest(monkeypatch):
    from grc.modules.asset_discovery.services import resolver
    calls = _fake_service(monkeypatch)
    db = _ResolverDB()
    resolver._ingest_probed_ai(db, _resolver_obs([{"key": "ollama", "source": "probe"}]))
    assert [(a.id, items, src) for a, items, src, _g in calls] == [(42, [{"key": "ollama", "source": "probe"}], "probe")]
    assert db.nested == 1


def test_resolver_hand_off_rechecks_switch_and_survives_errors(monkeypatch):
    from grc.modules.asset_discovery.services import resolver
    calls = _fake_service(monkeypatch, enabled=False)
    resolver._ingest_probed_ai(_ResolverDB(), _resolver_obs([{"key": "ollama"}]))
    assert calls == []
    calls = _fake_service(monkeypatch, ingest_raises=True)
    resolver._ingest_probed_ai(_ResolverDB(), _resolver_obs([{"key": "ollama"}]))  # logs, never raises
    assert len(calls) == 1
    calls = _fake_service(monkeypatch)
    resolver._ingest_probed_ai(_ResolverDB(), _resolver_obs([]))
    assert calls == []


def test_apply_surface_keeps_ai_services():
    from grc.models import ITAsset
    from grc.modules.asset_discovery.services import resolver
    a = ITAsset(ip_address="10.0.0.5")
    resolver._apply_surface(a, {"open_ports": [11434],
                                "fingerprint": {"surface_scan": {"ai_services": [{"key": "ollama"}]}}})
    assert a.platform_properties["surface"]["ai_services"] == [{"key": "ollama"}]


# ───────────────────────── application virtualenvs ─────────────────────────
def test_linux_venv_packages_are_found_by_name_only():
    out = LINUX_OUT.replace("===AI_MCP===", "===AI_VENV===\ntransformers-4.47.1.dist-info\nrequests-2.31.0.dist-info\n"
                            "not-a-dist-info\n===AI_MCP===")
    out = out.replace('[{"name": "transformers", "version": "4.46.0"}, ', "[")  # only the venv has it
    t = _by_key(aa.parse_ai_linux(out, aa._entries()))["transformers"]
    assert "venv:transformers" in t["evidence"] and t["version"] == "4.47.1"


def test_linux_venv_block_is_read_only_and_ships_no_paths():
    sh = aa.build_linux_script(aa._entries())
    assert ssh_safe(sh) == (True, "")
    venv = sh.split("===AI_VENV===")[1].split("===AI_MCP===")[0]
    assert "-name '*.dist-info'" in venv and "%f" in venv and "%p" not in venv and "timeout 20 find" in venv


def test_windows_venv_batch_is_read_only_and_parsed():
    b = aa.build_win_batches(aa._entries())[-1]
    assert "dist-info" in b and ps_safe(b) == (True, "") and len(b) < 2400
    items = _by_key(aa.parse_ai_windows([json.dumps({"venv": "Transformers-4.40.2.dist-info"})], aa._entries()))
    assert items["transformers"]["version"] == "4.40.2" and "venv:Transformers" in items["transformers"]["evidence"]


REAL_LINUX_OUT = """===AI_PROC===
alice\tlms\tlms
root\tollama_llama_server\tollama_llama_server
===AI_LISTEN===
LISTEN 0 4096 0.0.0.0:1234 0.0.0.0:* users:(("lms",pid=7,fd=3))
LISTEN 0 4096 127.0.0.1:11434 0.0.0.0:*
LISTEN 0 100 0.0.0.0:8080 0.0.0.0:* users:(("java",pid=9,fd=4))
===AI_HTTP===
@@ 11434 /api/tags
{"models":[{"name":"llama3:8b","size":4661224676}]}
@@ 8080 /v1/models
{"data":[{"id":"some-model","object":"model"}]}
===AI_PATHS===
/usr/local/bin/ollama
===AI_MODELS===
huggingface\t500000000\tmodel.safetensors
===AI_MCP===
claude_code\talice\tfilesystem\tnpx\t@modelcontextprotocol/server-filesystem
vscode\talice\tgit\tuvx\tmcp-server-git
===AI_END===
"""


def test_real_catalogue_matches_like_the_agent(monkeypatch):
    """Against the shipped catalogue (no fake): process aliases, install paths, each product's own probe paths,
    and MCP / model files filed under the same keys the agent uses."""
    from grc.modules.ai_inventory import catalogue
    monkeypatch.setattr(aa, "_cat", lambda: catalogue)
    items = _by_key(aa.parse_ai_linux(REAL_LINUX_OUT, aa._entries()))
    lm = items["lmstudio"]                                  # "lms" is an alias, not the key
    assert lm["running"] is True and {"port": 1234, "bind": "0.0.0.0"} in lm["listen"] and "alice" in lm["users"]
    ol = items["ollama"]                                    # helper process alias + install path + its own /api/tags
    assert ol["running"] is True and any(e.startswith("path:") for e in ol["evidence"])
    assert {"port": 11434, "bind": "127.0.0.1"} in ol["listen"] and any(m.get("name") == "llama3:8b" for m in ol["models"])
    # 8080 answered /v1/models with a model list: claimed only by a product whose own fingerprint is (8080, /v1/models)
    owners = [k for k, it in items.items() if {"port": 8080, "bind": "0.0.0.0"} in it["listen"]]
    assert len(owners) == 1 and (8080, "/v1/models") in {(f["port"], f["path"]) for f in aa._entries()[owners[0]]["fingerprints"]}
    web = _by_key(aa.parse_ai_linux(REAL_LINUX_OUT.replace('{"data":[{"id":"some-model","object":"model"}]}', "<html>Tomcat</html>"),
                                    aa._entries()))
    assert not any({"port": 8080, "bind": "0.0.0.0"} in it["listen"] for it in web.values())   # a web page is no AI server
    assert [m["name"] for m in items["model-files"]["models"]] == ["model.safetensors"] and "huggingface" not in items
    assert items["claude-code"]["mcp_servers"][0]["name"] == "filesystem"
    assert items["mcp-config"]["mcp_servers"][0]["name"] == "git"
