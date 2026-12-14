"""AI Observability > PCs (pcs.py, GET /ai-observability/pcs[/{id}]): the per-PC list (union of apps, keys, AI traffic
and gateway calls), search, tenant scoping, and one PC's four sections: keys (a gone key shown as gone, the bank's
key matched), AI traffic, gateway calls (guardrail names, never a hit's detail) and apps with their listed chats
(a hidden session is not counted). sqlite, no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ai-obs-pcs-throwaway")

import hashlib
import json
from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.ai_gateway.customer.models import AiGatewayBlockedHost, AiGatewayKey, AiGatewayRefusal, AiGatewayRequest
from grc.models import AuditLog, GRCUser, ITAsset, Permission, Role, RolePermission, Tenant, UserRole, get_db
from grc.modules.ai_keys.models import AiKeySighting
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.ai_observability import pcs
from grc.modules.ai_observability.models import (AiObsNetUsage, AiObsRuleHit, AiObsSession, AiObsSource, AiObsTurn)

BANK_KEY = "sk-proj-made-up-0123456789abcdefWXYZ"      # not a real key
NOW = datetime.utcnow().replace(microsecond=0)
AGO = NOW - timedelta(hours=2)


def fp(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def sighting(tid, host, key, where, gone=None, provider="openai"):
    return AiKeySighting(tenant_id=tid, host_asset_id=host, provider=provider, fp=fp(key), hint=key[-4:], kind="env",
                         where=where, scope="user", os_user="alice", app="shell profile", origin="agent",
                         first_seen=AGO, last_seen=AGO, gone_at=gone)


def chat(sid, source, key, merged_into=None, turns=True):
    out = [AiObsSession(id=sid, tenant_id=1, source_id=source, session_key=key, started_at=AGO, last_at=AGO,
                        user_name="alice", title="Quarterly report", merged_into=merged_into)]
    if turns:
        out.append(AiObsTurn(tenant_id=1, session_id=sid, source_id=source, trace_id=f"t{sid}", started_at=AGO,
                             ended_at=AGO))
    return out


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Role, UserRole, Permission, RolePermission, AuditLog, ITAsset, AiModelConnection,
              AiKeySighting, AiObsSource, AiObsSession, AiObsTurn, AiObsNetUsage, AiObsRuleHit, AiGatewayRequest,
              AiGatewayRefusal, AiGatewayKey, AiGatewayBlockedHost):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email="a@bank.local", settings={}),
               Tenant(id=2, name="Bank B", slug="bank-b", primary_contact_email="b@bank.local", settings={})])
    s.add_all([ITAsset(id=10, tenant_id=1, name="PC-ALICE", host_name="PC-ALICE", ip_address="10.0.0.10", asset_type="infrastructure"),
               ITAsset(id=11, tenant_id=1, name="PC-BOB", host_name="PC-BOB", ip_address="10.0.0.11", asset_type="infrastructure"),
               ITAsset(id=12, tenant_id=1, name="PC-IDLE", host_name="PC-IDLE", asset_type="infrastructure"),
               ITAsset(id=20, tenant_id=2, name="PC-OTHER-BANK", host_name="PC-OTHER-BANK", asset_type="infrastructure")])
    c = AiModelConnection(id=5, tenant_id=1, name="OpenAI prod", provider="openai", base_url="https://api.openai.com/v1")
    c.seal(BANK_KEY)
    s.add(c)
    # PC-ALICE: two apps (one with a listed chat, a merged copy and an app's own job), the bank key + a gone personal key,
    # AI traffic, two gateway calls (one blocked) and a refusal
    s.add_all([AiObsSource(id=1, tenant_id=1, fingerprint="a", service_name="claude-code", catalogue_key="claude-code",
                           host_asset_id=10, sync_origin="agent", models_seen=["claude-sonnet"], first_seen=AGO, last_seen=AGO),
               AiObsSource(id=2, tenant_id=1, fingerprint="b", service_name="codex", host_asset_id=10, first_seen=AGO, last_seen=AGO),
               AiObsSource(id=3, tenant_id=1, fingerprint="n", service_name="AI network watch", host_asset_id=10,
                           first_seen=AGO, last_seen=AGO),
               AiObsSource(id=9, tenant_id=2, fingerprint="x", service_name="claude-code", host_asset_id=20, first_seen=AGO, last_seen=AGO)])
    s.flush()
    s.add_all(chat(100, 1, "s1") + chat(101, 1, "s1-copy", merged_into=100) + chat(102, 1, "job", merged_into=0)
              + chat(103, 2, "empty", turns=False))
    s.add_all([sighting(1, 10, BANK_KEY, "OPENAI_API_KEY"),
               sighting(1, 10, "sk-ant-personal-QRST", "ANTHROPIC_API_KEY", gone=AGO, provider="anthropic"),
               sighting(2, 20, BANK_KEY, "OPENAI_API_KEY")])
    s.add(AiObsNetUsage(tenant_id=1, host_asset_id=11, day=date.today(), service="openai", user_name="bob",
                        process="chrome.exe", match="dns", origin="agent", first_seen=AGO, last_seen=AGO, minutes=12,
                        connections=30))
    s.add(AiObsNetUsage(tenant_id=1, host_asset_id=10, day=date.today(), service="anthropic", user_name="alice",
                        process="claude.exe", match="dns", origin="agent", first_seen=AGO, last_seen=AGO, minutes=5,
                        connections=9))
    s.add_all([AiGatewayRequest(tenant_id=1, request_id="r1", created_at=AGO, endpoint="chat", key_name="alice-key",
                                user_ref="alice", host_asset_id=10, model="gpt-4o", status_code=200, outcome="ok",
                                guardrail_decision="redacted",
                                guardrail_hits=[{"guardrail": "pii", "mode": "redact", "action": "redacted",
                                                 "detail": "CNIC 35202-1234567-1", "count": 1}]),
               AiGatewayRequest(tenant_id=1, request_id="r2", created_at=AGO, endpoint="chat", key_name="alice-key",
                                host_asset_id=10, model="gpt-4o", status_code=403, outcome="blocked",
                                guardrail_decision="blocked"),
               AiGatewayRefusal(tenant_id=1, minute=AGO, client_ip="10.0.0.10", key_prefix="sk-pro…", reason="invalid_key",
                                host_asset_id=10, count=3, first_at=AGO, last_at=AGO)])
    s.add(AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=1, session_id=100, host_asset_id=10,
                       subject="secret", created_at=AGO))
    s.add(AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=1, host_asset_id=10, superseded=True,
                       created_at=AGO))
    s.commit()
    yield s
    s.close()


def test_the_list_has_every_pc_with_ai_evidence_and_its_columns(db):
    out = pcs.pc_list(db, 1)
    by = {r["host_id"]: r for r in out["rows"]}
    assert out["total"] == 2 and set(by) == {10, 11}          # PC-IDLE has no AI evidence; tenant 2's PC is not listed
    a = by[10]
    assert a["host_name"] == "PC-ALICE" and a["ip"] == "10.0.0.10"
    assert a["apps"] == {"count": 2, "names": ["claude-code", "codex"]}    # the network-watch source is not an app
    assert a["keys"] == {"count": 1, "providers": ["openai"]}               # the gone key is not counted
    assert a["ai_services"] == ["Anthropic (Claude, API)"]
    assert a["gateway"] == {"calls": 2, "blocked": 1, "refused": 3}
    assert a["chats"] == 1                                    # the copy, the app's job and the turn-less file are not chats
    assert by[11]["apps"]["count"] == 0 and by[11]["ai_services"] == ["OpenAI (ChatGPT, API)"] and by[11]["keys"]["count"] == 0


def test_search_by_name_or_ip_and_paging(db):
    assert [r["host_id"] for r in pcs.pc_list(db, 1, q="bob")["rows"]] == [11]
    assert [r["host_id"] for r in pcs.pc_list(db, 1, q="10.0.0.10")["rows"]] == [10]
    assert pcs.pc_list(db, 1, q="nothing-like-this")["total"] == 0
    assert pcs.pc_list(db, 1, q="100%_")["total"] == 0        # LIKE wildcards are literal
    page = pcs.pc_list(db, 1, limit=1)
    assert page["total"] == 2 and len(page["rows"]) == 1
    assert pcs.pc_list(db, 1, limit=500)["limit"] == pcs.PAGE_MAX


def test_tenant_scoping(db):
    other = pcs.pc_list(db, 2)
    assert [r["host_id"] for r in other["rows"]] == [20]
    assert other["rows"][0]["keys"]["count"] == 1 and other["rows"][0]["gateway"]["calls"] == 0
    assert pcs.pc_detail(db, 2, 10) is None                   # tenant 1's PC is not tenant 2's
    d = pcs.pc_detail(db, 2, 20)
    assert d["keys"][0]["account"] is None                    # tenant 1's account is not tenant 2's bank key


def test_detail_sections(db):
    d = pcs.pc_detail(db, 1, 10)
    assert d["host"] == {"id": 10, "name": "PC-ALICE", "ip": "10.0.0.10", "in_inventory": True}
    # (a) keys: the bank's first, matched; the personal key shown as gone
    bank, gone = d["keys"]
    assert bank["account"] == {"id": 5, "name": "OpenAI prod", "provider": "openai", "kind": "own"} and bank["hint"] == "WXYZ" and bank["gone_at"] is None
    assert gone["account"] is None and gone["gone_at"] and gone["where"] == "ANTHROPIC_API_KEY"
    # (b) traffic: program -> service
    (row,) = d["traffic"]["rows"]
    assert (row["process"], row["service"], row["user"], row["minutes"]) == ("claude.exe", "anthropic", "alice", 5)
    # (c) gateway: totals, recent calls with guardrail names only, refusals
    g = d["gateway"]
    assert (g["calls"], g["blocked"], g["redacted"]) == (2, 1, 1)
    hit = next(c for c in g["recent"] if c["request_id"] == "r1")["guardrails"]
    assert hit == [{"guardrail": "pii", "action": "redacted", "stage": None, "count": 1}]
    assert g["refused"]["attempts"] == 3 and g["refused"]["items"][0]["reason"] == "invalid_key"
    # (d) apps + chats, rule hits (the superseded one is not counted)
    apps = {a["name"]: a for a in d["apps"]}
    assert set(apps) == {"claude-code", "codex"}
    assert apps["claude-code"]["chats"] == 1 and apps["claude-code"]["last_chat"]["id"] == 100
    assert apps["codex"]["chats"] == 0 and apps["codex"]["last_chat"] is None
    assert d["rule_hits"] == {"total": 1, "by_rule": {"data_leak": 1}}
    text = json.dumps(d)
    assert "35202-1234567-1" not in text and BANK_KEY not in text


def test_a_pc_with_traffic_only_and_an_unknown_pc(db):
    d = pcs.pc_detail(db, 1, 11)
    assert d["keys"] == [] and d["apps"] == [] and d["gateway"]["calls"] == 0 and len(d["traffic"]["rows"]) == 1
    assert pcs.pc_detail(db, 1, 999) is None


def test_routes(db):
    from grc.modules.ai_observability import router as R
    from grc.routers.admin_router import get_current_tenant_user, get_tenant_db
    db.add(GRCUser(id=1, username="admin", email="a@bank.local"))
    db.commit()
    app = FastAPI()
    app.include_router(R.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(GRCUser, 1)
    api = TestClient(app)
    r = api.get("/ai-observability/pcs", params={"q": "alice"})
    assert r.status_code == 200 and [x["host_id"] for x in r.json()["rows"]] == [10]
    assert api.get("/ai-observability/pcs", params={"limit": 51}).status_code == 422
    r = api.get("/ai-observability/pcs/10")
    assert r.status_code == 200 and len(r.json()["keys"]) == 2
    assert api.get("/ai-observability/pcs/999").status_code == 404
