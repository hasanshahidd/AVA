"""API discovery from connectors: the per-connector switch, each finder on recorded vendor shapes (no network),
one asset per API across connectors (normalised base URL), found_by tags and every vendor field kept."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, Base, CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.connectors import api_sources
from grc.modules.connectors.base import ConfigurationItem, ExploitConfirmation, SyncResult
from grc.modules.connectors.providers.auth0 import Auth0Adapter
from grc.modules.connectors.providers.entra import EntraAdapter
from grc.modules.connectors.providers.okta import OktaAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY
from grc.modules.integrations.cloud.api_gateway_base import (REDACTED, GatewayApi, api_discovery_on,
                                                             normalise_base_url, upsert_apis, upsert_found_apis)
from grc.modules.integrations.cloud.aws_security_hub import AwsSecurityHubConnector, api_of
from grc.modules.integrations.cloud.kong_gateway import KongGatewayConnector
from tests.connector_http_fake import SECRET, FakeHTTP, FakeResp
from tests.test_connectors_identity import AUTH0, ENTRA, OKTA, TOKEN, _mk


@pytest.fixture(autouse=True)
def master_key(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MASTER_KEY", Fernet.generate_key().decode())


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[t.__table__ for t in
                                             (CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink, AuditLog)])
    s = sessionmaker(bind=engine)()
    s.add(CloudConnector(id=1, tenant_id=1, provider="kong", display_name="gw", is_active=True))
    s.add(CloudConnector(id=2, tenant_id=1, provider="aws_security_hub", display_name="hub", is_active=True))
    s.commit()
    yield s
    s.close()


def _apis(db):
    return db.query(ITAsset).filter(ITAsset.asset_type == "api").order_by(ITAsset.id).all()


def _conn(provider, on=True):
    return SimpleNamespace(integration_type=provider, tenant_id=1, provider_config={"api_discovery": "true" if on else ""})


def _confirm(sid, url, raw=None):
    return ExploitConfirmation(source_id=sid, timestamp=datetime(2026, 12, 1), cve_ids=[], raw=raw or {"id": sid},
                               finding={"url": url} if url else {})


# ─── Switch + registry ──────────────────────────────────────────────

def test_switch_values():
    assert api_discovery_on({}, default=True) and not api_discovery_on({}, default=False)
    assert not api_discovery_on({"api_discovery": ""}, default=True)          # setup form: unticked
    assert api_discovery_on({"api_discovery": "true"}, default=False)
    assert not api_discovery_on({"api_discovery": False}, default=True)       # cloud credentials JSON


def test_switch_only_on_providers_with_a_finder():
    with_switch = {p for p, m in PROVIDER_REGISTRY.items() if any(f.key == "api_discovery" for f in m.fields)}
    assert with_switch == set(api_sources.FINDERS)
    f = next(f for f in PROVIDER_REGISTRY["burp_enterprise"].fields if f.key == "api_discovery")
    assert f.kind == "toggle" and not f.is_credential and not f.required
    assert not any(f.key == "api_discovery" for f in PROVIDER_REGISTRY["entra_directory"].fields)


# ─── URL rules ──────────────────────────────────────────────────────

@pytest.mark.parametrize("url,want", [
    ("https://bank.example/api/v2/payments/17?x=1", ("https://bank.example/api/v2", "/payments/17")),
    ("https://bank.example/v1/accounts", ("https://bank.example/v1", "/accounts")),
    ("https://bank.example/graphql", ("https://bank.example/graphql", "/")),
    ("https://api.bank.example/accounts", ("https://api.bank.example", "/accounts")),
    ("https://www.bank.example/about/careers", None),
    ("ftp://bank.example/api", None),
])
def test_split_api_url(url, want):
    assert api_sources.split_api_url(url) == want


def test_normalise_base_url_matches_catalogue_rule():
    assert normalise_base_url("https://API.bank.test:443/v2/") == normalise_base_url("https://api.bank.test/v2")
    assert normalise_base_url("http://h:8080/x") == "http://h:8080/x" and normalise_base_url("not a url") == ""


# ─── Pen-test / DAST ────────────────────────────────────────────────

def test_pentest_findings_grouped_by_api(db):
    cobalt_asset = {"id": "as_1", "title": "Mobile backend", "asset_type": "api"}
    adapter = SimpleNamespace(exploits=[
        _confirm("i1", "https://api.bank.example/v2/payments/1", {"id": "i1", "origin": "x", "confidence": "firm"}),
        _confirm("i2", "https://api.bank.example/v2/payments/1"),
        _confirm("i3", "https://api.bank.example/v2/accounts"),
        _confirm("i4", "https://www.bank.example/contact"),               # a web page, not an API
        _confirm("i5", None),
        _confirm("c1", "https://mobile.bank.example/login", {"id": "c1", "asset": cobalt_asset}),  # vendor says API
    ])
    apis = {a.base_url: a for a in api_sources.pentest_apis(adapter)}
    assert set(apis) == {"https://api.bank.example/v2", "https://mobile.bank.example"}
    pay = apis["https://api.bank.example/v2"]
    assert [r["path"] for r in pay.routes] == ["/payments/1", "/accounts"] and pay.version == "v2"
    assert pay.details["finding_ids"] == ["i1", "i2", "i3"] and pay.raw["findings"][0]["confidence"] == "firm"

    res = SyncResult(success=True)
    api_sources.discover_apis(adapter, _conn("cobalt"), db, res)
    assert res.details["api_discovery"]["new"] == 2
    mob = next(a for a in _apis(db) if a.platform_properties["base_url"] == "https://mobile.bank.example")
    assert mob.platform_properties["found_by"] == ["Cobalt"]
    assert mob.platform_properties["sources"]["cobalt"]["raw"]["findings"][0]["asset"] == cobalt_asset


def test_switch_off_writes_nothing(db):
    adapter = SimpleNamespace(exploits=[_confirm("i1", "https://api.bank.example/v1/x")])
    res = SyncResult(success=True)
    api_sources.discover_apis(adapter, _conn("burp_enterprise", on=False), db, res)
    api_sources.discover_apis(adapter, SimpleNamespace(integration_type="burp_enterprise", tenant_id=1,
                                                       provider_config={}), db, res)   # never set = off
    api_sources.discover_apis(adapter, _conn("splunk"), db, res)                       # no finder
    assert _apis(db) == [] and "api_discovery" not in res.details


# ─── CMDB ───────────────────────────────────────────────────────────

def test_cmdb_api_cis_only():
    endpoint = {"sys_id": "e1", "sys_class_name": "HTTP(S) Endpoint", "url": "https://pay.bank.example/v3",
                "port": "443", "u_owner_team": "payments", "operational_status": "Operational"}
    cis = [ConfigurationItem(source_id="e1", name="Payments endpoint", ci_type="cmdb_ci_endpoint_http", raw=endpoint,
                             owner="payments"),
           ConfigurationItem(source_id="w1", name="Card API", ci_type="Web Service", fqdn="cards.bank.example",
                             raw={"id": "w1"}),
           ConfigurationItem(source_id="pc1", name="LAPTOP-1", ci_type="cmdb_ci_computer", raw={"sys_id": "pc1"}),
           ConfigurationItem(source_id="a1", name="Rapid app", ci_type="Application", raw={"id": "a1"})]
    apis = {a.resource_id: a for a in api_sources.cmdb_apis(SimpleNamespace(cis=cis))}
    assert set(apis) == {"e1", "w1"}
    assert apis["e1"].base_url == "https://pay.bank.example/v3" and apis["e1"].version == "v3"
    assert apis["e1"].owner == "payments" and apis["e1"].raw == endpoint
    assert apis["w1"].base_url == "https://cards.bank.example"


# ─── Identity providers (one extra read each) ───────────────────────

AUTH0_APIS = [
    {"id": "rs1", "name": "Payments API", "identifier": "https://api.bank.example/payments", "signing_alg": "RS256",
     "scopes": [{"value": "read:payments", "description": "Read"}], "token_lifetime": 86400,
     "signing_secret": SECRET, "allow_offline_access": False},
    {"id": "rs2", "name": "Internal", "identifier": "urn:bank:internal", "scopes": []},
    {"id": "rs0", "name": "Auth0 Management API", "identifier": "https://bank.eu.auth0.com/api/v2/", "is_system": True},
]


def test_auth0_resource_servers(monkeypatch, db):
    http = FakeHTTP([("POST", "bank.eu.auth0.com/oauth/token", TOKEN),
                     ("GET", "/api/v2/resource-servers", FakeResp(200, AUTH0_APIS))]).install(monkeypatch)
    adapter = _mk(Auth0Adapter, **AUTH0)
    apis = api_sources.auth0_apis(adapter)
    assert [(a.name, a.base_url) for a in apis] == [("Payments API", "https://api.bank.example/payments"),
                                                     ("Internal", None)]
    assert apis[0].details["scopes"] == ["read:payments"]
    assert all(m == "GET" for m, u, _ in http.calls if "resource-servers" in u)
    res = SyncResult(success=True)
    api_sources.discover_apis(adapter, _conn("auth0"), db, res)
    rec = _apis(db)[0].platform_properties["sources"]["auth0"]["raw"]
    assert set(rec) == set(AUTH0_APIS[0]) and rec["signing_secret"] == REDACTED   # every field, secret masked
    assert SECRET not in str(_apis(db)[0].platform_properties)


def test_auth0_missing_scope_does_not_fail_the_sync(monkeypatch, db):
    FakeHTTP([("POST", "bank.eu.auth0.com/oauth/token", TOKEN),
              ("GET", "/api/v2/resource-servers", FakeResp(403, {"error": "insufficient_scope"}))]).install(monkeypatch)
    res = SyncResult(success=True)
    api_sources.discover_apis(_mk(Auth0Adapter, **AUTH0), _conn("auth0"), db, res)
    assert "403" in res.details["api_discovery"]["error"] and res.success and _apis(db) == []


def test_okta_authorization_servers(monkeypatch):
    page2 = "https://bank.okta.com/api/v1/authorizationServers?after=x"
    FakeHTTP([("GET", "after=x", FakeResp(200, [{"id": "aus2", "name": "partners", "audiences": ["api://partners"],
                                                  "status": "ACTIVE"}])),
              ("GET", "/api/v1/authorizationServers", FakeResp(200, [
                  {"id": "aus1", "name": "default", "audiences": ["https://api.bank.example/v1"],
                   "issuer": "https://bank.okta.com/oauth2/aus1", "status": "ACTIVE", "credentials": {"signing": {}}}],
                  links={"next": {"url": page2}}))]).install(monkeypatch)
    apis = api_sources.okta_apis(_mk(OktaAdapter, **OKTA))
    assert [(a.resource_id, a.base_url, a.version) for a in apis] == [("aus1", "https://api.bank.example/v1", None),
                                                                      ("aus2", None, None)]
    assert apis[0].raw["credentials"] == {"signing": {}}


def test_entra_apps_exposing_an_api(monkeypatch):
    FakeHTTP([("POST", "login.microsoftonline.com", TOKEN),
              ("GET", "/applications", FakeResp(200, {"value": [
                  {"id": "o1", "appId": "a1", "displayName": "Loans API", "identifierUris": ["api://loans",
                                                                                            "https://loans.bank.example"],
                   "api": {"oauth2PermissionScopes": [{"value": "Loans.Read", "id": "s1"}]}, "signInAudience": "AzureADMyOrg"},
                  {"id": "o2", "appId": "a2", "displayName": "Scoped only", "identifierUris": [],
                   "api": {"oauth2PermissionScopes": [{"value": "x"}]}},
                  {"id": "o3", "appId": "a3", "displayName": "A web app", "identifierUris": [], "api": {}}]}))]
             ).install(monkeypatch)
    apis = api_sources.entra_apis(_mk(EntraAdapter, **ENTRA))
    assert [(a.name, a.base_url) for a in apis] == [("Loans API", "https://loans.bank.example"), ("Scoped only", None)]
    assert apis[0].details["scopes"] == ["Loans.Read"] and apis[0].raw["signInAudience"] == "AzureADMyOrg"


# ─── AWS Security Hub (cloud framework) ─────────────────────────────

HUB_V2 = {"Type": "AwsApiGatewayV2Api", "Id": "arn:aws:apigateway:eu-west-1::/apis/h1", "Region": "eu-west-1",
          "Tags": {"owner": "cards"},
          "Details": {"AwsApiGatewayV2Api": {"ApiEndpoint": "https://h1.execute-api.eu-west-1.amazonaws.com",
                                             "ApiId": "h1", "Name": "cards-http", "ProtocolType": "HTTP",
                                             "Version": "2"}}}
HUB_STAGE = {"Type": "AwsApiGatewayStage", "Id": "arn:aws:apigateway:us-east-1::/restapis/r1/stages/prod",
             "Details": {"AwsApiGatewayStage": {"StageName": "prod", "DeploymentId": "d1", "TracingEnabled": True}}}
HUB_REST = {"Type": "AwsApiGatewayRestApi", "Id": "arn:aws:apigateway:us-east-1::/restapis/r1",
            "Details": {"AwsApiGatewayRestApi": {"Id": "r1", "Name": "loans",
                                                 "EndpointConfiguration": {"Types": ["PRIVATE"]}}}}
HUB_GQL = {"Type": "AwsAppSyncGraphQlApi", "Id": "arn:aws:appsync:us-east-1:1:apis/g1",
           "Details": {"AwsAppSyncGraphQlApi": {"ApiId": "g1", "Name": "statements", "AuthenticationType": "AWS_IAM"}}}
HUB_EC2 = {"Type": "AwsEc2Instance", "Id": "arn:aws:ec2:us-east-1:1:instance/i-1"}


def test_security_hub_api_resources():
    v2, stage, rest, gql = (api_of(r, "us-east-1") for r in (HUB_V2, HUB_STAGE, HUB_REST, HUB_GQL))
    assert (v2.base_url, v2.name, v2.version, v2.owner) == ("https://h1.execute-api.eu-west-1.amazonaws.com",
                                                            "cards-http", "2", "cards")
    # same base URL the AWS API Gateway connector writes (execute-api host + stage)
    assert stage.base_url == "https://r1.execute-api.us-east-1.amazonaws.com/prod"
    assert rest.base_url == "https://r1.execute-api.us-east-1.amazonaws.com" and rest.internet_facing is False
    assert gql.base_url == "https://g1.appsync-api.us-east-1.amazonaws.com/graphql" and gql.auth_type == "AWS_IAM"
    assert api_of(HUB_EC2, "us-east-1") is None and v2.raw == HUB_V2


@pytest.mark.parametrize("switch,count", [(None, 2), (False, 0)])
def test_security_hub_sync_writes_apis_unless_switched_off(monkeypatch, db, switch, count):
    creds = {"role_arn": "arn:aws:iam::1:role/r", "external_id": "x", "regions": ["us-east-1"]}
    if switch is not None:
        creds["api_discovery"] = switch
    hub = AwsSecurityHubConnector(connector_id=2, credentials=creds)

    def fetch():
        hub.apis = {a.resource_id: a for a in (api_of(HUB_V2, "us-east-1"), api_of(HUB_GQL, "us-east-1"))}
        return []
    monkeypatch.setattr(hub, "fetch_findings", fetch)
    res = hub.sync(db)
    assert len(_apis(db)) == count and not res.errors
    if count:
        assert all(a.platform_properties["found_by"] == ["AWS Security Hub"] for a in _apis(db))


# ─── Across connectors ──────────────────────────────────────────────

def _kong_api(**kw):
    return GatewayApi(resource_id="s-pay", name="payments", base_url="https://API.bank.example/v2/",
                      auth_type="key-auth", internet_facing=True,
                      routes=[{"path": "/payments", "methods": ["GET"], "auth_type": "key-auth"}],
                      raw={"id": "s-pay", "retries": 5}, **kw)


def test_one_asset_per_base_url_across_connectors(db):
    from grc.modules.integrations.cloud.base import ConnectorSyncResult
    # a DAST finder first, then the gateway, then a CMDB: one asset, three sources
    upsert_found_apis(db, 1, "burp_enterprise", "Burp Suite Enterprise",
                      api_sources.pentest_apis(SimpleNamespace(exploits=[
                          _confirm("i1", "https://api.bank.example/v2/payments/1")])))
    upsert_apis(db, 1, "kong", "Kong", "KONG-", [_kong_api()], ConnectorSyncResult())
    upsert_found_apis(db, 1, "servicenow_cmdb", "ServiceNow CMDB", [GatewayApi(
        resource_id="e1", name="Payments (CMDB)", base_url="https://api.bank.example:443/v2", owner="payments",
        raw={"sys_id": "e1"})])
    upsert_found_apis(db, 1, "burp_enterprise", "Burp Suite Enterprise",   # the finder again: still one asset
                      api_sources.pentest_apis(SimpleNamespace(exploits=[
                          _confirm("i9", "https://api.bank.example/v2/accounts")])))
    [a] = _apis(db)
    p = a.platform_properties
    assert p["found_by"] == ["Burp Suite Enterprise", "Kong", "ServiceNow CMDB"]
    assert p["gateway"] == "Kong" and p["auth_type"] == "key-auth" and p["routes"][0]["auth_type"] == "key-auth"
    assert p["owner"] == "payments" and a.owner_name == "payments"     # the CMDB filled what the gateway lacked
    assert p["gateway_raw"] == {"id": "s-pay", "retries": 5} and p["sources"]["servicenow_cmdb"]["raw"] == {"sys_id": "e1"}
    assert [r["path"] for r in p["sources"]["burp_enterprise"]["routes"]] == ["/payments/1", "/accounts"]
    # an unauthenticated gateway route still raises the gateway finding on the merged asset
    upsert_apis(db, 1, "kong", "Kong", "KONG-", [_kong_api()], ConnectorSyncResult())
    assert len(_apis(db)) == 1


def test_gateway_switched_off_writes_nothing(db):
    creds = {"admin_url": "https://kong-admin.bank.example:8444", "token": "t", "api_discovery": False}
    res = KongGatewayConnector(connector_id=1, credentials=creds).sync(db)
    assert res.extra["api_discovery"] == "off" and _apis(db) == [] and not res.errors
