"""fetch_app_grants per identity provider (plan §8.12), offline with canned vendor JSON."""
import pytest

from grc.modules.ai_inventory.saas_usage import ai_key_for_app
from grc.modules.connectors.base import SiemAdapter
from grc.modules.connectors.providers.entra import EntraAdapter
from grc.modules.connectors.providers.google_workspace import TOKENS_SCOPE, GoogleWorkspaceAdapter
from grc.modules.connectors.providers.okta import OktaAdapter
from tests.connector_http_fake import SECRET, FakeHTTP, FakeResp, assert_no_secret
from tests.test_connectors_identity import ENTRA, GOOGLE, OKTA, TOKEN, _mk

KEEP = lambda name, hosts: ai_key_for_app(name, hosts) is not None   # noqa: E731 - what the daily sync passes


def test_default_is_no_grants():
    class Feed(SiemAdapter):
        provider = "x"

        def fetch_events(self, *, since=None, limit=500):
            return []

        def test_connection(self):
            return None
    assert _mk(Feed).fetch_app_grants() == []


def test_entra_consents_resolve_apps_and_users(monkeypatch):
    grants = {"value": [
        {"clientId": "sp-gpt", "consentType": "Principal", "principalId": "u1", "scope": " User.Read offline_access "},
        {"clientId": "sp-gpt", "consentType": "AllPrincipals", "principalId": None, "scope": "openid"},
        {"clientId": "sp-gpt", "consentType": "Principal", "principalId": "gone", "scope": "openid"},
        {"clientId": "sp-crm", "consentType": "Principal", "principalId": "u2", "scope": "User.Read"},
        {"clientId": "sp-deleted", "consentType": "Principal", "principalId": "u1", "scope": "User.Read"}],
        "@odata.nextLink": "https://evil.example.com/next"}
    sps = {"sp-gpt": {"id": "sp-gpt", "appId": "app-1", "displayName": "Workplace assistant",
                      "replyUrls": ["https://chatgpt.com/aip/callback"], "info": {"privacyStatementUrl": "https://openai.com/privacy"}},
           "sp-crm": {"id": "sp-crm", "appId": "app-2", "displayName": "CRM", "homepage": "https://crm.example.com"}}
    http = FakeHTTP([
        ("POST", "login.microsoftonline.com", TOKEN),
        ("GET", "/oauth2PermissionGrants", FakeResp(200, grants)),
        ("GET", "/servicePrincipals/", lambda url, kw: FakeResp(200, sps[url.rsplit("/", 1)[1]]) if url.rsplit("/", 1)[1] in sps
         else FakeResp(404, {"error": {"code": "Request_ResourceNotFound"}})),
        ("GET", "/users/u1", FakeResp(200, {"userPrincipalName": "amy@bank.com"})),
        ("GET", "/users/gone", FakeResp(404, {"error": {"code": "Request_ResourceNotFound"}})),
    ]).install(monkeypatch)
    out = _mk(EntraAdapter, **ENTRA).fetch_app_grants(keep=KEEP)
    assert [(g.app_name, g.user, g.scopes) for g in out] == [
        ("Workplace assistant", "amy@bank.com", ["User.Read", "offline_access"]), ("Workplace assistant", None, ["openid"])]
    assert ai_key_for_app(out[0].app_name, out[0].hosts) == "chatgpt" and "openai.com" in out[0].hosts
    called = [u for _, u, _ in http.calls]
    assert not any("/users/u2" in u for u in called)            # a non-AI app is never expanded to its users
    assert not any("evil" in u for u in called)                  # a foreign next link is not followed


def test_entra_missing_permission_is_a_clean_error(monkeypatch):
    FakeHTTP([("POST", "login.microsoftonline.com", TOKEN),
              ("GET", "/oauth2PermissionGrants", FakeResp(403, {"error": "Authorization_RequestDenied"}))]).install(monkeypatch)
    with pytest.raises(RuntimeError, match="403") as exc:
        _mk(EntraAdapter, **ENTRA).fetch_app_grants()
    assert_no_secret(exc.value)


