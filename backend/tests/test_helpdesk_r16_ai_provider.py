"""r16 Administration → AI provider: the tenant's key is stored encrypted and never answered; with nothing saved
the server's OPENAI_* environment is used exactly as before; non-admins get 403; Test connection errors never
carry the key. No network: the AI service is an httpx MockTransport."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r16-ai-provider")

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (AuditLog, GRCUser as TenantUser, HDRcaSettings, Permission, Role, RolePermission, Tenant, UserRole,
                        get_db)
from grc.modules.helpdesk_native import ai_provider
from grc.modules.helpdesk_native.rca.ai import client as ai_client
from grc.modules.helpdesk_native.rca.ai import egress
from grc.routers.admin_router import get_current_tenant_user, get_tenant_db

KEY = "sk-made-up-0123456789abcdefWXYZ"  # not a real key
ADMIN = "admin@bank.local"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, TenantUser, Role, UserRole, Permission, RolePermission, HDRcaSettings, AuditLog):
        m.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a", primary_contact_email=ADMIN))
    s.add_all([TenantUser(id=1, username="admin", email=ADMIN), TenantUser(id=2, username="agent", email="agent@bank.local")])
    s.commit()
    yield s
    s.close()


def _client(db, user_id: int) -> TestClient:
    app = FastAPI()
    app.include_router(ai_provider.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_tenant_user] = lambda: db.get(TenantUser, user_id)
    return TestClient(app)


@pytest.fixture
def admin(db):
    return _client(db, 1)


@pytest.fixture
def service_answers(monkeypatch):
    """Every tenant AI request goes to ``handler`` (set by the test) instead of the network."""
    state = {"handler": None, "seen": []}

    def fake_http_client(timeout):
        def handle(request):
            state["seen"].append(request)
            return state["handler"](request)
        return httpx.Client(transport=httpx.MockTransport(handle), timeout=timeout)

    monkeypatch.setattr(egress, "http_client", fake_http_client)
    return state


def _save(admin, **extra):
    return admin.put("/admin/ai-provider", json={"provider": "openai", "model": "gpt-4o-mini", "api_key": KEY, **extra})


def test_the_key_is_encrypted_at_rest_and_never_in_an_answer(db, admin):
    r = _save(admin)
    assert r.status_code == 200, r.text
    assert KEY not in r.text and r.json()["saved"]["api_key_hint"] == "WXYZ" and r.json()["source"] == "tenant"
    stored = db.execute(text("SELECT ai_key, configuration FROM grc_hd_rca_settings")).one()
    assert stored.ai_key.startswith("enc:v1:") and KEY not in stored.ai_key and KEY not in str(stored.configuration)
    assert KEY not in admin.get("/admin/ai-provider").text
    audit = " ".join(str(a.__dict__) for a in db.query(AuditLog).all())
    assert "ai_provider" in audit and KEY not in audit and "WXYZ" not in audit


def test_a_blank_key_keeps_the_saved_one_and_the_requests_use_it(db, admin, service_answers):
    _save(admin)
    assert _save(admin, model="gpt-4o", api_key="  ").json()["saved"]["api_key_set"] is True
    service_answers["handler"] = lambda req: httpx.Response(200, json={
        "id": "x", "object": "chat.completion", "created": 0, "model": "gpt-4o",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}]})
    r = admin.post("/admin/ai-provider/test")
    assert r.json()["ok"] is True
    assert service_answers["seen"][0].headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in r.text


def test_with_nothing_saved_the_server_environment_is_used_as_before(db, admin, monkeypatch):
    from grc.modules.helpdesk_native.rca import service
    monkeypatch.setenv("OPENAI_API_KEY", "sk-server-" + "y" * 24)
    with service.bound(db):
        connection = ai_client.for_tenant(1, "gpt-server")
    assert connection.source == "server" and connection.model == "gpt-server"
    body = admin.get("/admin/ai-provider").json()
    assert body["source"] == "server" and body["saved"] is None and body["configured"] is True
    _save(admin)
    assert admin.delete("/admin/ai-provider").json()["source"] == "server"
    assert db.execute(text("SELECT ai_key FROM grc_hd_rca_settings")).scalar() is None
    with service.bound(db):
        assert ai_client.for_tenant(1, "gpt-server").source == "server"


def test_non_admins_get_403(db):
    agent = _client(db, 2)
    assert agent.get("/admin/ai-provider").status_code == 403
    assert agent.put("/admin/ai-provider", json={"provider": "openai", "model": "m", "api_key": KEY}).status_code == 403
    assert agent.delete("/admin/ai-provider").status_code == 403
    assert agent.post("/admin/ai-provider/test").status_code == 403
    assert db.execute(text("SELECT COUNT(*) FROM grc_hd_rca_settings")).scalar() == 0


@pytest.mark.parametrize("answer", [
    lambda req: httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {KEY}", "type": "x"}}),
    lambda req: httpx.Response(400, json={"error": {"message": f"bad request for key {KEY}", "type": "x"}}),
    lambda req: (_ for _ in ()).throw(httpx.ConnectError(f"refused while sending {KEY}")),
])
def test_test_connection_errors_never_carry_the_key(admin, service_answers, answer):
    service_answers["handler"] = answer
    r = admin.post("/admin/ai-provider/test", json={"provider": "openai", "model": "gpt-4o-mini", "api_key": KEY})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert r.json()["message"] and KEY not in r.text and "WXYZ" not in r.text


def test_invalid_settings_are_refused_without_saving(db, admin):
    r = admin.put("/admin/ai-provider", json={"provider": "azure_openai", "model": "dep", "base_url": "https://evil.example",
                                              "api_key": KEY})
    assert r.status_code == 422 and KEY not in r.text
    assert admin.put("/admin/ai-provider", json={"provider": "openai", "model": "gpt-4o"}).status_code == 422  # no key yet
    assert admin.get("/admin/ai-provider").json()["saved"] is None
