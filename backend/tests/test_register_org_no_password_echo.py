"""POST /auth/register-organization never sends back the password the user typed (it used to echo it in
admin_credentials.password). Real router, fake master DB (no tenant/domain clash) and fake provisioning."""
import importlib

from fastapi import FastAPI
from fastapi.testclient import TestClient

auth_router = importlib.import_module("grc.routers.auth_router")

PASSWORD = "Corr3ct-Horse-Battery!9"


class _NoRows:
    def query(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def first(self):
        return None


def test_register_organization_reply_has_no_password(monkeypatch):
    monkeypatch.setattr(auth_router, "is_org_registration_open", lambda master: True)
    monkeypatch.setattr(auth_router, "full_tenant_provisioning", lambda **kw: {"tenant_id": 7})
    app = FastAPI()
    app.include_router(auth_router.router)
    app.dependency_overrides[auth_router.get_master_db] = lambda: _NoRows()

    r = TestClient(app).post("/auth/register-organization", json={
        "email": "admin@acme-bank.com", "password": PASSWORD,
        "display_name": "Admin", "organization_name": "Acme Bank"})

    assert r.status_code == 201, r.text
    body = r.json()
    assert PASSWORD not in r.text
    assert "password" not in body["admin_credentials"]
    assert body["admin_credentials"] == {"username": "admin", "email": "admin@acme-bank.com"}
    assert body["tenant"]["slug"] and body["access_token"]


def test_provisioning_failure_reply_carries_no_internal_reason(monkeypatch):
    def boom(**kw):
        raise RuntimeError("INSERT ... admin_password_hash='$2b$12$secrethash' host=db-internal.corp")

    monkeypatch.setattr(auth_router, "is_org_registration_open", lambda master: True)
    monkeypatch.setattr(auth_router, "full_tenant_provisioning", boom)
    app = FastAPI()
    app.include_router(auth_router.router)
    app.dependency_overrides[auth_router.get_master_db] = lambda: _NoRows()

    r = TestClient(app).post("/auth/register-organization", json={
        "email": "admin@acme-bank.com", "password": PASSWORD,
        "display_name": "Admin", "organization_name": "Acme Bank"})

    assert r.status_code == 500
    assert "secrethash" not in r.text and "db-internal" not in r.text and PASSWORD not in r.text
