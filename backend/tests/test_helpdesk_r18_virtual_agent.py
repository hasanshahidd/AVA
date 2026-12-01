"""r18: the virtual agent (portal chat, website widget, Teams). The LLM is mocked (kb_ai._complete); no network.
Grounded answers cite the articles, what reaches the LLM is masked, a requester sees only their own requests,
raising a request needs confirmation, the widget origin allow-list, the Teams route is off by default and checks
the Bot Framework JWT, and tenants never see each other's data."""
import json
import os
import time

os.environ.setdefault("SESSION_SECRET", "test-hd-r18-va")

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (GRCUser, HDArticle, HDArticleCategory, HDContact, HDRcaSettings, HDRequestItem, HDSettings,
                        HDTicket, HDTicketComment, HDTicketStatus, HDVAConversation, get_db)
from grc.modules.helpdesk_native import common, kb_ai, portal, va_teams, virtual_agent as va
from grc.modules.helpdesk_native import router as hd_router
from grc.routers.auth_router import require_auth

ME, OTHER = "me@corp.com", "other@corp.com"
APP_ID = "11111111-2222-3333-4444-555555555555"
TENANT = {"id": 1}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDTicketComment, HDArticle, HDArticleCategory, HDContact, GRCUser, HDRcaSettings, HDSettings,
              HDRequestItem, HDVAConversation):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
        HDTicketStatus(id=2, tenant_id=1, label_agent="Replied", category="Paused"),
        HDArticle(id=10, tenant_id=1, title="Reset your VPN token", status="Published",
                  content="Open the token app and press Reset. Call 0300 1234567 if it fails."),
        HDArticle(id=11, tenant_id=1, title="VPN token agents-only fix", status="Published", visibility="internal",
                  content="INTERNAL: reseed the token server"),
        HDArticle(id=12, tenant_id=1, title="VPN token draft", status="Draft", content="secret draft"),
        HDArticle(id=20, tenant_id=2, title="Reset your VPN token", status="Published", content="other tenant article"),
        HDTicket(id=1, tenant_id=1, subject="New laptop request", raised_by=ME, status_id=1, status_category="Open"),
        HDTicket(id=2, tenant_id=1, subject="Printer jam", raised_by=ME, status_id=2, status_category="Paused"),
        HDTicket(id=3, tenant_id=1, subject="Laptop for the CFO", raised_by=OTHER, status_id=1, status_category="Open"),
        HDTicket(id=4, tenant_id=1, subject="Old laptop issue", raised_by=ME, status_category="Resolved"),
        HDTicket(id=5, tenant_id=2, subject="Laptop in other tenant", raised_by=ME, status_id=1, status_category="Open"),
        HDTicketComment(tenant_id=1, reference_ticket_id=1, content="INTERNAL NOTE: laptop budget frozen"),
        HDRequestItem(id=7, tenant_id=1, code="REQ-7", name="New laptop", description="A standard laptop", enabled=True),
        HDRequestItem(id=8, tenant_id=2, code="REQ-8", name="New laptop", enabled=True),
    ])
    s.commit()
    TENANT["id"] = 1
    for mod in (va, va_teams):
        monkeypatch.setattr(mod, "tenant_id", lambda _db: TENANT["id"])
    monkeypatch.setattr(va, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)
    yield s
    s.close()


class FakeAI:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def __call__(self, db, tid, system, user, name, schema, timeout):
        self.prompts.append(user)
        return self.answer


def _ai(monkeypatch, answer):
    fake = FakeAI(answer)
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    monkeypatch.setattr(kb_ai, "rank", lambda *a, **k: None)  # the ranker falls back to keywords; the answer is AI
    return fake


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(va.router)
    app.include_router(va_teams.router)
    app.dependency_overrides[get_db] = lambda: db
    who = {"user": GRCUser(id=7, email=ME)}
    app.dependency_overrides[require_auth] = lambda: who["user"]
    for dep in (common.require_requester, common.require_request_create, common.require_settings_view,
                common.require_settings_manage):
        app.dependency_overrides[dep] = lambda: True
    c = TestClient(app)
    c.who = who
    return c


def _say(client, text, cid=None):
    r = client.post("/helpdesk/portal/assistant/messages", json={"text": text, "conversation_id": cid})
    assert r.status_code == 200, r.text
    return r.json()


