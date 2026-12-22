"""API gateway connectors (API Security phase 3): Kong / Konnect, Azure API Management, AWS API Gateway, Apigee.
Recorded-shape vendor responses only, no network: HTTP is FakeHTTP, boto3 is a stand-in, the Google token
and the Apigee bundle download are stubbed. Covers listing -> one api asset per API, every vendor field kept,
no-auth routes and traffic signals -> findings, paging, stale findings resolved, and refusal without
CONNECTOR_MASTER_KEY."""
import io
import json
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import AuditLog, Base, CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.integrations.cloud import PROVIDER_REGISTRY, aws_api_gateway, aws_inspector
from grc.modules.integrations.cloud.api_gateway_base import (AUTO_CLOSED, REDACTED, GatewayApi, keep_raw,
                                                             signals)
from grc.modules.integrations.cloud.apigee import ApigeeConnector, policy_types_from_bundle
from grc.modules.integrations.cloud.azure_apim import AzureApimConnector
from grc.modules.integrations.cloud.base import ConnectorCredentialsInvalid
from grc.modules.integrations.cloud.kong_gateway import KongGatewayConnector

from tests.fake_http import FakeHTTP

KONG = {"admin_url": "https://kong-admin.bank.example:8444", "token": "rbac-token",
        "proxy_url": "https://api.bank.example", "internet_facing": True}
APIM = {"tenant_id": "11111111-1111-1111-1111-111111111111", "client_id": "22222222-2222-2222-2222-222222222222",
        "client_secret": "s3cret", "subscription_id": "33333333-3333-3333-3333-333333333333"}
AWS = {"role_arn": "arn:aws:iam::111122223333:role/r", "external_id": "x", "regions": ["us-east-1"]}
APIGEE = {"service_account_json": json.dumps({"type": "service_account", "private_key": "k",
                                              "client_email": "r@p.iam.gserviceaccount.com"}),
          "organization": "bank-org", "internet_facing": True}


@pytest.fixture(autouse=True)
def master_key(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MASTER_KEY", Fernet.generate_key().decode())


@pytest.fixture()
def http(monkeypatch):
    return FakeHTTP(monkeypatch)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[t.__table__ for t in
                                             (CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink, AuditLog)])
    s = sessionmaker(bind=engine)()
    s.add(CloudConnector(id=1, tenant_id=1, provider="kong", display_name="gw", is_active=True))
    s.commit()
    yield s
    s.close()


def _asset(db, name):
    return db.query(ITAsset).filter(ITAsset.name == name).one()


def _open(db):
    return {v.title: v for v in db.query(Vulnerability).filter(Vulnerability.status == "open")}


# ─── Master key ─────────────────────────────────────────────────────

@pytest.mark.parametrize("cls,creds", [(KongGatewayConnector, KONG), (AzureApimConnector, APIM),
                                       (aws_api_gateway.AwsApiGatewayConnector, AWS), (ApigeeConnector, APIGEE)])
def test_refused_without_master_key(monkeypatch, http, db, cls, creds):
    monkeypatch.delenv("CONNECTOR_MASTER_KEY", raising=False)
    c = cls(connector_id=1, credentials=creds)
    with pytest.raises(ConnectorCredentialsInvalid, match="CONNECTOR_MASTER_KEY"):
        c.validate_credentials(creds)
    health = c.health_check()
    assert health.status == "error" and "CONNECTOR_MASTER_KEY" in health.detail
    res = c.sync(db)
    assert res.errors and "CONNECTOR_MASTER_KEY" in res.errors[0]
    assert db.query(ITAsset).count() == 0 and http.calls == []  # nothing read, nothing written


def test_registered_with_templates():
    for p in ("kong", "azure_apim", "aws_api_gateway", "apigee"):
        cls = PROVIDER_REGISTRY[p]
        assert cls.display_label and cls.credentials_schema and cls.credentials_template and cls.setup_summary


# ─── Kong ───────────────────────────────────────────────────────────

SVC_PAY = {"id": "s-pay", "name": "payments", "host": "pay.internal", "port": 8080, "protocol": "http",
           "path": "/api", "retries": 5, "connect_timeout": 60000, "tags": ["owner:payments-team", "version:2.1"],
           "enabled": True, "created_at": 1700000000, "client_certificate": None, "tls_verify": None}
