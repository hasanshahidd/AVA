"""AI in code repositories (F15, plan §8.15): repo scan, pickle check, findings, ML-BOM, GitHub webhook, sink hook.

Every pickle here is generated in tmp_path and only SCANNED (pickletools.genops); nothing is ever loaded.
"""
import collections
import gzip
import hashlib
import hmac
import json
import os
import pickle
import struct
import zipfile

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, ITAsset, PentestScanJob, Tenant, Vulnerability, VulnerabilityAssetLink
from grc.modules.ai_inventory import pickle_scan, repo_scan
from grc.modules.ai_inventory.models import AiApproval, AiRepoWebhook
from grc.modules.ai_inventory.pickle_scan import check_pickle
from grc.modules.ai_inventory.repo_scan import ingest_repo_sink, scan_tree
from tests.ai_inventory_db import stub_pentest

OPENAI_KEY = "sk-proj-" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5bC7dE9fG1hJ3"
HF_KEY = "hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGh"
REPO_URL = "https://github.com/acme/app.git"


class _Evil:
    def __reduce__(self):
        return (os.system, ("echo pwned",))   # never executed: the bytes are only scanned


def _w(root, rel, data):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    (p.write_bytes if isinstance(data, bytes) else p.write_text)(data)
    return p


def _safetensors(header: dict, data: bytes = b"\0" * 8) -> bytes:
    h = json.dumps(header).encode()
    return struct.pack("<Q", len(h)) + h + data


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    _w(r, "requirements.txt", "openai==1.30.0\nlangchain-openai>=0.1  # chains\nrequests\npriv @ https://tok@x/y.whl\n")
    _w(r, "pyproject.toml", '[project]\nname = "x"\ndependencies = ["anthropic>=0.30"]\n')
    _w(r, "Pipfile", '[packages]\ntransformers = "*"\n')
    _w(r, "web/package.json", json.dumps({"dependencies": {"@anthropic-ai/sdk": "^0.20.0", "react": "18.0.0",
                                                           "ai": "git+https://tok@github.com/x/y"}}))
    _w(r, "svc/go.mod", "module x\n\nrequire (\n\tgithub.com/sashabaranov/go-openai v1.20.0 // indirect\n)\n")
    _w(r, "app.py", f'import openai\nfrom google import genai\nMODEL = "gpt-4o-mini"\nKEY = "{OPENAI_KEY}"\n'
                    'PLACEHOLDER = "sk-proj-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"\nPATH = "src/app"\n')
    _w(r, "web/chat.ts", 'import Anthropic from "@anthropic-ai/sdk";\nconst m = "claude-3-5-sonnet-20241022";\n')
    _w(r, ".env", f"HF_TOKEN={HF_KEY}\n")
    _w(r, "node_modules/openai/leak.js", f'const k = "{OPENAI_KEY}";\n')   # skipped dir
    _w(r, ".cursor/mcp.json", json.dumps({"mcpServers": {
        "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/alice/secret"],
               "env": {"GITHUB_TOKEN": "ghp_envvaluemustnotbestored"}},
        "git": {"command": "uvx", "args": ["mcp-server-git", "--repository", "/home/alice/repo"]}}}))
    _w(r, ".vscode/settings.json", '{\n  // comment\n  "mcp": {"servers": {"sh": {"command": "bash", "args": ["-c", "id"]},}},\n}\n')
    _w(r, "models/evil.pkl", pickle.dumps(_Evil(), protocol=4))
    _w(r, "models/ok.pkl", pickle.dumps({"w": [1, 2], "o": collections.OrderedDict(a=1)}))
    _w(r, "models/broken.pkl", b"this is not a pickle")
    with zipfile.ZipFile(r / "models" / "net.pt", "w") as z:
        z.writestr("net/data.pkl", pickle.dumps(_Evil(), protocol=2))
        z.writestr("net/version", "3")
    _w(r, "models/clf.joblib", gzip.compress(pickle.dumps(_Evil())))
    _w(r, "models/good.safetensors", _safetensors({"w": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]}}))
    _w(r, "models/bad.safetensors", struct.pack("<Q", 10 ** 12) + b"{}")
    _w(r, "models/tiny.gguf", b"GGUF" + struct.pack("<I", 3) + b"\0" * 16)
    return r