# ─── answers ─────────────────────────────────────────────────────────────────
def test_grounded_answer_cites_the_article_and_the_llm_sees_only_masked_text(client, db, monkeypatch):
    fake = _ai(monkeypatch, {"answered": True, "answer": "Open the token app and press Reset.", "used": [10]})
    out = _say(client, "my vpn token stopped working, mail me at me@corp.com or 0300 7654321")
    reply = out["reply"]
    assert reply["ai"] is True and reply["text"] == "Open the token app and press Reset."
    assert reply["citations"] == [{"name": "10", "title": "Reset your VPN token", "url": "/helpdesk/portal/kb/10",
                                   "summary": "Open the token app and press Reset."}]
    prompt = fake.prompts[0]
    assert "me@corp.com" not in prompt and "7654321" not in prompt and "1234567" not in prompt  # masked
    assert "[EMAIL]" in prompt and "[PHONE]" in prompt and "Reset your VPN token" in prompt
    assert "INTERNAL" not in prompt and "secret draft" not in prompt and "other tenant" not in prompt
    stored = db.get(HDVAConversation, out["conversation_id"]).messages
    assert "me@corp.com" not in stored[0]["text"] and stored[1]["citations"][0]["name"] == "10"


def test_articles_that_dont_answer_are_listed_not_guessed(client, monkeypatch):
    _ai(monkeypatch, {"answered": False, "answer": "", "used": []})
    reply = _say(client, "vpn token")["reply"]
    assert "don't answer that exactly" in reply["text"] and [c["name"] for c in reply["citations"]] == ["10"]


def test_without_ai_the_articles_are_listed(client):
    reply = _say(client, "reset vpn token")["reply"]
    assert reply["ai"] is False and [c["name"] for c in reply["citations"]] == ["10"]


def test_nothing_matches_says_so_and_offers_a_request(client):
    reply = _say(client, "the coffee machine is leaking")["reply"]
    assert reply["citations"] == [] and "won't guess" in reply["text"] and reply["offer"]["raise"] is True


def test_catalogue_item_offered_from_this_tenant(client):
    assert _say(client, "I need a new laptop")["reply"]["offer"]["item"] == {"id": 7, "name": "New laptop"}


# ─── own requests only ───────────────────────────────────────────────────────
def test_status_question_lists_only_my_open_requests(client):
    reply = _say(client, "what's happening with my laptop request?")["reply"]
    assert [t["name"] for t in reply["tickets"]] == ["1"]  # not #3 (someone else's), #4 (resolved), #5 (tenant 2)
    assert "INTERNAL NOTE" not in json.dumps(reply)
    assert [t["name"] for t in _say(client, "status of my requests")["reply"]["tickets"]] == ["2", "1"]


def test_another_requester_sees_neither_my_requests_nor_my_conversation(client):
    cid = _say(client, "reset vpn token")["conversation_id"]
    client.who["user"] = GRCUser(id=8, email=OTHER)
    assert [t["name"] for t in _say(client, "my requests")["reply"]["tickets"]] == ["3"]
    assert client.post("/helpdesk/portal/assistant/messages", json={"text": "hi", "conversation_id": cid}).status_code == 404
    assert client.post(f"/helpdesk/portal/assistant/{cid}/feedback", json={"helpful": True}).status_code == 404
    assert client.post(f"/helpdesk/portal/assistant/{cid}/raise", json={"confirm": True}).status_code == 404


# ─── raise needs confirmation; deflection ────────────────────────────────────
def test_raise_returns_a_draft_until_confirmed(client, db, monkeypatch):
    calls = []
    monkeypatch.setattr(portal, "create_request", lambda body, db, email, _: calls.append((body, email)) or
                        {"ok": True, "name": "99"})
    cid = _say(client, "I need a new laptop")["conversation_id"]
    draft = client.post(f"/helpdesk/portal/assistant/{cid}/raise", json={"item_id": 7}).json()
    assert draft["created"] is False and calls == []
    assert draft["draft"]["subject"] == "Request: New laptop" and "I need a new laptop" in draft["draft"]["description"]
    done = client.post(f"/helpdesk/portal/assistant/{cid}/raise", json={"item_id": 7, "confirm": True}).json()
    assert done == {"created": True, "name": "99"}
    body, email = calls[0]
    assert email == ME and body.request_item_id == 7 and body.process == "service_request"
    assert db.get(HDVAConversation, cid).ticket_name == "99"
    assert client.post(f"/helpdesk/portal/assistant/{cid}/raise", json={"item_id": 8}).status_code == 400  # tenant 2's


