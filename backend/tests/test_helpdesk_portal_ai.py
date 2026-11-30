"""ai-rest: the requester portal's AI KB search and similar resolved tickets. The LLM is mocked
(kb_ai._complete); no network. The privacy rule: a requester sees only their OWN resolved requests and the
desk's known errors, never another person's request and never a note, reply or comment."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-portal-ai")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (GRCUser, HDArticle, HDArticleCategory, HDCommunication, HDContact, HDRcaSettings, HDTicket,
                        HDTicketComment, get_db)
from grc.modules.helpdesk_native import common, kb_ai, portal_ai, router as hd_router
from grc.routers.auth_router import require_auth

ME, OTHER = "me@corp.com", "someone.else@corp.com"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDArticle, HDArticleCategory, HDCommunication, HDTicketComment, HDContact, GRCUser,
              HDRcaSettings):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([
        HDTicket(id=1, tenant_id=1, subject="VPN drops every hour", raised_by=ME, status_category="Resolved",
                 description="The VPN drops.", resolution_details="<p>Raised the DHCP lease to 8h.</p>"),
        HDTicket(id=2, tenant_id=1, subject="VPN drops at home", raised_by=OTHER, status_category="Resolved",
                 description="VPN drops for the CFO", resolution_details="Gave the CFO a new token."),
        HDTicket(id=3, tenant_id=1, subject="VPN drops again", raised_by=ME, status_category="Open",
                 description="still open"),
        HDTicket(id=4, tenant_id=1, process="problem", known_error=True, subject="VPN client 5.1 drops the tunnel",
                 symptom="VPN drops after sleep", workaround="Reconnect, or mail vpn-admin@corp.com for 5.2",
                 root_cause="internal: firmware bug on edge-fw-02"),
        HDTicket(id=5, tenant_id=1, process="problem", known_error=False, subject="VPN drops problem",
                 workaround="not a known error yet"),
        HDTicket(id=6, tenant_id=2, subject="VPN drops", raised_by=ME, status_category="Resolved",
                 resolution_details="other tenant's fix"),
        HDTicketComment(tenant_id=1, reference_ticket_id=1, content="INTERNAL NOTE: blame the network team"),
        HDCommunication(tenant_id=1, reference_ticket_id=1, sent_or_received="Sent", sender="agent@x",
                        content="private reply text"),
        HDArticle(id=10, tenant_id=1, title="Reset your password", status="Published",
                  content="Use the self-service portal to reset a forgotten password."),
        HDArticle(id=11, tenant_id=1, title="VPN keeps disconnecting", status="Published", content="DHCP lease."),
        HDArticle(id=12, tenant_id=1, title="VPN draft fix", status="Draft", content="secret draft"),
    ])
    s.commit()
    yield s
    s.close()


class FakeAI:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def __call__(self, db, tid, system, user, name, schema, timeout):
        self.prompts.append(user)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(user) if callable(self.answer) else self.answer


def _no_ai(monkeypatch):
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: False)


def _ai(monkeypatch, answer):
    fake = FakeAI(answer)
    monkeypatch.setattr(kb_ai, "ai_on", lambda db, tid: True)
    monkeypatch.setattr(kb_ai, "_complete", fake)
    return fake


# --- similar resolved: privacy ---------------------------------------------------------------------------
def test_keyword_fallback_shows_only_my_resolved_requests_and_known_errors(db, monkeypatch):
    _no_ai(monkeypatch)
    out = portal_ai.similar_resolved(db, 1, ME, "my vpn drops", "1:1", limit=10)
    assert out["ai"] is False
    got = [(i["kind"], i["name"]) for i in out["items"]]
    assert got == [("own", "1"), ("known", None)]  # not #2 (someone else's), #3 (open), #5 (no known error), #6
    text = repr(out)
    assert "CFO" not in text and "INTERNAL NOTE" not in text and "private reply" not in text
    assert "firmware" not in text  # a known error's root cause is never shown, only its workaround
    assert "Raised the DHCP lease to 8h." in text and "<p>" not in text


def test_a_known_errors_workaround_is_masked_when_shown(db, monkeypatch):
    _no_ai(monkeypatch)
    [known] = [i for i in portal_ai.similar_resolved(db, 1, ME, "vpn drops after sleep", "1:2")["items"]
               if i["kind"] == "known"]
    assert "vpn-admin@corp.com" not in known["fix"] and "Reconnect" in known["fix"]


def test_another_requester_sees_none_of_my_requests(db, monkeypatch):
    _no_ai(monkeypatch)
    out = portal_ai.similar_resolved(db, 1, OTHER, "vpn drops", "1:3", limit=10)
    assert [(i["kind"], i["name"]) for i in out["items"]] == [("own", "2"), ("known", None)]


def test_ai_reranks_only_my_candidates_masked_and_never_sees_notes(db, monkeypatch):
    fake = _ai(monkeypatch, {"matches": [{"id": 0, "reason": "Same VPN drop after sleep"},
                                         {"id": 1, "reason": "Your earlier VPN problem"}, {"id": 99, "reason": "x"}]})
    out = portal_ai.similar_resolved(db, 1, ME, "VPN drops after my laptop sleeps, mail me at me@corp.com", "1:4")
    assert out["ai"] is True
    assert [(i["kind"], i["reason"]) for i in out["items"]] == [("known", "Same VPN drop after sleep"),
                                                               ("own", "Your earlier VPN problem")]
    prompt = fake.prompts[0]
    assert "me@corp.com" not in prompt and "vpn-admin@corp.com" not in prompt
    assert "CFO" not in prompt and "INTERNAL NOTE" not in prompt and "private reply" not in prompt
    assert "other tenant" not in prompt and "firmware" not in prompt


def test_ai_failure_falls_back_to_the_keyword_match(db, monkeypatch):
    _ai(monkeypatch, kb_ai.AIError("down"))
    out = portal_ai.similar_resolved(db, 1, ME, "vpn drops", "1:5")
    assert out["ai"] is False and out["items"][0]["name"] == "1"


def test_nothing_to_match_asks_no_ai(db, monkeypatch):
    fake = _ai(monkeypatch, {"matches": []})
    assert portal_ai.similar_resolved(db, 1, ME, "the", "1:6") == {"items": [], "ai": False}
    assert portal_ai.similar_resolved(db, 1, "nobody@corp.com", "printer on fire", "1:6")["items"] == []
    assert all("VPN drops every hour" not in p for p in fake.prompts)  # nobody's prompt holds my request


# --- the routes: the signed-in user decides whose requests, and the gates -------------------------------------
@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(portal_ai, "tenant_id", lambda db: 1)
    app = FastAPI()
    app.include_router(portal_ai.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: GRCUser(id=7, email=OTHER)
    app.dependency_overrides[common.require_requester] = lambda: True
    return TestClient(app)


def test_similar_route_uses_the_signed_in_email(client, monkeypatch):
    _no_ai(monkeypatch)
    items = client.post("/helpdesk/portal/similar-resolved", json={"text": "vpn drops"}).json()["items"]
    assert [i["name"] for i in items if i["kind"] == "own"] == ["2"]
    assert client.post("/helpdesk/portal/similar-resolved", json={"text": "x" * 4001}).status_code == 422


def test_kb_search_ai_ranked_published_only(client, monkeypatch):
    fake = _ai(monkeypatch, {"matches": [{"id": 12, "reason": "draft"}, {"id": 11, "reason": "VPN disconnects"}]})
    out = client.post("/helpdesk/portal/kb/search", json={"text": "vpn keeps dropping"}).json()
    assert out["ai"] is True and out["configured"] is True
    assert [(a["name"], a.get("reason")) for a in out["articles"]] == [("11", None)]  # r13: no AI words shown
    assert "secret draft" not in fake.prompts[0]


def test_kb_search_falls_back_to_keyword_without_ai(client, monkeypatch):
    _no_ai(monkeypatch)
    out = client.post("/helpdesk/portal/kb/search", json={"text": "forgotten password"}).json()
    assert out["ai"] is False and out["configured"] is False and [a["name"] for a in out["articles"]] == ["10"]


def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_both_routes_are_requester_gated():
    assert common.require_requester in _deps("/helpdesk/portal/kb/search", "POST")
    assert common.require_requester in _deps("/helpdesk/portal/similar-resolved", "POST")