SVC_LEGACY = {"id": "s-old", "name": "legacy-accounts", "host": "old.internal", "port": 80, "protocol": "http",
              "tags": None}
R_PAY = {"id": "r1", "name": "pay", "paths": ["/v2/payments"], "methods": ["GET", "POST"], "protocols": ["https"],
         "hosts": None, "service": {"id": "s-pay"}, "strip_path": True}
R_OLD = {"id": "r2", "name": "old", "paths": ["/v1/accounts"], "methods": None, "protocols": ["http", "https"],
         "hosts": ["legacy.bank.example"], "service": {"id": "s-old"}}
P_KEY = {"id": "p1", "name": "key-auth", "enabled": True, "service": {"id": "s-pay"}, "route": None,
         "consumer": None, "config": {"key_names": ["apikey"], "hide_credentials": True}}
P_OIDC_OFF = {"id": "p2", "name": "openid-connect", "enabled": False, "service": {"id": "s-old"}, "route": None,
              "consumer": None, "config": {"client_id": ["c"], "client_secret": ["x"], "issuer": "https://idp"}}
P_RATE = {"id": "p3", "name": "rate-limiting", "enabled": True, "service": None, "route": None, "consumer": None,
          "config": {"minute": 100, "redis_password": "hunter2"}}


def _kong_routes(http, plugins):
    http.pages("get", "/services", {"data": [SVC_PAY], "next": "/services?offset=abc", "offset": "abc"},
               {"data": [SVC_LEGACY], "next": None})
    http.route("get", "/routes", 200, {"data": [R_PAY, R_OLD], "next": None})
    http.route("get", "/plugins", 200, {"data": plugins, "next": None})


def test_kong_assets_findings_paging_and_raw(http, db):
    _kong_routes(http, [P_KEY, P_OIDC_OFF, P_RATE])
    c = KongGatewayConnector(connector_id=1, credentials=KONG)
    res = c.sync(db)
    assert (res.assets_new, res.vulnerabilities_new, res.errors) == (2, 1, [])
    # paging: the second /services call carried the offset of the first page
    svc_calls = http.sent("get", "/services")
    assert svc_calls[0]["params"] == {"size": 1000} and svc_calls[1]["params"] == {"size": 1000, "offset": "abc"}
    assert svc_calls[0]["headers"] == {"Kong-Admin-Token": "rbac-token"}

    pay = _asset(db, "payments")
    pp = pay.platform_properties
    assert (pay.asset_type, pay.platform_kind, pay.cloud_resource_id) == ("api", "api", "kong:s-pay")
    assert (pp["gateway"], pp["base_url"], pp["version"], pp["auth_type"], pp["owner"], pp["internet_facing"]) == (
        "Kong", "https://api.bank.example/v2/payments", "2.1", "api-key", "payments-team", True)
    assert pay.internet_facing is True and pay.owner_name == "payments-team"
    assert pp["gateway_raw"]["service"] == SVC_PAY  # every vendor field kept as sent
    assert pp["gateway_raw"]["routes"] == [R_PAY]
    assert pp["gateway_raw"]["plugins"][1]["config"] == {"minute": 100, "redis_password": REDACTED}

    old = _asset(db, "legacy-accounts")
    assert old.platform_properties["base_url"] == "https://legacy.bank.example/v1/accounts"
    assert old.platform_properties["auth_type"] == "none"  # the OIDC plugin is disabled
    assert old.platform_properties["gateway_raw"]["plugins"][0]["config"]["client_secret"] == REDACTED  # an array of secrets too
    [v] = _open(db).values()
    assert (v.severity, v.plugin_family, v.cwe_id, v.affected_url) == (
        "high", "API Security", "CWE-306", "https://legacy.bank.example/v1/accounts")
    assert "ANY /v1/accounts" in v.description
    assert db.query(VulnerabilityAssetLink).filter(VulnerabilityAssetLink.asset_id == old.id).count() == 1


