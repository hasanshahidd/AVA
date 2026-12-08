"""Cloud AI use by people (plan §8.12): pseudonyms, aggregation, 30-day retention, minimum group size, the daily
identity-grant sync, and the AI governance permission gate."""
from datetime import date, datetime, timedelta

import pytest

from grc.models import IntegrationConnection, ITAsset, Tenant
from grc.modules.ai_inventory import saas_usage as su
from grc.modules.ai_inventory.models import AiSaasUsage
from grc.modules.connectors.base import AppGrant
from tests.ai_inventory_db import make_db

TODAY = datetime.utcnow().date()


@pytest.fixture()
def db():
    s = make_db()
    ITAsset.__table__.metadata.create_all(s.get_bind(), tables=[AiSaasUsage.__table__, IntegrationConnection.__table__])
    yield s
    s.close()


def _row(user, key="chatgpt", source="proxy:squid", day=TODAY, **kw):
    return {"key": key, "source": source, "user": user, "day": day, **kw}


def test_users_are_keyed_pseudonyms_unless_the_tenant_opts_in(db, monkeypatch):
    a = su.user_ref(1, "Alice@Bank.com", named=False)
    assert a.startswith("p:") and "alice" not in a.lower()
    assert a == su.user_ref(1, " alice@bank.com ", named=False)               # stable: one person, one pseudonym
    assert a != su.user_ref(2, "alice@bank.com", named=False)                 # not linkable across tenants
    monkeypatch.setenv("SESSION_SECRET", "another-secret")
    assert a != su.user_ref(1, "alice@bank.com", named=False)                 # needs the app secret
    assert su.user_ref(1, "Alice@Bank.com", named=True) == "alice@bank.com"
    assert su.user_ref(1, None, named=False) == su.ALL_USERS
    su.record_usage(db, 1, [_row("alice@bank.com")])
    db.add(Tenant(id=1, name="Bank", slug="bank", settings={"ai_saas_named_users": True}))
    db.flush()
    su.record_usage(db, 1, [_row("bob@bank.com")])
    refs = {r.user_ref for r in db.query(AiSaasUsage).all()}
    assert "bob@bank.com" in refs and "alice@bank.com" not in refs


def test_record_usage_aggregates_and_drops_unknown_keys(db):
    n = su.record_usage(db, 1, [_row("a", bytes=100, hits=2, assets=[5]), _row("a", bytes=50, hits=1, assets=[6]),
                                _row("a", key="not-ai"), _row("a", day="2026-12-07")], named=True)
    su.record_usage(db, 1, [_row("a", bytes=10, hits=1, assets=[5])], named=True)
    assert n == 1
    (r,) = db.query(AiSaasUsage).all()
    assert r.bytes == 160 and r.evidence == {"requests": 4, "assets": [5, 6]}
    su.record_usage(db, 1, [_row(None, source="identity:entra", app="ChatGPT", scopes=["User.Read", "openid"])], named=True)
    g = db.query(AiSaasUsage).filter(AiSaasUsage.source == "identity:entra").one()
    assert g.user_ref == "*" and g.bytes is None and g.evidence == {"app": "ChatGPT", "scopes": ["User.Read", "openid"],
                                                                    "consent": "admin"}


def test_retention_purge_keeps_thirty_days(db):
    su.record_usage(db, 1, [_row("a", day=TODAY - timedelta(days=31)), _row("b", day=TODAY - timedelta(days=30)),
                            _row("c", day=TODAY)], named=True)
    assert su.purge(db, 1) == 1
    assert sorted(r.user_ref for r in db.query(AiSaasUsage).all()) == ["b", "c"]


def test_tenant_list_hides_small_groups_and_user_list_shows_people(db):
    su.record_usage(db, 1, [_row(u, bytes=10) for u in ("a", "b", "c")] + [_row("d", key="claude", bytes=99)]
                    + [_row(None, key="perplexity", source="identity:okta")], named=False)
    rows = {r["key"]: r for r in su.tenant_list(db, 1)}
    assert rows["chatgpt"]["users"] == 3 and rows["chatgpt"]["bytes"] == 30 and not rows["chatgpt"]["small_group"]
    assert rows["claude"]["users"] is None and rows["claude"]["bytes"] is None and rows["claude"]["small_group"]
    assert rows["perplexity"]["org_wide_grant"] and rows["perplexity"]["users"] is None
    assert rows["chatgpt"]["approval"] == "unreviewed"
    users = su.user_list(db, 1, key="claude")
    assert len(users) == 1 and users[0]["pseudonymised"] and users[0]["bytes"] == 99


class _Fake:
    def __init__(self, grants=None, error=None):
        self.grants, self.error = grants or [], error

    def fetch_app_grants(self, *, keep=None):
        if self.error:
            raise RuntimeError(self.error)
        return [g for g in self.grants if keep is None or keep(g.app_name, g.hosts)]


