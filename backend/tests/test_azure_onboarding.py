"""Azure onboarding (F14): the connect-wizard preflight and the stored secret resolving back for the collector.
No network: azure-identity / azure-core / the management clients are fake modules."""
import sys
import types
from types import SimpleNamespace as NS

import pytest

from grc.crypto import encrypt_secret
from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
from grc.modules.compliance_plugins.services.preflight import preflight_check

CREDS = {"azure_tenant_id": "tid-1", "azure_client_id": "cid-1", "azure_client_secret": "s3cret",
         "azure_subscription_id": "sub-1"}


class ClientAuthenticationError(Exception):
    pass


class ServiceRequestError(Exception):
    pass


class HttpResponseError(Exception):
    def __init__(self, msg, status_code):
        super().__init__(msg)
        self.status_code = status_code


def fake_azure(monkeypatch, *, token=None, rgs=None, accounts=None, cognitive=True):
    """`token` / `rgs` / `accounts`: an exception to raise from that call (None = it works)."""
    calls = []

    class ClientSecretCredential:
        def __init__(self, tenant_id, client_id, client_secret):
            assert (tenant_id, client_id, client_secret) == ("tid-1", "cid-1", "s3cret")

        def get_token(self, scope):
            calls.append(scope)
            if token:
                raise token
            return NS(token="t")

    def pager(name, exc):
        def list_():
            calls.append(name)
            if exc:
                raise exc
            return iter([NS(name="first")])
        return list_

    class ResourceManagementClient:
        def __init__(self, cred, sub):
            assert sub == "sub-1"
            self.resource_groups = NS(list=pager("resource_groups", rgs))

    class CognitiveServicesManagementClient:
        def __init__(self, cred, sub):
            self.accounts = NS(list=pager("accounts", accounts))

    mods = {"azure.identity": {"ClientSecretCredential": ClientSecretCredential},
            "azure.core.exceptions": {"ClientAuthenticationError": ClientAuthenticationError,
                                      "HttpResponseError": HttpResponseError, "ServiceRequestError": ServiceRequestError},
            "azure.mgmt.resource": {"ResourceManagementClient": ResourceManagementClient}}
    if cognitive:
        mods["azure.mgmt.cognitiveservices"] = {"CognitiveServicesManagementClient": CognitiveServicesManagementClient}
    else:
        monkeypatch.setitem(sys.modules, "azure.mgmt.cognitiveservices", None)     # import -> ImportError
    for name, attrs in mods.items():
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, m)
    return calls


def _pf(**over):
    return preflight_check("azure_readonly", {**CREDS, **over})


def test_ok_is_a_token_one_resource_group_page_and_one_ai_account_page(monkeypatch):
    calls = fake_azure(monkeypatch)
    r = _pf()
    assert (r.ok, r.code, r.identity) == (True, "ok", "cid-1")
    assert calls == ["https://management.azure.com/.default", "resource_groups", "accounts"]
    assert "Cognitive Services OpenAI User" in r.detail          # the assistants section's data-plane role


@pytest.mark.parametrize("missing", ["azure_tenant_id", "azure_client_id", "azure_client_secret", "azure_subscription_id"])
def test_every_field_is_required_before_any_call(monkeypatch, missing):
    calls = fake_azure(monkeypatch)
    r = _pf(**{missing: "  "})
    assert (r.ok, r.code, calls) == (False, "config_error", [])


def test_bad_secret_is_auth_failed_and_no_network_is_unreachable(monkeypatch):
    fake_azure(monkeypatch, token=ClientAuthenticationError("AADSTS7000215: Invalid client secret provided."))
    r = _pf()
    assert (r.ok, r.code) == (False, "auth_failed") and "AADSTS7000215" in r.detail and "expired" in r.detail
    fake_azure(monkeypatch, token=ServiceRequestError("getaddrinfo failed"))
    assert _pf().code == "network_unreachable"


def test_no_reader_role_names_the_permission_and_the_grant(monkeypatch):
    calls = fake_azure(monkeypatch, rgs=HttpResponseError("(AuthorizationFailed) The client does not have authorization", 403))
    r = _pf()
    assert (r.ok, r.code) == (False, "permission_denied") and "accounts" not in calls
    assert "Microsoft.Resources/subscriptions/resourceGroups/read" in r.detail
    assert 'az role assignment create --assignee cid-1 --scope /subscriptions/sub-1 --role "Reader"' in r.detail


def test_unknown_subscription_is_a_config_error(monkeypatch):
    fake_azure(monkeypatch, rgs=HttpResponseError("(SubscriptionNotFound) The subscription 'sub-1' could not be found.", 404))
    r = _pf()
    assert (r.ok, r.code) == (False, "config_error") and "sub-1" in r.detail


def test_ai_accounts_denied_names_cognitive_services_user(monkeypatch):
    fake_azure(monkeypatch, accounts=HttpResponseError("(AuthorizationFailed) accounts/read", 403))
    r = _pf()
    assert (r.ok, r.code) == (False, "permission_denied")
    assert "Microsoft.CognitiveServices/accounts/read" in r.detail and '--role "Cognitive Services User"' in r.detail


def test_cognitive_sdk_missing_still_connects_and_says_ai_is_not_inventoried(monkeypatch):
    calls = fake_azure(monkeypatch, cognitive=False)
    r = _pf()
    assert r.ok and "accounts" not in calls and "not inventoried" in r.detail


def test_stored_secret_is_encrypted_and_resolves_back_for_the_collector():
    stored = encrypt_secret("s3cret")
    assert stored != "s3cret"
    conn = NS(integration_type="azure_readonly", credential_env_prefix=None, console_url=None,
              credentials_extra_json={"azure_subscription_id": "sub-1", "azure_tenant_id": "tid-1",
                                      "azure_client_id": "cid-1", "azure_client_secret": stored})
    assert resolve_credentials_for_connection(conn) == CREDS
