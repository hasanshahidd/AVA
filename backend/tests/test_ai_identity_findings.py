"""Identity-grant findings on the identity connector's asset (plan §8.12, coordinator ruling): rejected services
only, stable vuln_id per (connector asset, key), closed through close_stale_ai_findings; no asset = no finding.
Plus the AI discovery settings endpoint."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from grc.models import AuditLog, IntegrationConnection, ITAsset, Tenant, Vulnerability
from grc.modules.ai_inventory import saas_usage as su
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.ai_inventory.findings import IDENTITY_DEF, vuln_id
from grc.modules.ai_inventory.models import AiSaasUsage
from grc.modules.connectors.base import AppGrant
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

GPT = AppGrant("ChatGPT", "a1", ["chatgpt.com"], "amy@bank.com", ["User.Read"])
GPT_ALL = AppGrant("ChatGPT", "a1", ["chatgpt.com"], None, ["openid"])
PPLX = AppGrant("Perplexity", "a4", [], "bob@bank.com")


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    ITAsset.__table__.metadata.create_all(s.get_bind(), tables=[AiSaasUsage.__table__, IntegrationConnection.__table__])
    s.add(Tenant(id=1, name="Bank", slug="bank", settings={}))
    s.commit()
    yield s
    s.close()


class _Fake:
    def __init__(self, grants=None, error=None):
        self.grants, self.error = grants or [], error

    def fetch_app_grants(self, *, keep=None):
        if self.error:
            raise RuntimeError(self.error)
        return [g for g in self.grants if keep is None or keep(g.app_name, g.hosts)]


def _conn(db, cid=1, provider="entra", asset=None, url="", active=True):
    db.add(IntegrationConnection(id=cid, tenant_id=1, integration_type=provider, category="identity",
                                 connection_name=f"{provider} prod", console_url=url, is_active=active,
                                 credentials_extra_json={"asset_id": asset.id} if asset else None))
    db.commit()


def _sync(db, *adapters):
    by = {i + 1: a for i, a in enumerate(adapters)}
    return su.sync_identity_grants(db, 1, adapter_for=lambda c: by[c.id])


def _identity(db):
    return {v.vuln_id: v for v in db.query(Vulnerability).filter(Vulnerability.source == "identity:ai")}


def test_rejected_granted_app_is_a_finding_on_the_connector_asset_and_closes_when_gone(db):
    idp = host(db, name="Entra tenant", host_name="bank.onmicrosoft.com", ip_address=None)
    _conn(db, asset=idp)
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")
    out = _sync(db, _Fake([GPT, GPT_ALL, PPLX]))
    assert out["1"]["findings"] == "on the connector's asset"
    vid = vuln_id(idp.id, IDENTITY_DEF, "chatgpt")
    (v,) = _identity(db).values()                                      # perplexity is unreviewed: no finding
    assert v.vuln_id == vid and v.status == "open" and v.severity == "medium"
    assert v.title == "Rejected AI app granted in Microsoft Entra ID (entra prod): ChatGPT"
    assert "administrator consented for every user" in v.evidence and "amy" not in v.evidence
    _sync(db, _Fake([GPT]))
    assert list(_identity(db)) == [vid] and db.query(Vulnerability).count() == 1   # stable id: no duplicate
    _sync(db, _Fake([PPLX]))                                           # chatgpt no longer granted
    v = _identity(db)[vid]
    assert v.status == "auto_closed_fixed" and v.closed_by == "AI_DISCOVERY"


def test_approval_change_closes_now_and_reopens_from_todays_grants(db):
    idp = host(db, name="Entra tenant", host_name="bank.onmicrosoft.com", ip_address=None)
    _conn(db, asset=idp)
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")
    _sync(db, _Fake([GPT]))
    vid = vuln_id(idp.id, IDENTITY_DEF, "chatgpt")
    set_approval(db, 1, 7, "chatgpt", "approved")
    assert _identity(db)[vid].status == "auto_closed_fixed"
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")                      # granted in today's fetch: reopens, same id
    assert _identity(db)[vid].status == "open" and db.query(Vulnerability).count() == 1
    set_approval(db, 1, 7, "perplexity", "rejected", "not allowed")                   # not granted today: nothing opens
    assert list(_identity(db)) == [vid]


def test_no_asset_means_no_finding_and_the_saas_list_says_so(db):
    _conn(db, cid=1, provider="entra")
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")
    assert _sync(db, _Fake([GPT]))["1"]["findings"] == "no asset for this connector"
    assert db.query(Vulnerability).count() == 0
    assert su.identity_connectors(db, 1) == [{"id": 1, "name": "entra prod", "provider": "entra", "asset_id": None,
                                              "asset_name": None, "findings": "no asset for this connector"}]


def test_connector_asset_lookup_is_exact_and_never_guessed(db):
    okta = host(db, name="Okta org", host_name="bank.okta.com", ip_address=None)
    host(db, name="bank", host_name="bank", ip_address="10.0.0.9")                  # short-name look-alike
    c = SimpleNamespace(credentials_extra_json=None, console_url="https://Bank.okta.com/")
    assert su.connector_asset(db, 1, c).id == okta.id                               # exact console host
    host(db, name="Okta again", host_name="bank.okta.com", ip_address=None)
    assert su.connector_asset(db, 1, c) is None                                     # ambiguous: no guess
    gone = host(db, name="old", host_name="old.example.com", status="decommissioned")
    assert su.connector_asset(db, 1, SimpleNamespace(credentials_extra_json={"asset_id": gone.id}, console_url="")) is None
    assert su.connector_asset(db, 1, SimpleNamespace(credentials_extra_json=None, console_url="")) is None


def test_failed_fetch_keeps_findings_and_removed_connector_closes_them(db):
    idp = host(db, name="Entra tenant", host_name="bank.onmicrosoft.com", ip_address=None)
    _conn(db, asset=idp)
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")
    _sync(db, _Fake([GPT]))
    vid = vuln_id(idp.id, IDENTITY_DEF, "chatgpt")
    _sync(db, _Fake(error="403"))                                      # unknown today: left open
    assert _identity(db)[vid].status == "open"
    db.query(IntegrationConnection).update({"is_active": False})
    db.commit()
    su.sync_identity_grants(db, 1, adapter_for=lambda c: None)         # no active connector owns the asset now
    assert _identity(db)[vid].status == "auto_closed_fixed"


def test_host_and_identity_findings_on_one_asset_never_close_each_other(db):
    a = host(db)
    _conn(db, asset=a)
    set_approval(db, 1, 7, "chatgpt", "rejected", "not allowed")
    set_approval(db, 1, 7, "ollama", "rejected", "not allowed")
    collect(db, a, [{"key": "ollama",
                     "listen": [{"bind": "127.0.0.1", "port": 11434}]}])
    _sync(db, _Fake([GPT]))
    host_v = db.query(Vulnerability).filter(Vulnerability.source == "agent:ai").one()
    collect(db, a, [{"key": "ollama",
                     "listen": [{"bind": "127.0.0.1", "port": 11434}]}])  # host re-sync keeps only host rows
    assert _identity(db)[vuln_id(a.id, IDENTITY_DEF, "chatgpt")].status == "open"
    _sync(db, _Fake([]))                                                 # identity: nothing granted any more
    db.refresh(host_v)
    assert host_v.status == "open" and _identity(db)[vuln_id(a.id, IDENTITY_DEF, "chatgpt")].status == "auto_closed_fixed"


# ─── settings endpoint ───────────────────────────────────────────────────────

def _call(db, fn, *args):
    from grc.modules.ai_inventory import router as r
    req = SimpleNamespace(state=SimpleNamespace(), client=SimpleNamespace(host="10.1.1.1"))
    user = SimpleNamespace(id=7)
    orig = r.get_user_primary_tenant
    r.get_user_primary_tenant = lambda u, d: 1
    try:
        return fn(*args, req, db, user) if args else fn(db, user)
    finally:
        r.get_user_primary_tenant = orig


def test_settings_defaults_change_and_audit(db):
    from grc.modules.ai_inventory import router as r
    assert _call(db, r.get_settings) == {"ai_discovery_enabled": True, "ai_saas_named_users": False,
                                         "ai_block_rejected_on_pcs": False, "ai_block_on_linux_mac": False,     # blocking on PCs: off by default
                                         "ai_shadow_sensitive_departments": [], "ai_browser_full_urls": False}
    out = _call(db, r.put_settings, r.SettingsIn(ai_saas_named_users=True))
    assert out == {"ai_discovery_enabled": True, "ai_saas_named_users": True, "ai_block_rejected_on_pcs": False,
                   "ai_block_on_linux_mac": False, "ai_shadow_sensitive_departments": [], "ai_browser_full_urls": False}
    assert su.named_users(db, 1) is True
    (log,) = db.query(AuditLog).all()
    assert log.resource_type == "ai_discovery_settings" and log.user_id == 7 and "Changed the AI discovery settings" in str(log.changes)
    snap = log.changes["snapshot"]
    assert snap["before"]["ai_saas_named_users"] is False and snap["after"]["ai_saas_named_users"] is True
    _call(db, r.put_settings, r.SettingsIn(ai_saas_named_users=True))       # no change: no audit row
    assert db.query(AuditLog).count() == 1
    _call(db, r.put_settings, r.SettingsIn(ai_discovery_enabled=False))
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    assert ai_discovery_enabled(db, 1) is False and su.named_users(db, 1) is True
    from grc.modules.ai_inventory.pc_block import enabled as blocking_on
    assert _call(db, r.put_settings, r.SettingsIn(ai_block_rejected_on_pcs=True))["ai_block_rejected_on_pcs"] is True
    assert blocking_on(db, 1) is True
    for bad in ({"ai_discovery_enabled": "yes"}, {"something_else": True}):
        with pytest.raises(ValidationError):
            r.SettingsIn(**bad)


def test_settings_need_admin_settings_edit():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from grc.models import get_db
    from grc.modules.ai_inventory import router as r
    app = FastAPI()
    app.include_router(r.saas_router)
    granted = set()

    def check():
        if "admin:settings:edit" not in granted:
            raise HTTPException(403, "Permission denied")
        return True
    app.dependency_overrides[r._settings_edit] = check
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[r.require_auth] = lambda: SimpleNamespace(id=1)
    c = TestClient(app)
    assert c.get("/ai-inventory/settings").status_code == 403
    assert c.put("/ai-inventory/settings", json={"ai_saas_named_users": True}).status_code == 403