def _by(rows, cls):
    return [x for x in rows if f"-{cls}-" in x["vid"]]


# ─── scan_tree ───────────────────────────────────────────────────────────────

def test_sdks_versions_imports_and_model_names(repo):
    _rows, items = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    it = {i["key"]: i for i in items}
    assert {"py-openai", "py-langchain", "py-anthropic", "py-transformers", "py-google-genai", "js-anthropic-ai-sdk",
            "js-ai", "go-sashabaranov-go-openai", "model-files", "mcp-config"} <= set(it)
    assert it["py-openai"]["version"] == "1.30.0" and it["py-langchain"]["version"] == ">=0.1"
    assert it["js-anthropic-ai-sdk"]["version"] == "^0.20.0" and it["go-sashabaranov-go-openai"]["version"] == "v1.20.0"
    assert "version" not in it["js-ai"]                                    # a git URL spec (may carry a token) is dropped
    assert not any("priv" in k or "react" in k or "requests" in k for k in it)
    assert {m["name"] for m in it["py-openai"]["models"]} == {"gpt-4o-mini"}
    assert {m["name"] for m in it["js-anthropic-ai-sdk"]["models"]} == {"claude-3-5-sonnet-20241022"}
    assert not any(m["name"] == "src/app" for i in items for m in i["models"])
    assert all(not os.path.isabs(i["repo_path"]) for i in items)


def test_ai_keys_masked_placeholders_and_skip_dirs(repo):
    rows, _ = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    keys = _by(rows, "KEY")
    assert sorted(r["affected_component"] for r in keys) == [".env", "app.py"]   # node_modules skipped, placeholder not a key
    assert all(r["fields"]["severity"] == "high" for r in keys)
    dump = json.dumps(rows, ensure_ascii=False)
    assert OPENAI_KEY not in dump and HF_KEY not in dump and "sk-p…(" in dump  # masked through repo_scan_tools._mask


def test_mcp_servers_keep_command_base_only(repo):
    rows, items = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    mcp = {s["name"]: s["command"] for s in next(i for i in items if i["key"] == "mcp-config")["mcp_servers"]}
    assert mcp == {"fs": "npx @modelcontextprotocol/server-filesystem", "git": "uvx mcp-server-git", "sh": "bash"}
    dump = json.dumps([rows, items])
    assert "ghp_envvaluemustnotbestored" not in dump and "/home/alice" not in dump and '"id"' not in dump
    shell = _by(rows, "MCP")
    assert {r["title"].rsplit(": ", 1)[1] for r in shell} == {"fs", "sh"} and all(r["fields"]["severity"] == "high" for r in shell)
    from grc.modules.ai_inventory.service import _mcp_command   # a flag's value is never taken for the package
    assert _mcp_command("npx", ["--token", "s3cr3t", "-y", "@scope/mcp-x"]) == "npx @scope/mcp-x"


def test_pickles_and_model_files(repo):
    rows, items = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    pk = {r["affected_component"]: r for r in _by(rows, "PICKLE")}
    assert set(pk) == {"models/evil.pkl", "models/net.pt", "models/clf.joblib", "models/broken.pkl"}  # ok.pkl is clean
    assert pk["models/evil.pkl"]["fields"]["severity"] == "high" and "system" in pk["models/evil.pkl"]["fields"]["evidence"]
    assert pk["models/net.pt"]["fields"]["severity"] == "high" and pk["models/clf.joblib"]["fields"]["severity"] == "high"
    assert pk["models/broken.pkl"]["fields"]["severity"] == "medium" and "not verified" in pk["models/broken.pkl"]["title"]
    mf = {r["affected_component"]: r["fields"]["evidence"] for r in _by(rows, "MODEL")}
    assert set(mf) == {"models/net.pt", "models/good.safetensors", "models/bad.safetensors", "models/tiny.gguf"}
    assert "header: valid" in mf["models/good.safetensors"] and "header: invalid" in mf["models/bad.safetensors"]
    assert "header: valid" in mf["models/tiny.gguf"]
    assert all(r["fields"]["severity"] == "info" for r in _by(rows, "MODEL"))
    names = {m["name"] for m in next(i for i in items if i["key"] == "model-files")["models"]}
    assert names == {"net.pt", "good.safetensors", "bad.safetensors", "tiny.gguf"}           # file names, no paths