def test_kong_resync_is_idempotent_and_resolves_fixed_route(http, db):
    _kong_routes(http, [P_KEY, P_OIDC_OFF])
    c = KongGatewayConnector(connector_id=1, credentials=KONG)
    c.sync(db)
    http.routes.clear()  # pages() hands out its bodies once
    _kong_routes(http, [P_KEY, P_OIDC_OFF])
    res = c.sync(db)
    assert (res.assets_new, res.assets_updated, res.vulnerabilities_new) == (0, 2, 0)
    assert db.query(ITAsset).count() == 2 and db.query(Vulnerability).count() == 1
    # the bank turns the OIDC plugin on: the next sync resolves the finding
    http.routes.clear()
    _kong_routes(http, [P_KEY, {**P_OIDC_OFF, "enabled": True}])
    res = c.sync(db)
    v = db.query(Vulnerability).one()
    assert (v.status, v.resolution_notes, res.extra["findings_closed"]) == ("resolved", AUTO_CLOSED, 1)
    assert _asset(db, "legacy-accounts").platform_properties["auth_type"] == "oidc"


def test_konnect_uses_bearer_and_bad_url_refused(http):
    http.route("get", "/core-entities/services", 200, {"data": [], "offset": None})
    c = KongGatewayConnector(connector_id=1, credentials={
        "admin_url": "https://eu.api.konghq.com/v2/control-planes/cp1/core-entities", "token": "kpat_x"})
    assert c.health_check().status == "ok"
    assert http.sent("get", "/services")[0]["headers"] == {"Authorization": "Bearer kpat_x"}
    with pytest.raises(ConnectorCredentialsInvalid):
        c.validate_credentials({"admin_url": "file:///etc/passwd"})


def test_kong_admin_rejects_token(http):
    http.route("get", "/services", 401, {"message": "Invalid credentials"})
    h = KongGatewayConnector(connector_id=1, credentials=KONG).health_check()
    assert h.status == "error" and "401" in h.detail


# ─── Azure API Management ───────────────────────────────────────────

SID = ("/subscriptions/33333333-3333-3333-3333-333333333333/resourceGroups/rg/providers/"
       "Microsoft.ApiManagement/service/apim1")
SVC = {"id": SID, "name": "apim1", "location": "UAE North", "sku": {"name": "Premium", "capacity": 1},
       "properties": {"gatewayUrl": "https://apim1.azure-api.net", "virtualNetworkType": "External",
                      "publicNetworkAccess": "Enabled", "publisherEmail": "ops@bank.example"}}
API_A = {"id": f"{SID}/apis/accounts", "name": "accounts", "type": "Microsoft.ApiManagement/service/apis",
         "properties": {"displayName": "Accounts", "path": "accounts/v3", "apiVersion": "v3",
                        "serviceUrl": "https://acc.internal", "protocols": ["https"], "subscriptionRequired": True,
                        "apiRevision": "4", "isCurrent": True, "contact": {"name": "Core Banking"},
                        "authenticationSettings": {"oAuth2": None, "openid": None}}}
API_B = {"id": f"{SID}/apis/fx", "name": "fx", "properties": {"displayName": "FX rates", "path": "fx",
                                                               "subscriptionRequired": False}}


def _apim_routes(http):
    http.route("post", "login.microsoftonline.com/11111111-1111-1111-1111-111111111111", 200, {"access_token": "arm"})
    http.route("get", "/reports/byApi", 200, {"value": [
        {"name": "Accounts", "apiId": "/apis/accounts", "callCountTotal": 1000, "callCountSuccess": 880,
         "callCountBlocked": 20, "callCountFailed": 100, "callCountOther": 0}]})
    http.route("get", "/reports/byRequest", 200, {"value": [
        {"apiId": "/apis/fx", "subscriptionId": "", "userId": "", "ipAddress": "203.0.113.9", "responseCode": 200},
        {"apiId": "/apis/fx", "subscriptionId": None, "userId": None, "ipAddress": "203.0.113.10"},
        {"apiId": "/apis/accounts", "subscriptionId": "/subscriptions/x", "userId": "/users/1"}]})
    http.route("get", "/apis/accounts/operations", 200, {"value": [
        {"name": "get-balance", "properties": {"displayName": "Balance", "method": "GET", "urlTemplate": "/balance"}}]})
    http.route("get", "/apis/fx/operations", 200, {"value": [
        {"name": "rates", "properties": {"method": "GET", "urlTemplate": "/rates"}}]})
    http.route("get", "/apis/accounts/policies", 200, {"value": [
        {"name": "policy", "properties": {"value": "<policies><inbound><validate-jwt header-name=\"Authorization\"/></inbound></policies>"}}]})
    http.route("get", "/apis/fx/policies", 200, {"value": []})
    http.route("get", "/apis/fx/products", 200, {"value": []})
    http.route("get", "apim1/policies", 200, {"value": []})
    http.pages("get", "apim1/apis", {"value": [API_A], "nextLink": f"https://management.azure.com{SID}/apis?$skiptoken=2"},
               {"value": [API_B]})
    http.route("get", "Microsoft.ApiManagement/service", 200, {"value": [SVC]})