def _conn(db, cid, provider):
    db.add(IntegrationConnection(id=cid, tenant_id=1, integration_type=provider, category="identity",
                                 connection_name=provider, console_url="https://x", is_active=True))
    db.commit()


def test_identity_grant_sync_records_ai_apps_and_isolates_failures(db):
    _conn(db, 1, "entra")
    _conn(db, 2, "okta")
    _conn(db, 3, "splunk")                                   # not an identity provider: ignored
    grants = [AppGrant("ChatGPT", "a1", ["chatgpt.com"], "amy@bank.com", ["User.Read"]),
              AppGrant("Totally Legit", "a2", ["evilopenai.com"], "amy@bank.com"),     # look-alike: not AI
              AppGrant("Expense tool", "a3", ["expenses.example.com"], None),
              AppGrant("Perplexity", "a4", [], None, ["openid"])]
    adapters = {1: _Fake(grants), 2: _Fake(error="Okta credentials lack the permission needed (403).")}
    out = su.sync_identity_grants(db, 1, adapter_for=lambda c: adapters[c.id])
    assert out == {"1": {"status": "ok", "grants": 2, "findings": "no asset for this connector"}, "2": {"status": "error", "error": "Okta credentials lack the permission needed (403)."}}
    got = {(r.catalogue_key, r.source, r.user_ref == "*") for r in db.query(AiSaasUsage).all()}
    assert got == {("chatgpt", "identity:entra", False), ("perplexity", "identity:entra", True)}
    db.add(Tenant(id=1, name="Bank", slug="bank", settings={"ai_discovery_enabled": False}))
    db.commit()
    assert su.sync_identity_grants(db, 1, adapter_for=lambda c: adapters[c.id]) == {"skipped": "ai_discovery_disabled"}


def test_ai_key_for_app_prefers_domains_and_is_label_bounded():
    from grc.modules.ai_inventory.catalogue import ENTRIES
    assert not [e["key"] for e in ENTRIES if "\x08" in (e["match"] or "")]      # a "\b" that became a backspace byte
    assert su.ai_key_for_app("Perplexity", []) == "perplexity" and su.ai_key_for_app("DeepSeek Chat", []) == "deepseek"
    assert su.ai_key_for_app("Some app", ["auth.openai.com"]) == "chatgpt"
    assert su.ai_key_for_app("ChatGPT Enterprise", []) == "chatgpt"
    assert su.ai_key_for_app("OpenAI helper", ["openai.com.evil.net", "notclaude.ai"]) is None


def test_governance_permission_gates():
    from grc.modules.ai_inventory.router import saas_router
    from grc.permissions import PERMISSION_MATRIX
    sub = next(s for m in PERMISSION_MATRIX if m["module"] == "assets" for s in m["submodules"] if s["name"] == "ai_governance")
    assert sub["actions"] == ["view", "view_users"]
    gates = {}
    for r in saas_router.routes:
        dep = r.dependant.dependencies[0].call
        gates[r.path] = dep.__closure__[0].cell_contents
    assert gates == {"/ai-inventory/saas": "assets:ai_governance:view",
                     "/ai-inventory/overview": "assets:ai_governance:view",
                     "/ai-inventory/items/{item_id}/activity": "assets:ai_governance:view",
                     "/ai-inventory/saas/users": "assets:ai_governance:view_users",
                     "/ai-inventory/settings": "admin:settings:edit"}


def test_per_user_list_is_refused_without_view_users(monkeypatch):
    """Through FastAPI: a user with :view but not :view_users gets 403 on the per-user list."""
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from grc.models import get_db
    from grc.modules.ai_inventory import router as r
    app = FastAPI()
    app.include_router(r.saas_router)
    granted = {"assets:ai_governance:view"}
    for route in r.saas_router.routes:
        dep = route.dependant.dependencies[0].call
        perm = dep.__closure__[0].cell_contents

        def check(perm=perm):
            if perm not in granted:
                raise HTTPException(403, "Permission denied")
            return True
        app.dependency_overrides[dep] = check
    app.dependency_overrides[get_db] = lambda: None
    monkeypatch.setattr(su, "tenant_list", lambda db, tid, days: [])
    monkeypatch.setattr(su, "user_list", lambda db, tid, key, days: [])
    monkeypatch.setattr(su, "identity_connectors", lambda db, tid: [])
    app.dependency_overrides[r.require_auth] = lambda: type("U", (), {"id": 1})()
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda u, db: 1)
    c = TestClient(app)
    assert c.get("/ai-inventory/saas").status_code == 200
    assert c.get("/ai-inventory/saas/users").status_code == 403
    granted.add("assets:ai_governance:view_users")
    assert c.get("/ai-inventory/saas/users").json() == {"rows": []}