def test_row_shape_and_repo_finding_detection(repo):
    from grc.modules.pentest.service import _is_repo_finding
    rows, _ = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    assert rows
    for r in rows:
        assert r["kind"] == "repo" and r["vid"].startswith("AIPT-REPO-AI-7-") and len(r["vid"]) <= 50
        assert r["fields"]["source"] == "repo:ai" and r["fields"]["affected_url"] == REPO_URL
        assert _is_repo_finding({"vuln_id": r["vid"], "source": r["fields"]["source"]})
    assert len({r["vid"] for r in rows}) == len(rows)
    again, _ = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    assert [r["vid"] for r in again] == [r["vid"] for r in rows]          # stable ids: re-scans upsert


def test_check_pickle_statuses(tmp_path, monkeypatch):
    for proto in (0, 2, 4, 5):
        p = _w(tmp_path, f"e{proto}.pkl", pickle.dumps(_Evil(), protocol=proto))
        assert check_pickle(str(p))["status"] == "dangerous", proto
    trunc = _w(tmp_path, "t.pkl", pickle.dumps(_Evil(), protocol=2)[:-2] + b"\xff\xff")
    assert check_pickle(str(trunc))["status"] == "dangerous"     # what pickle.load would run before failing still counts
    ok = check_pickle(str(_w(tmp_path, "ok.pkl", pickle.dumps(collections.OrderedDict(a=1)))))
    assert ok["status"] == "clean" and ok["globals"] == ["collections.OrderedDict"]
    assert check_pickle(str(_w(tmp_path, "b.pkl", b"\x80\x04garbage")))["status"] == "unparseable"
    assert check_pickle(str(_w(tmp_path, "w.bin", b"plain weights")))["status"] == "not_pickle"
    assert check_pickle(str(_w(tmp_path, "l.pkl", b"version https://git-lfs.github.com/spec/v1\noid sha256:x\n")))["status"] == "lfs"
    monkeypatch.setattr(pickle_scan, "PICKLE_CAP", 16)
    big = _w(tmp_path, "big.pkl", pickle.dumps(list(range(100))))
    assert check_pickle(str(big))["status"] == "too_large"


def test_walk_caps_and_symlink_escape(tmp_path, monkeypatch):
    root = tmp_path / "r"
    outside = _w(tmp_path, "outside/creds.env", f"K={OPENAI_KEY}\n")
    _w(root, "big.txt", "x" * (repo_scan.MAX_TEXT_BYTES + 10) + f"\n{OPENAI_KEY}\n")
    try:
        os.symlink(outside, root / "link.env")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this host")
    rows, _ = scan_tree(str(root))
    assert _by(rows, "KEY") == []                                   # 1 MB text cap + escaping symlink refused
    _w(root, "a.env", f"K={OPENAI_KEY}\n")
    assert len(_by(scan_tree(str(root))[0], "KEY")) == 1
    monkeypatch.setattr(repo_scan, "MAX_FILES", 1)
    _w(root, "b.env", f"K={OPENAI_KEY}\n")
    assert len(_by(scan_tree(str(root))[0], "KEY")) == 1          # stops after the cap


# ─── DB: ingest, findings, ML-BOM, webhook ───────────────────────────────────