def test_apim_assets_auth_traffic_and_paging(http, db):
    _apim_routes(http)
    c = AzureApimConnector(connector_id=1, credentials=APIM)
    res = c.sync(db)
    assert res.errors == [] and res.assets_new == 2
    acc = _asset(db, "Accounts")
    pp = acc.platform_properties
    assert (pp["base_url"], pp["version"], pp["auth_type"], pp["internet_facing"], pp["owner"]) == (
        "https://apim1.azure-api.net/accounts/v3", "v3", "jwt+subscription-key", True, "Core Banking")
    assert pp["routes"][0]["path"] == "/accounts/v3/balance"
    assert pp["traffic"] == {"calls": 1000, "4xx": 20, "5xx": 100, "unknown_callers": 0, "window_hours": 24}
    assert pp["gateway_raw"]["api"] == API_A and pp["gateway_raw"]["service"] == SVC  # all fields kept
    fx = _asset(db, "FX rates")
    assert fx.platform_properties["auth_type"] == "none"
    found = _open(db)
    assert set(found) == {"High rate of server errors (5xx) on API: Accounts",
                          "API route without authentication: FX rates",
                          "API called by unidentified callers: FX rates"}
    assert found["API route without authentication: FX rates"].severity == "high"
    # paging followed the ARM nextLink; the token went only to ARM
    api_lists = [u for m, u, _ in http.calls if u.endswith("apim1/apis") or "skiptoken" in u]
    assert len(api_lists) == 2
    assert all(kw["headers"] == {"Authorization": "Bearer arm"} for kw in http.sent("get", "management.azure.com"))


def test_apim_foreign_next_link_not_followed_and_traffic_optional(http, db):
    http.route("post", "login.microsoftonline.com", 200, {"access_token": "arm"})
    http.route("get", "/reports/", 403, {"error": {"code": "AuthorizationFailed"}})
    http.route("get", "apim1/policies", 200, {"value": []})
    http.route("get", "/operations", 200, {"value": []})
    http.route("get", "/policies", 200, {"value": []})
    http.route("get", "apim1/apis", 200, {"value": [API_A], "nextLink": "https://evil.example/steal"})
    http.route("get", "Microsoft.ApiManagement/service", 200, {"value": [SVC]})
    c = AzureApimConnector(connector_id=1, credentials=APIM)
    res = c.sync(db)
    assert res.errors == [] and res.assets_new == 1
    assert not any("evil.example" in u for _, u, _ in http.calls)
    assert any("nextLink" in n for n in res.extra["notes"]) and any("traffic" in n for n in res.extra["notes"])
    assert "traffic" not in _asset(db, "Accounts").platform_properties  # not read = not claimed


def test_apim_bad_ids_and_failed_sign_in(http):
    with pytest.raises(ConnectorCredentialsInvalid, match="tenant_id"):
        AzureApimConnector(connector_id=1, credentials={}).validate_credentials({**APIM, "tenant_id": "x"})
    http.route("post", "login.microsoftonline.com", 401, {"error": "invalid_client"})
    h = AzureApimConnector(connector_id=1, credentials=APIM).health_check()
    assert h.status == "error" and "sign-in failed" in h.detail


# ─── AWS API Gateway (boto3 stand-in) ───────────────────────────────

REST = {"id": "abc123", "name": "retail-api", "version": "2024-01", "createdDate": datetime(2024, 1, 2),
        "endpointConfiguration": {"types": ["REGIONAL"]}, "tags": {"Owner": "retail-team"},
        "apiKeySource": "HEADER", "disableExecuteApiEndpoint": False}