def test_okta_active_apps_and_assigned_users(monkeypatch):
    apps = [{"id": "0oa1", "label": "ChatGPT Enterprise", "status": "ACTIVE",
             "settings": {"signOn": {"ssoAcsUrl": "https://auth.openai.com/sso/saml/acs"}}},
            {"id": "0oa2", "label": "Payroll", "settings": {"app": {"url": "https://payroll.example.com/login"}}},
            {"id": "0oa3", "label": "Team chat helper", "settings": {"app": {"loginUrl": "https://claude.ai/login"}}}]
    users1 = [{"id": "00u1", "credentials": {"userName": "amy@bank.com"}}, {"id": "00u2", "profile": {"email": "bob@bank.com"}},
              {"id": "00u3"}]
    http = FakeHTTP([
        ("GET", "/api/v1/apps/0oa1/users", FakeResp(200, users1, links={"next": {"url": "https://evil.example.com/x"}})),
        ("GET", "/api/v1/apps/0oa3/users", FakeResp(200, [{"credentials": {"userName": "cat@bank.com"}}])),
        ("GET", "/api/v1/apps", FakeResp(200, apps)),
    ]).install(monkeypatch)
    out = _mk(OktaAdapter, **OKTA).fetch_app_grants(keep=KEEP)
    assert [(g.app_name, g.user) for g in out] == [("ChatGPT Enterprise", "amy@bank.com"), ("ChatGPT Enterprise", "bob@bank.com"),
                                                  ("Team chat helper", "cat@bank.com")]
    assert ai_key_for_app("Team chat helper", out[2].hosts) == "claude"
    first = http.calls[0]
    assert first[2]["params"]["filter"] == 'status eq "ACTIVE"' and first[2]["headers"]["Authorization"] == f"SSWS {SECRET}"
    assert not any("0oa2" in u or "evil" in u for _, u, _ in http.calls)


def test_google_tokens_per_active_user_with_the_extra_scopes(monkeypatch):
    import jwt
    seen_scopes = []

    def token(url, kw):
        seen_scopes.append(jwt.decode(kw["data"]["assertion"], options={"verify_signature": False})["scope"])
        return TOKEN
    users = {"users": [{"id": "1", "primaryEmail": "amy@bank.com"}, {"id": "2", "primaryEmail": "old@bank.com", "suspended": True}],
             "nextPageToken": "p2"}
    users2 = {"users": [{"id": "3", "primaryEmail": "bob@bank.com"}, {"id": "4", "primaryEmail": "gone@bank.com"}]}
    http = FakeHTTP([
        ("POST", "oauth2.googleapis.com/token", token),
        ("GET", "/users/1/tokens", FakeResp(200, {"items": [{"clientId": "c1", "displayText": "ChatGPT", "scopes": ["email"]},
                                                           {"clientId": "c2", "displayText": "Calendar sync", "scopes": []}]})),
        ("GET", "/users/3/tokens", FakeResp(200, {})),
        ("GET", "/users/4/tokens", FakeResp(404, {"error": {"code": 404}})),
        ("GET", "/directory/v1/users", lambda url, kw: FakeResp(200, users2 if kw["params"].get("pageToken") else users)),
    ]).install(monkeypatch)
    out = _mk(GoogleWorkspaceAdapter, **GOOGLE).fetch_app_grants(keep=KEEP)
    assert [(g.app_name, g.user, g.scopes) for g in out] == [("ChatGPT", "amy@bank.com", ["email"])]
    assert seen_scopes and TOKENS_SCOPE in seen_scopes[0].split()
    assert not any("/users/2/" in u for _, u, _ in http.calls)       # suspended user skipped


def test_google_scope_not_delegated_is_a_clean_error(monkeypatch):
    FakeHTTP([("POST", "oauth2.googleapis.com/token", FakeResp(401, {"error": "unauthorized_client"}))]).install(monkeypatch)
    with pytest.raises(RuntimeError, match="401"):
        _mk(GoogleWorkspaceAdapter, **GOOGLE).fetch_app_grants()