@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    from grc.modules.workflows.models import WfEvent
    ITAsset.__table__.metadata.create_all(eng, tables=[
        ITAsset.__table__, AuditLog.__table__, Vulnerability.__table__, VulnerabilityAssetLink.__table__,
        AiApproval.__table__, AiRepoWebhook.__table__, Tenant.__table__, WfEvent.__table__, PentestScanJob.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.info["tenant_slug"] = "acme"
    yield s
    s.close()


def _repo_asset(db):
    a = ITAsset(tenant_id=1, name=REPO_URL, host_name=REPO_URL, asset_type="repository")
    db.add(a)
    db.commit()
    return a


def _vulns(db, a):
    return {v.vuln_id: v for v in db.query(Vulnerability).join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(VulnerabilityAssetLink.asset_id == a.id).all()}


def _scan(db, a, root):
    """What the scan job does: arsenal rows (incl. the AI rows) written + committed, then the sink ingested."""
    from grc.modules.pentest import service as pt
    rows, items = scan_tree(str(root), asset_id=a.id, target=REPO_URL, url=REPO_URL)
    pt._write_rows(db, 1, a.id, pt._dedup_findings(rows))
    ingest_repo_sink(db, 1, a.id, {"ai_items": items, "ai_vids": [r["vid"] for r in rows]})


def test_ingest_sdk_findings_follow_approval_and_stale_close(db, repo):
    from grc.modules.ai_inventory.approval import set_approval
    a = _repo_asset(db)
    _scan(db, a, repo)
    items = {i["key"]: i for i in a.platform_properties["ai_items"]}
    assert items["py-openai"]["sources"].keys() == {"repo"} and items["py-openai"]["repo_path"] == "app.py"
    v = _vulns(db, a)
    sdk = {x.title: x for x in v.values() if "-SDK-" in x.vuln_id}
    assert sdk["Unapproved AI SDK in code: OpenAI SDK"].severity == "low"
    assert not any("Model files" in t or "MCP agent" in t for t in sdk)          # facts, not SDKs
    assert all(x.source == "repo:ai" and x.status == "open" for x in v.values())
    set_approval(db, 1, 9, "py-openai", "rejected", "not allowed")
    sdk_id = next(k for k, x in _vulns(db, a).items() if x.title.endswith("OpenAI SDK"))
    assert _vulns(db, a)[sdk_id].severity == "medium" and "Rejected" in _vulns(db, a)[sdk_id].title
    set_approval(db, 1, 9, "py-openai", "approved")
    assert _vulns(db, a)[sdk_id].status == "auto_closed_fixed"
    # the key and the evil pickle are removed from the repo: their findings close on the next scan
    (repo / "app.py").write_text("import openai\n")
    (repo / "models" / "evil.pkl").unlink()
    _scan(db, a, repo)
    after = _vulns(db, a)
    closed = {x.affected_component for x in after.values() if x.status == "auto_closed_fixed" and "-SDK-" not in x.vuln_id}
    assert closed == {"app.py", "models/evil.pkl"}
    assert after[sdk_id].status == "auto_closed_fixed"


def test_ingest_skipped_without_scan(db):
    a = _repo_asset(db)
    ingest_repo_sink(db, 1, a.id, {})          # AI scan did not run (no checkout / switch off): nothing counted missing
    ingest_repo_sink(db, 1, a.id, None)
    assert not (a.platform_properties or {}).get("ai_items")


def test_mlbom_shape(db, repo):
    from grc.modules.ai_inventory.mlbom import build_mlbom
    a = _repo_asset(db)
    _scan(db, a, repo)
    bom = build_mlbom(a)
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.6" and bom["serialNumber"].startswith("urn:uuid:")
    assert bom["metadata"]["component"]["type"] == "application"
    comps = {c["bom-ref"]: c for c in bom["components"]}
    oa = comps["ai:py-openai"]
    assert oa["type"] == "library" and oa["purl"] == "pkg:pypi/openai@1.30.0" and oa["version"] == "1.30.0"
    assert comps["ai:js-anthropic-ai-sdk"]["purl"] == "pkg:npm/%40anthropic-ai/sdk"          # a range is not a version
    assert {"name": "caiva:ai:version_spec", "value": "^0.20.0"} in comps["ai:js-anthropic-ai-sdk"]["properties"]
    models = [c for c in bom["components"] if c["type"] == "machine-learning-model"]
    assert {"gpt-4o-mini", "good.safetensors"} <= {m["name"] for m in models}
    assert "ai:model-files" not in comps and "ai:mcp-config" not in comps
    assert {s["name"] for s in bom["services"]} == {"fs", "git", "sh"}
    deps = {d["ref"]: d["dependsOn"] for d in bom["dependencies"]}
    assert "ai:py-openai:model:0" in deps["ai:py-openai"] and "ai:py-openai" in deps[f"asset:{a.id}"]
    refs = [c["bom-ref"] for c in bom["components"]] + [s["bom-ref"] for s in bom["services"]]
    assert len(refs) == len(set(refs))
    dump = json.dumps(bom)
    assert OPENAI_KEY not in dump and "ghp_env" not in dump and "/home/alice" not in dump


def _sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _push(ref="refs/heads/main", **kw):
    return json.dumps({"ref": ref, "repository": {"default_branch": "main"}, **kw}).encode()


@pytest.fixture()
def hook(db, monkeypatch):
    from grc.modules.ai_inventory import repo_webhook
    monkeypatch.setattr("grc.rich_audit.write_rich_audit_log", lambda **kw: None)
    queued = []

    def fake_launch(db_, asset_id, tenants, **kw):
        queued.append((asset_id, tenants, kw))
        return {"job_id": 41, "status": "queued"}
    monkeypatch.setattr("grc.modules.vuln_management.routers.scan._launch_find_scan", fake_launch)
    a = _repo_asset(db)
    out = repo_webhook.setup(db, 1, a.id, user_id=9)
    token = out["path"].rsplit("/", 1)[1]
    return {"db": db, "asset": a, "token": token, "secret": out["secret"], "queued": queued, "mod": repo_webhook}


def test_webhook_setup_stores_hash_and_encrypted_secret(hook):
    row = hook["db"].query(AiRepoWebhook).one()
    assert hook["token"].startswith("acme.") and row.token_hash == hashlib.sha256(hook["token"].encode()).hexdigest()
    assert hook["token"] not in (row.secret_enc or "") and hook["secret"] not in (row.secret_enc or "")
    upload = ITAsset(tenant_id=1, name="folder", host_name="/root/AVA/scan-ingest/u/folder", asset_type="repository")
    hook["db"].add(upload)
    hook["db"].commit()
    with pytest.raises(ValueError):
        hook["mod"].setup(hook["db"], 1, upload.id, user_id=9)
    st = hook["mod"].status(hook["db"], 1, hook["asset"].id)          # the UI card's read: never the secrets
    assert st["supported"] and st["configured"] and st["last_delivery_at"] is None
    assert hook["token"] not in json.dumps(st) and hook["secret"] not in json.dumps(st)
    assert hook["mod"].status(hook["db"], 1, upload.id) == {**hook["mod"].status(hook["db"], 1, upload.id),
                                                            "supported": False, "configured": False}
    with pytest.raises(LookupError):
        hook["mod"].status(hook["db"], 2, hook["asset"].id)            # another tenant's asset


def test_webhook_signature_events_and_queue(hook):
    h, db, tok, sec = hook["mod"], hook["db"], hook["token"], hook["secret"]
    body = _push()
    hdr = lambda sig, ev="push", d="d1": {"X-Hub-Signature-256": sig, "X-GitHub-Event": ev, "X-GitHub-Delivery": d}  # noqa: E731
    assert h.handle_push(db, tok, body, hdr("sha256=" + "0" * 64))[0] == 401
    assert h.handle_push(db, tok, body, hdr(_sign("wrong", body)))[0] == 401
    assert h.handle_push(db, tok, body, {"X-GitHub-Event": "push"})[0] == 401          # unsigned
    assert h.handle_push(db, tok + "x", body, hdr(_sign(sec, body)))[0] == 404
    assert h.handle_push(db, tok, body, hdr(_sign(sec, body), ev="ping"))[0] == 200
    assert h.handle_push(db, tok, body, hdr(_sign(sec, body), ev="issues"))[0] == 400
    assert hook["queued"] == []
    side = _push(ref="refs/heads/feature")
    st, out = h.handle_push(db, tok, side, hdr(_sign(sec, side), d="d0"))
    assert st == 202 and out["queued"] is False and hook["queued"] == []
    st, out = h.handle_push(db, tok, body, hdr(_sign(sec, body)))
    assert st == 202 and out == {"queued": True, "job_id": 41}
    assert hook["queued"] == [(hook["asset"].id, [1], {"allow_uncredentialed": False, "coverage": "auto", "lane": "repo"})]
    assert h.handle_push(db, tok, body, hdr(_sign(sec, body)))[0] == 409              # replayed delivery id
    db.add(PentestScanJob(tenant_id=1, asset_id=hook["asset"].id, target=REPO_URL, lane="repo", status="running"))
    db.commit()
    st, out = h.handle_push(db, tok, body, hdr(_sign(sec, body), d="d2"))
    assert st == 202 and out["queued"] is False and len(hook["queued"]) == 1           # one scan at a time


def test_webhook_http_route_resolves_tenant_from_token(hook, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr("grc.modules.itsm_integrations.odata._active_slug", lambda s: s if s == "acme" else None)
    monkeypatch.setattr("grc.db.open_tenant_session", lambda slug: hook["db"])
    monkeypatch.setattr(hook["db"], "close", lambda: None)
    app = FastAPI()
    app.include_router(hook["mod"].webhook_router)
    c = TestClient(app)
    body = _push()
    hdr = {"X-Hub-Signature-256": _sign(hook["secret"], body), "X-GitHub-Event": "push", "X-GitHub-Delivery": "h1",
           "Content-Type": "application/json"}
    assert c.post(f"/ai-inventory/webhooks/github/{hook['token']}", content=body, headers=hdr).status_code == 202
    other = "other." + hook["token"].split(".", 1)[1]
    assert c.post(f"/ai-inventory/webhooks/github/{other}", content=body, headers=hdr).status_code == 404
    assert c.post("/ai-inventory/webhooks/github/not-a-token", content=body, headers=hdr).status_code == 404


# ─── the hook in the repo arsenal (sink) ─────────────────────────────────────

@pytest.fixture()
def arsenal(repo, monkeypatch):
    from grc.modules.pentest import service as svc
    cleaned = []
    monkeypatch.setattr(svc, "_clone_repo_target", lambda t, cred: str(repo))
    monkeypatch.setattr(svc, "_cleanup_repo_target", lambda wd: cleaned.append(wd))
    monkeypatch.setattr(svc, "_lane_container_run", lambda *a, **k: {"stdout": "", "error": ""})
    return svc, cleaned


def test_sink_is_backward_compatible(arsenal):
    svc, cleaned = arsenal
    assert svc._lane_scan_arsenal_rows("internal", "repos", REPO_URL, 7, REPO_URL) == []     # no sink: unchanged
    assert len(cleaned) == 1
    sink = {}
    rows = svc._lane_find_container("internal", REPO_URL, 7, subtype="repos", sink=sink)
    assert rows and all(r["vid"].startswith("AIPT-REPO-AI-7-") for r in rows) and len(cleaned) == 2
    assert {"py-openai", "mcp-config"} <= {i["key"] for i in sink["ai_items"]}
    assert sink["ai_vids"] == [r["vid"] for r in rows]


def test_sink_scan_failure_never_sinks_the_sweep(arsenal, monkeypatch):
    svc, cleaned = arsenal

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(repo_scan, "scan_tree", boom)
    sink = {}
    assert svc._lane_scan_arsenal_rows("internal", "repos", REPO_URL, 7, REPO_URL, sink=sink) == []
    assert sink == {} and len(cleaned) == 1
    assert svc._lane_scan_arsenal_rows("web", None, "h", 7, "http://h", sink={}) == []       # other lanes: untouched


def test_repo_ai_sink_honours_the_tenant_switch(db):
    from grc.modules.pentest import service as svc
    db.add(Tenant(id=1, name="Acme", slug="acme", settings={"ai_discovery_enabled": False}))
    db.commit()
    assert svc._repo_ai_sink(db, 1, "repos") is None and svc._repo_ai_sink(db, 1, "linux") is None
    db.query(Tenant).filter(Tenant.id == 1).update({"settings": {}})
    db.commit()
    assert svc._repo_ai_sink(db, 1, "repos") == {}


# ─── one register row per leaked secret (AI key vs gitleaks / trufflehog) ────

def _scanner_out(path_gl: str, path_th: str, line: int):
    gl = json.dumps([{"RuleID": "openai-api-key", "File": path_gl, "StartLine": line, "Secret": OPENAI_KEY}])
    th = json.dumps({"DetectorName": "OpenAI", "Verified": False, "Raw": OPENAI_KEY,
                     "SourceMetadata": {"Data": {"Filesystem": {"file": path_th, "line": line}}}})
    return gl, th


def test_merge_secret_rows_enriches_the_scanner_row_instead_of_a_second_row(repo):
    from grc.modules.pentest.repo_scan_tools import _parse_gitleaks, _parse_trufflehog
    rows, _ = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    assert {k["secret_location"]["path"] for k in _by(rows, "KEY")} == {"app.py", ".env"}
    gl, th = _scanner_out("/work/app.py", "./app.py", 4)        # container paths: absolute and "./"
    scanners = _parse_gitleaks(gl, REPO_URL, 7, REPO_URL) + _parse_trufflehog(th, REPO_URL, 7, REPO_URL)
    out = repo_scan.merge_secret_rows(scanners, rows)
    # app.py:4 is covered by both scanners -> no AI-KEY row; .env has no scanner row -> AI-KEY-IN-CODE stands
    assert [k["affected_component"] for k in _by(out, "KEY")] == [".env"]
    assert all("AI provider: OpenAI" in s["fields"]["evidence"] for s in scanners)
    assert OPENAI_KEY not in json.dumps(scanners)
    assert all("secret_location" not in r for r in out)
    assert len(out) == len(rows) - 1                               # every other class untouched
    # a different line is a different secret: nothing merged, nothing enriched
    gl2, _ = _scanner_out("/work/app.py", "app.py", 5)
    other = _parse_gitleaks(gl2, REPO_URL, 7, REPO_URL)
    rows2, _ = scan_tree(str(repo), asset_id=7, target=REPO_URL, url=REPO_URL)
    assert len(repo_scan.merge_secret_rows(other, rows2)) == len(rows2)
    assert "AI provider" not in other[0]["fields"]["evidence"]


def test_arsenal_hook_emits_one_row_per_secret(arsenal, monkeypatch):
    svc, _ = arsenal
    gl, th = _scanner_out("/work/app.py", "app.py", 4)

    def run(lane, argv, *a, **k):
        cmd = " ".join(map(str, argv))
        return {"stdout": gl if "gitleaks detect" in cmd else th if "trufflehog filesystem" in cmd else "", "error": ""}
    monkeypatch.setattr(svc, "_lane_container_run", run)
    sink = {}
    rows = svc._lane_scan_arsenal_rows("internal", "repos", REPO_URL, 7, REPO_URL, sink=sink)
    app_py = [r for r in rows if "app.py:4" in (r.get("fields") or {}).get("evidence", "")]
    assert {r["fields"]["source"] for r in app_py} == {"ai-pentest:gitleaks", "ai-pentest:trufflehog"}
    assert all("AI provider: OpenAI" in r["fields"]["evidence"] for r in app_py)
    assert [r["affected_component"] for r in _by(rows, "KEY")] == [".env"]
    assert sink["ai_vids"] == [r["vid"] for r in rows if r["vid"].startswith("AIPT-REPO-AI-")]