PRIVATE = {"id": "prv1", "name": "internal-api", "endpointConfiguration": {"types": ["PRIVATE"]}}
HTTPAPI = {"ApiId": "h1", "Name": "mobile", "ProtocolType": "HTTP", "ApiEndpoint": "https://h1.execute-api.us-east-1.amazonaws.com",
           "Tags": {"team": "mobile"}, "CreatedDate": datetime(2024, 5, 1)}


class _Client:
    def __init__(self, paged, **direct):
        self.paged, self.seen = paged, []
        for k, v in direct.items():
            setattr(self, k, v)

    def get_paginator(self, op):
        return SimpleNamespace(paginate=lambda **kw: (self.seen.append((op, kw)), self.paged[op](kw))[1])


def _fake_boto3(cw_values):
    def metric_pages(kw):
        res = []
        for q in kw["MetricDataQueries"]:
            m = q["MetricStat"]["Metric"]
            res.append({"Id": q["Id"], "Values": cw_values.get((m["Dimensions"][0]["Value"], m["MetricName"]), [])})
        return [{"MetricDataResults": res[:2]}, {"MetricDataResults": res[2:]}]  # results split over two pages
    resources = {"abc123": [{"id": "r", "path": "/orders", "resourceMethods": {
        "GET": {"httpMethod": "GET", "authorizationType": "NONE", "apiKeyRequired": False},
        "POST": {"httpMethod": "POST", "authorizationType": "COGNITO_USER_POOLS"},
        "OPTIONS": {"httpMethod": "OPTIONS", "authorizationType": "NONE"}}}],
        "prv1": [{"id": "q", "path": "/hr", "resourceMethods": {"GET": {"authorizationType": "NONE", "apiKeyRequired": True}}}]}
    clients = {
        "apigateway": _Client(
            {"get_rest_apis": lambda kw: [{"items": [REST]}, {"items": [PRIVATE]}],
             "get_resources": lambda kw: [{"items": resources[kw["restApiId"]]}]},
            get_stages=lambda restApiId: {"item": [{"stageName": "prod", "webAclArn": "arn:waf", "accessLogSettings": None}]},
            get_authorizers=lambda restApiId, limit: {"items": [{"id": "au", "type": "COGNITO_USER_POOLS"}]}),
        "apigatewayv2": _Client(
            {"get_apis": lambda kw: [{"Items": [HTTPAPI]}],
             "get_routes": lambda kw: [{"Items": [{"RouteKey": "GET /v1/profile", "AuthorizationType": "JWT"},
                                                  {"RouteKey": "OPTIONS /v1/profile", "AuthorizationType": "NONE"}]}],
             "get_stages": lambda kw: [{"Items": [{"StageName": "$default", "AccessLogSettings": {"Format": "x"}}]}],
             "get_authorizers": lambda kw: [{"Items": [{"AuthorizerType": "JWT"}]}]}),
        "cloudwatch": _Client({"get_metric_data": metric_pages}),
        "sts": SimpleNamespace(
            assume_role=lambda **_: {"Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"}},
            get_caller_identity=lambda: {"Arn": "arn:aws:sts::111:assumed-role/r/s"}),
    }
    session = SimpleNamespace(client=lambda name, **_: clients[name])
    return SimpleNamespace(client=lambda name, **_: clients[name], Session=lambda **_: session), clients