def test_helpful_yes_counts_as_a_deflection(client):
    cid = _say(client, "reset vpn token")["conversation_id"]
    _say(client, "the coffee machine")
    assert client.post(f"/helpdesk/portal/assistant/{cid}/feedback", json={"helpful": True}).json() == {"ok": True}
    stats = client.get("/helpdesk/settings/virtual-agent").json()["stats"]
    assert stats == {"conversations": 2, "deflections": 1, "raised": 0}


def test_bad_input_and_switched_off(client, db):
    assert client.post("/helpdesk/portal/assistant/messages", json={"text": ""}).status_code == 422
    assert client.post("/helpdesk/portal/assistant/messages", json={"text": "x" * 2001}).status_code == 422
    assert client.post("/helpdesk/portal/assistant/messages", json={"text": "hi", "channel": "teams"}).status_code == 422
    client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": False, "va_retention_days": 30})
    assert client.post("/helpdesk/portal/assistant/messages", json={"text": "hi"}).status_code == 403


def test_retention_purges_old_conversations(client, db):
    from datetime import datetime, timedelta
    db.add(HDVAConversation(id=50, tenant_id=1, user_email=ME, messages=[], updated_at=datetime.utcnow() - timedelta(days=40)))
    db.add(HDVAConversation(id=51, tenant_id=2, user_email=ME, messages=[], updated_at=datetime.utcnow() - timedelta(days=40)))
    db.commit()
    client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": True, "va_retention_days": 30})
    _say(client, "hello")
    assert db.get(HDVAConversation, 50) is None and db.get(HDVAConversation, 51) is not None  # only this tenant's


# ─── tenant isolation ────────────────────────────────────────────────────────
def test_tenant_isolation(client, db):
    cid = _say(client, "reset vpn token")["conversation_id"]
    TENANT["id"] = 2
    reply = _say(client, "reset vpn token")["reply"]
    assert [c["name"] for c in reply["citations"]] == ["20"]
    assert [t["name"] for t in _say(client, "my requests")["reply"]["tickets"]] == ["5"]
    assert client.post(f"/helpdesk/portal/assistant/{cid}/feedback", json={"helpful": True}).status_code == 404


# ─── widget origins ──────────────────────────────────────────────────────────
def test_widget_origin_allow_list(client):
    assert client.get("/helpdesk/widget/policy").json() == {"frame_ancestors": "'self'"}
    ok = client.put("/helpdesk/settings/virtual-agent", json={
        "va_enabled": True, "va_retention_days": 90,
        "widget_origins": ["https://Intranet.corp.com/", "https://intranet.corp.com", "http://localhost:8080"]})
    assert ok.status_code == 200
    assert client.get("/helpdesk/widget/policy").json() == {
        "frame_ancestors": "'self' https://intranet.corp.com http://localhost:8080"}
    for bad in (["http://intranet.corp.com"], ["https://intranet.corp.com/page"], ["*"], ["https://a.com; script-src *"]):
        assert client.put("/helpdesk/settings/virtual-agent",
                          json={"va_enabled": True, "va_retention_days": 90, "widget_origins": bad}).status_code == 422
    client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": False, "va_retention_days": 90,
                                                         "widget_origins": ["https://intranet.corp.com"]})
    assert client.get("/helpdesk/widget/policy").json() == {"frame_ancestors": "'self'"}  # chat off = widget off


# ─── Teams ───────────────────────────────────────────────────────────────────
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(endorsements=("msteams",)):
    raw = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    return {**raw, "kid": "k1", "use": "sig", "endorsements": list(endorsements)}


def _token(**over):
    claims = {"iss": va_teams.ISSUER, "aud": APP_ID, "exp": int(time.time()) + 600,
              "serviceUrl": "https://smba.trafficmanager.net/emea/", **over}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


