"""AI gateway: the calling PC per request (address, X-Forwarded-For only from a trusted proxy, inventory match, request
log fields and filter, by-PC stats), keys issued in bulk per person / team (each secret once, audited, tenant-scoped),
and going around the gateway (network-watch rows of programs that reached a provider directly). Same fakes as
test_ai_gateway_customer (httpx.MockTransport providers, sqlite tenants)."""
import hashlib
import json
import socket
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from grc.ai_gateway.customer import bypass, callers
from grc.ai_gateway.customer.models import AiGatewayKey, AiGatewayRequest
from grc.models import AuditLog, ITAsset
from grc.modules.ai_observability.models import AiObsNetUsage
from tests.test_ai_gateway_customer import api, connect, env, rows, setup_gateway, use  # noqa: F401 - env: fixture

URL = "/ai-gateway/v1/chat/completions"
BODY = {"model": "chat-default", "messages": [{"role": "user", "content": "x"}]}


def req(peer, xff=None):
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers={"x-forwarded-for": xff} if xff else {})


def call(state, key, peer, xff=None):
    headers = {"Authorization": f"Bearer {key}", **({"X-Forwarded-For": xff} if xff else {})}
    r = TestClient(state["app"], client=(peer, 50000)).post(URL, json=BODY, headers=headers)
    assert r.status_code == 200, r.text


def inventory(state, *assets):
    db = state["db"]
    for m in (ITAsset, AiObsNetUsage):
        m.__table__.create(db.get_bind(), checkfirst=True)
    out = []
    for i, (name, ip, known) in enumerate(assets, start=1):
        a = ITAsset(tenant_id=1, name=name, host_name=name, asset_type="infrastructure", ip_address=ip, known_ips=known)
        db.add(a)
        db.flush()
        out.append(a.id)
    db.commit()
    callers._cache.clear()
    return out


# ─── the caller's address ────────────────────────────────────────────────────

def test_client_ip_believes_forwarded_for_only_from_a_trusted_proxy():
    assert callers.client_ip(req("10.0.0.7")) == "10.0.0.7"
    assert callers.client_ip(req("10.0.0.7", "6.6.6.6")) == "10.0.0.7"          # a PC cannot claim another address
    assert callers.client_ip(req("192.168.1.9", "6.6.6.6")) == "192.168.1.9"    # private peers are not proxies
    assert callers.client_ip(req("127.0.0.1", "6.6.6.6, 10.0.0.8")) == "10.0.0.8"   # right-most hop nginx added
    assert callers.client_ip(req("127.0.0.1", "10.0.0.8, 127.0.0.1")) == "10.0.0.8"
    assert callers.client_ip(req("127.0.0.1")) == "127.0.0.1"
    assert callers.client_ip(req("testclient")) is None and callers.client_ip(req("127.0.0.1", "not-an-ip")) is None
    assert callers.client_ip(req("::1", "fe80::1%eth0")) is None


def test_each_call_stores_its_address_and_the_matching_asset(env):
    k = setup_gateway(env)
    pc, laptop = inventory(env, ("FIN-PC-01", "10.1.2.3", None), ("HR-LAPTOP", "10.9.9.9", ["10.1.2.50"]))
    call(env, k["key"], "10.1.2.3")
    call(env, k["key"], "10.1.2.50")                       # an older address of the laptop (known_ips)
    call(env, k["key"], "127.0.0.1", xff="10.1.2.3")       # through the local proxy
    call(env, k["key"], "10.7.7.7")                        # not in the inventory
    got = [(r.client_ip, r.host_asset_id) for r in rows(env)]
    assert got == [("10.1.2.3", pc), ("10.1.2.50", laptop), ("10.1.2.3", pc), ("10.7.7.7", None)]


def test_matching_is_cached_and_a_failed_match_never_loses_the_row(env, monkeypatch):
    k = setup_gateway(env)
    (pc,) = inventory(env, ("FIN-PC-01", "10.1.2.3", None))
    seen = []
    real = callers._lookup
    monkeypatch.setattr(callers, "_lookup", lambda db, tid, ip: seen.append(ip) or real(db, tid, ip))
    call(env, k["key"], "10.1.2.3")
    call(env, k["key"], "10.1.2.3")
    assert seen == ["10.1.2.3"]
    callers._cache.clear()

    def boom(db, tid, ip):
        raise RuntimeError("inventory down")
    monkeypatch.setattr(callers, "_lookup", boom)
    call(env, k["key"], "10.1.2.3")
    assert [(r.client_ip, r.host_asset_id) for r in rows(env)][-1] == ("10.1.2.3", None)