def test_aws_rest_and_http_apis(monkeypatch, db):
    fake, clients = _fake_boto3({("retail-api", "Count"): [600.0, 400.0], ("retail-api", "4XXError"): [300.0],
                                 ("retail-api", "5XXError"): [1.0], ("h1", "Count"): [50.0]})
    monkeypatch.setattr(aws_api_gateway, "_try_import_boto3", lambda: (fake, (Exception,)))
    monkeypatch.setattr(aws_inspector, "_try_import_boto3", lambda: (fake, (Exception,)))
    c = aws_api_gateway.AwsApiGatewayConnector(connector_id=1, credentials=AWS)
    assert c.health_check().status == "ok"
    res = c.sync(db)
    assert (res.assets_new, res.errors) == (3, [])
    retail = _asset(db, "retail-api")
    pp = retail.platform_properties
    assert (pp["base_url"], pp["version"], pp["auth_type"], pp["internet_facing"], pp["owner"]) == (
        "https://abc123.execute-api.us-east-1.amazonaws.com/prod", "2024-01", "mixed", True, "retail-team")
    assert [r["methods"] for r in pp["routes"]] == [["GET"], ["POST"]]  # OPTIONS preflight left out
    assert pp["traffic"]["calls"] == 1000.0 and pp["traffic"]["4xx"] == 300.0 and pp["traffic"]["unknown_callers"] is None
    assert pp["gateway_raw"]["api"]["createdDate"] == "2024-01-02 00:00:00"  # JSON-safe, still there
    assert set(pp["gateway_raw"]["api"]) == set(REST)
    assert pp["gateway_details"]["waf"] is True and pp["gateway_details"]["access_logging"] is False
    internal = _asset(db, "internal-api").platform_properties
    assert (internal["internet_facing"], internal["auth_type"]) == (False, "api-key")
    mobile = _asset(db, "mobile").platform_properties
    assert (mobile["auth_type"], mobile["base_url"], mobile["version"]) == (
        "jwt", "https://h1.execute-api.us-east-1.amazonaws.com", "v1")
    assert set(_open(db)) == {"API route without authentication: retail-api",
                              "High rate of rejected calls (4xx) on API: retail-api"}
    assert [op for op, _ in clients["apigateway"].seen].count("get_rest_apis") == 1  # both pages from one paginator


def test_aws_metrics_denied_keeps_api_list(monkeypatch, db):
    fake, clients = _fake_boto3({})
    clients["cloudwatch"].paged["get_metric_data"] = lambda kw: (_ for _ in ()).throw(PermissionError("AccessDenied"))
    monkeypatch.setattr(aws_api_gateway, "_try_import_boto3", lambda: (fake, (Exception,)))
    monkeypatch.setattr(aws_inspector, "_try_import_boto3", lambda: (fake, (Exception,)))
    res = aws_api_gateway.AwsApiGatewayConnector(connector_id=1, credentials=AWS).sync(db)
    assert res.errors == [] and res.assets_new == 3 and "CloudWatch" in res.extra["notes"][0]
    assert "traffic" not in _asset(db, "retail-api").platform_properties


def test_unread_traffic_keeps_its_findings_open(monkeypatch, db):
    """A day the metrics can't be read is not a day the error spike ended."""
    fake, clients = _fake_boto3({("retail-api", "Count"): [1000.0], ("retail-api", "4XXError"): [300.0]})
    monkeypatch.setattr(aws_api_gateway, "_try_import_boto3", lambda: (fake, (Exception,)))
    monkeypatch.setattr(aws_inspector, "_try_import_boto3", lambda: (fake, (Exception,)))
    c = aws_api_gateway.AwsApiGatewayConnector(connector_id=1, credentials=AWS)
    c.sync(db)
    assert "High rate of rejected calls (4xx) on API: retail-api" in _open(db)
    clients["cloudwatch"].paged["get_metric_data"] = lambda kw: (_ for _ in ()).throw(PermissionError("AccessDenied"))
    res = c.sync(db)
    assert res.extra["findings_closed"] == 0 and len(_open(db)) == 2


# ─── Apigee ─────────────────────────────────────────────────────────