ACTIVITY = {"type": "message", "id": "a1", "text": "reset vpn token", "channelId": "msteams",
            "serviceUrl": "https://smba.trafficmanager.net/emea/", "from": {"id": "29:x", "aadObjectId": "aad-1"},
            "recipient": {"id": "28:bot"}, "conversation": {"id": "c1"}}


def _teams(client, token=None, activity=ACTIVITY):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/helpdesk/teams/messages", json=activity, headers=headers)


def test_teams_route_is_off_by_default(client, monkeypatch):
    monkeypatch.setattr(va_teams, "_key_set", lambda: pytest.fail("no key fetch while off"))
    r = _teams(client, _token())
    assert r.status_code == 404 and "not connected" in r.json()["detail"]
    assert client.get("/helpdesk/settings/virtual-agent").json()["teams_state"] == "Not connected"
    bad = client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": True, "va_retention_days": 90,
                                                               "teams_bot_enabled": True})
    assert bad.status_code == 400  # no App ID, no bot


def test_teams_checks_the_bot_framework_token_then_answers(client, db, monkeypatch):
    monkeypatch.setattr(va_teams, "_key_set", lambda: [_jwk()])
    client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": True, "va_retention_days": 90,
                                                         "teams_bot_enabled": True, "teams_app_id": APP_ID})
    assert _teams(client).status_code == 401
    assert _teams(client, _token(aud="someone-else")).status_code == 401
    assert _teams(client, _token(iss="https://evil.example")).status_code == 401
    assert _teams(client, _token(exp=int(time.time()) - 3600)).status_code == 401
    assert _teams(client, _token(serviceUrl="https://evil.example/")).status_code == 401
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"iss": va_teams.ISSUER, "aud": APP_ID, "exp": int(time.time()) + 600}, other,
                        algorithm="RS256", headers={"kid": "k1"})
    assert _teams(client, forged).status_code == 401
    monkeypatch.setattr(va_teams, "_key_set", lambda: [_jwk(endorsements=("skype",))])
    assert _teams(client, _token()).status_code == 401  # key not endorsed for msteams
    monkeypatch.setattr(va_teams, "_key_set", lambda: [_jwk()])
    r = _teams(client, _token())
    assert r.status_code == 200
    [act] = r.json()["activities"]
    assert act["replyToId"] == "a1" and "Reset your VPN token" in act["text"] and "/helpdesk/portal/kb/10" in act["text"]
    convo = db.query(HDVAConversation).filter_by(channel="teams").one()
    assert convo.teams_user == "aad-1" and convo.user_email is None
    _teams(client, _token())
    assert db.query(HDVAConversation).filter_by(channel="teams").count() == 1  # same Teams user = same conversation


def test_teams_never_lists_requests(client, monkeypatch):
    monkeypatch.setattr(va_teams, "_key_set", lambda: [_jwk()])
    client.put("/helpdesk/settings/virtual-agent", json={"va_enabled": True, "va_retention_days": 90,
                                                         "teams_bot_enabled": True, "teams_app_id": APP_ID})
    act = _teams(client, _token(), {**ACTIVITY, "text": "what's happening with my laptop request?"}).json()["activities"][0]
    assert "New laptop request" not in act["text"] and "Laptop for the CFO" not in act["text"]


# ─── RBAC on the routes ──────────────────────────────────────────────────────
def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_routes_carry_the_help_desk_gates():
    assert common.require_requester in _deps("/helpdesk/portal/assistant/messages", "POST")
    assert common.require_requester in _deps("/helpdesk/portal/assistant/{cid}/feedback", "POST")
    assert common.require_request_create in _deps("/helpdesk/portal/assistant/{cid}/raise", "POST")
    assert common.require_settings_view in _deps("/helpdesk/settings/virtual-agent", "GET")
    assert common.require_settings_manage in _deps("/helpdesk/settings/virtual-agent", "PUT")


def test_requester_without_permission_is_refused(db):
    app = FastAPI()
    app.include_router(va.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: GRCUser(id=7, email=ME)

    def deny():
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Permission denied")
    app.dependency_overrides[common.require_requester] = deny
    app.dependency_overrides[common.require_settings_manage] = deny
    c = TestClient(app)
    assert c.post("/helpdesk/portal/assistant/messages", json={"text": "hi"}).status_code == 403
    assert c.put("/helpdesk/settings/virtual-agent", json={"va_enabled": True, "va_retention_days": 9}).status_code == 403