def test_request_log_shows_and_filters_by_pc_and_stats_break_down_by_pc(env):
    k = setup_gateway(env)
    (pc,) = inventory(env, ("FIN-PC-01", "10.1.2.3", None))
    call(env, k["key"], "10.1.2.3")
    call(env, k["key"], "10.1.2.3")
    call(env, k["key"], "10.7.7.7")
    page = api(env).get("/ai-gateway/requests").json()
    assert {(i["client_ip"], (i["host"] or {}).get("name")) for i in page["items"]} == {("10.1.2.3", "FIN-PC-01"),
                                                                                        ("10.7.7.7", None)}
    assert page["facets"]["hosts"] == [{"id": pc, "name": "FIN-PC-01"}]
    assert api(env).get(f"/ai-gateway/requests?host_id={pc}").json()["total"] == 2
    assert api(env).get("/ai-gateway/requests?q=10.7.7").json()["total"] == 1
    one = page["items"][0]["id"]
    detail = api(env).get(f"/ai-gateway/requests/{one}").json()
    assert detail["client_ip"] and "host" in detail
    hosts = api(env).get("/ai-gateway/overview?range=24h").json()["by_host"]
    assert [(h["label"], h["id"], h["ip"], h["requests"], h["keys"]) for h in hosts] == [
        ("FIN-PC-01", pc, "10.1.2.3", 2, 1), ("Unknown machine", None, "10.7.7.7", 1, 1)]
    assert hosts[0]["tokens_in"] == 24 and hosts[0]["last_seen"]


# ─── keys for several people ─────────────────────────────────────────────────

OWNERS = [{"name": "Jane Roe", "email": "jane@bank.local", "team": "Finance"},
          {"name": "Ali Khan", "email": "ali@bank.local", "team": "Finance"},
          {"name": "Risk team", "owner_type": "team"}]


def test_bulk_issue_returns_each_secret_once_audits_each_key_and_stays_in_its_tenant(env):
    setup_gateway(env)
    r = api(env).post("/ai-gateway/keys/bulk", json={"owners": OWNERS, "allowed_routes": ["chat-default"],
                                                     "budget_usd": 25, "rpm_limit": 30})
    assert r.status_code == 201, r.text
    made = r.json()["keys"]
    secrets = [m["key"] for m in made]
    assert r.json()["count"] == 3 and len(set(secrets)) == 3 and all(s.startswith("cvk_bank-a.") for s in secrets)
    assert [(m["name"], m["owner"], m["owner_type"], m["owner_email"], m["owner_team"]) for m in made] == [
        ("Jane Roe", "Jane Roe", "person", "jane@bank.local", "Finance"),
        ("Ali Khan", "Ali Khan", "person", "ali@bank.local", "Finance"), ("Risk team", "Risk team", "team", None, None)]
    assert all(m["budget_usd"] == 25 and m["rpm_limit"] == 30 and m["allowed_routes"] == ["chat-default"] for m in made)
    listed = json.dumps(api(env).get("/ai-gateway/keys").json())
    assert not any(s in listed for s in secrets)
    stored = env["db"].query(AiGatewayKey).all()
    assert {k.key_hash for k in stored} >= {hashlib.sha256(s.encode()).hexdigest() for s in secrets}
    audits = env["db"].query(AuditLog).filter(AuditLog.resource_type == "ai_gateway_key").all()
    assert len(audits) == 4 and not any(s in json.dumps([str(a.changes) for a in audits]) for s in secrets)
    other = use(env, "bank-b", 1)
    assert other.get("/ai-gateway/keys").json()["keys"] == []


def test_bulk_issue_checks_every_line_first_and_needs_an_administrator(env):
    setup_gateway(env)
    before = env["db"].query(AiGatewayKey).count()
    bad = api(env).post("/ai-gateway/keys/bulk", json={"owners": OWNERS + [{"name": "X", "email": "not-mail"}]})
    assert bad.status_code == 422 and env["db"].query(AiGatewayKey).count() == before
    unknown = api(env).post("/ai-gateway/keys/bulk", json={"owners": OWNERS, "allowed_routes": ["nope"]})
    assert unknown.status_code == 422 and env["db"].query(AiGatewayKey).count() == before
    viewer = use(env, "bank-a", 2)
    assert viewer.post("/ai-gateway/keys/bulk", json={"owners": OWNERS}).status_code == 403