def _bundle(*xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, x in enumerate(xml):
            z.writestr(f"apiproxy/policies/p{i}.xml", x)
        z.writestr("apiproxy/proxies/default.xml", "<ProxyEndpoint name='default'/>")
    return buf.getvalue()


def test_bundle_policy_types():
    data = _bundle('<?xml version="1.0"?><!-- key --><VerifyAPIKey name="Verify-1"/>', "<Quota name='q'/>")
    assert policy_types_from_bundle(data) == ["VerifyAPIKey", "Quota"]


PROXY_PAY = {"name": "payments", "revision": ["1", "2"], "metaData": {"createdAt": "1", "lastModifiedBy": "dev@bank"},
             "apiProxyType": "PROGRAMMABLE", "labels": {"owner": "payments-team"}}


def test_apigee_proxies_auth_traffic_and_paging(http, db, monkeypatch):
    monkeypatch.setattr(ApigeeConnector, "_token", lambda self: "gtok")
    bundles = {"payments": ["VerifyAPIKey", "Quota"], "legacy": ["AssignMessage"]}
    monkeypatch.setattr(ApigeeConnector, "_bundle_policy_types", lambda self, name, rev: bundles[name])
    def stat(rows):
        return {"environments": [{"name": "prod", "dimensions": [
            {"name": n, "metrics": [{"name": "sum(message_count)", "values": [str(v)]}]} for n, v in rows.items()]}]}
    # one body per stats call, in _STATS order: calls, 5xx, 4xx, calls with no app
    http.pages("get", "/environments/prod/stats/apiproxy",
               stat({"payments": 500, "legacy": 40}), stat({"payments": 5}), stat({"payments": 10}), stat({"payments": 7}))
    http.route("get", "/apis/payments/revisions/2", 200, {"basepaths": ["/v1/payments"], "policies": ["Verify-1"],
                                                          "proxies": ["default"], "revision": "2"})
    http.route("get", "/apis/legacy/revisions/1", 200, {"basepaths": ["/legacy"]})
    http.route("get", "/envgroups/public/attachments", 200, {"environmentGroupAttachments": [{"environment": "prod"}]})
    http.pages("get", "/envgroups", {"environmentGroups": [{"name": "internal", "hostnames": []}], "nextPageToken": "t2"},
               {"environmentGroups": [{"name": "public", "hostnames": ["api.bank.example"]}]})
    http.route("get", "/envgroups/internal/attachments", 200, {})
    http.route("get", "/deployments", 200, {"deployments": [
        {"environment": "prod", "apiProxy": "payments", "revision": "2", "deployStartTime": "1700"},
        {"environment": "prod", "apiProxy": "legacy", "revision": "1"}]})
    http.route("get", "/apis", 200, {"proxies": [PROXY_PAY, {"name": "legacy", "revision": ["1"]},
                                                 {"name": "draft", "revision": ["1"]}]})
    # specific routes must win over the generic "/envgroups" and "/apis" ones
    http.routes.sort(key=lambda r: ("attachments" not in r[1] and "revisions" not in r[1] and "stats" not in r[1]))

    res = ApigeeConnector(connector_id=1, credentials=APIGEE).sync(db)
    assert (res.assets_new, res.errors) == (3, [])
    pay = _asset(db, "payments").platform_properties
    assert (pay["base_url"], pay["version"], pay["auth_type"], pay["internet_facing"], pay["owner"]) == (
        "https://api.bank.example/v1/payments", "v1", "api-key", True, "payments-team")
    assert pay["traffic"] == {"calls": 500.0, "5xx": 5.0, "4xx": 10.0, "unknown_callers": 7.0, "window_hours": 24}
    assert pay["gateway_raw"]["proxy"] == PROXY_PAY
    draft = _asset(db, "draft").platform_properties
    assert (draft["auth_type"], draft["internet_facing"]) == ("unknown", False) and "traffic" not in draft
    assert set(_open(db)) == {"API route without authentication: legacy",
                              "API called by unidentified callers: payments"}
    tokens = [kw["params"] for kw in http.sent("get", "/envgroups") if kw.get("params") and "pageToken" in kw["params"]]
    assert tokens == [{"pageSize": 1000, "pageToken": "t2"}]
    assert all(kw["headers"] == {"Authorization": "Bearer gtok"} for _, _, kw in http.calls)


def test_apigee_bad_key_refused():
    with pytest.raises(ConnectorCredentialsInvalid, match="service-account"):
        ApigeeConnector(connector_id=1, credentials={}).validate_credentials(
            {**APIGEE, "service_account_json": '{"type": "authorized_user"}'})


# ─── Signals ────────────────────────────────────────────────────────

def test_signals_never_guess():
    quiet = GatewayApi("x", "x", routes=[{"path": "/", "auth_type": "unknown"}],
                       traffic={"calls": 99, "4xx": 99, "5xx": 99, "unknown_callers": None})
    assert signals(quiet) == []  # unknown auth, too few calls, unknown callers not offered
    assert keep_raw({"a": {"api_key": "k", "key_names": ["apikey"], "token_ttl": 5}}) == {
        "a": {"api_key": REDACTED, "key_names": ["apikey"], "token_ttl": 5}}