# ─── going around the gateway ────────────────────────────────────────────────

def watch(state, host_id, service, process, user="BANK\\jane", tenant_id=1, ago=timedelta(hours=1)):
    at = datetime.utcnow() - ago
    state["db"].add(AiObsNetUsage(tenant_id=tenant_id, host_asset_id=host_id, day=at.date(), service=service,
                                  user_name=user, process=process, match="dns", origin="agent", first_seen=at,
                                  last_seen=at, minutes=3, connections=4, last_minute=1))
    state["db"].commit()


def test_bypass_lists_programs_that_reached_a_connected_provider_directly(env, monkeypatch):
    setup_gateway(env)                                       # an OpenAI connection: OpenAI is what the gateway fronts
    pc, server, other = inventory(env, ("FIN-PC-01", "10.1.2.3", None), (socket.gethostname(), "10.0.0.2", None),
                                  ("DEV-PC", "10.1.2.4", None))
    watch(env, pc, "openai", "python.exe")                   # counts
    watch(env, pc, "openai", "chrome.exe")                   # web chat: not an API call around the gateway
    watch(env, pc, "openai", r"C:\Users\jane\AppData\ChatGPT.exe")
    watch(env, pc, "anthropic", "node.exe")                  # no Anthropic connection: not a gateway provider
    watch(env, server, "openai", "python3")                  # the CAIVA server's own calls
    watch(env, other, "openai", "app.exe", ago=timedelta(days=10))   # outside the range
    v = api(env).get("/ai-gateway/bypass?range=7d").json()
    assert [(r["host_id"], r["host_name"], r["process"], r["service"]) for r in v["rows"]] == [
        (pc, "FIN-PC-01", "python.exe", "openai")]
    assert v["pcs"] == 1 and v["programs"] == 1 and v["network_watch"] is True
    assert v["services"] == [{"key": "openai", "name": "OpenAI (ChatGPT, API)"}] and "only CAIVA holds" in v["advice"]
    connect(env, "anthropic", name="Claude")
    assert {r["process"] for r in api(env).get("/ai-gateway/bypass").json()["rows"]} == {"python.exe", "node.exe"}

    from grc.modules.pentest import service as pt
    written = []
    monkeypatch.setattr(pt, "_dedup_findings", lambda rows: rows)
    monkeypatch.setattr(pt, "_write_rows", lambda db, tid, asset, rows: written.extend((tid, asset, r) for r in rows) or len(rows))
    r = api(env).post("/ai-gateway/bypass/findings", json={"range": "7d"})
    assert r.status_code == 200 and r.json() == {"findings": 2, "pcs": 1}
    assert {(tid, asset, w["fields"]["source"], w["fields"]["severity"]) for tid, asset, w in written} == {
        (1, pc, "gateway:ai", "medium")}
    assert all("only CAIVA holds a working one" in w["fields"]["recommendation"] for _, _, w in written)
    assert env["db"].query(AuditLog).filter(AuditLog.resource_type == "ai_gateway_bypass").count() == 1
    assert use(env, "bank-a", 2).post("/ai-gateway/bypass/findings", json={}).status_code == 403


def test_bypass_is_tenant_scoped_and_empty_without_a_connection(env):
    (pc,) = inventory(env, ("FIN-PC-01", "10.1.2.3", None))
    watch(env, pc, "openai", "python.exe")
    v = api(env).get("/ai-gateway/bypass").json()
    assert v["services"] == [] and v["rows"] == [] and v["network_watch"] is True
    connect(env, "openai")
    watch(env, pc, "openai", "other.exe", tenant_id=99)      # another tenant's row in the same table
    assert [r["process"] for r in api(env).get("/ai-gateway/bypass").json()["rows"]] == ["python.exe"]
    assert bypass.counts("C:/Program Files/Google/Chrome/chrome.exe") is False and bypass.counts("python") is True


def test_new_columns_are_added_to_an_existing_table():
    from sqlalchemy import create_engine, inspect, text
    from grc.ai_gateway.customer.models import ensure_columns
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE grc_ai_gateway_requests (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE grc_ai_gateway_keys (id INTEGER PRIMARY KEY)"))
    ensure_columns(eng)
    ensure_columns(eng)                                       # a second start changes nothing
    cols = lambda t: {c["name"] for c in inspect(eng).get_columns(t)}
    assert {"client_ip", "host_asset_id"} <= cols("grc_ai_gateway_requests")
    assert {"owner_type", "owner_email", "owner_team"} <= cols("grc_ai_gateway_keys")
