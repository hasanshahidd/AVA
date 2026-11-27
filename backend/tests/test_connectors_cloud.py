"""Cloud connectors (the /cloud-connectors framework behind the Connectors page's
Cloud section): health_check success/failure, vendor-shape → CloudFinding mapping,
auth failure, and one real sync into ITAsset + Vulnerability on SQLite.
No network: requests is FakeHTTP; boto3 / oci are stand-ins."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.integrations.cloud import PROVIDER_REGISTRY, aws_inspector, aws_security_hub, oci_cloud_guard
from grc.modules.integrations.cloud.base import ConnectorCredentialsInvalid, ext_id
from grc.modules.integrations.cloud.lacework import LaceworkConnector
from grc.modules.integrations.cloud.prisma_cloud import PrismaCloudConnector
from grc.modules.integrations.cloud.wiz import WizConnector

from tests.fake_http import FakeHTTP

WIZ = {"client_id": "c", "client_secret": "s", "api_endpoint": "https://api.us17.app.wiz.io/graphql"}
PRISMA = {"api_url": "https://api2.eu.prismacloud.io", "access_key_id": "ak", "secret_key": "sk"}
LW = {"account": "acme", "key_id": "KID", "secret": "SEC"}


@pytest.fixture()
def http(monkeypatch):
    return FakeHTTP(monkeypatch)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[t.__table__ for t in
                                             (CloudConnector, ITAsset, Vulnerability, VulnerabilityAssetLink)])
    s = sessionmaker(bind=engine)()
    s.add(CloudConnector(id=1, tenant_id=1, provider="wiz", display_name="Wiz", is_active=True))
    s.commit()
    yield s
    s.close()


# ─── Wiz ────────────────────────────────────────────────────────────

def _wiz_auth(http):
    http.route("post", "auth.app.wiz.io/oauth/token", 200, {"access_token": "wt", "expires_in": 86400})


WIZ_PAGE = {"data": {"vulnerabilityFindings": {"nodes": [{
    "id": "f-1", "name": "CVE-2024-3094", "severity": "CRITICAL", "score": 10.0,
    "CVEDescription": "xz backdoor", "detailedName": "xz-utils", "version": "5.6.0",
    "vulnerableAsset": {"id": "a-1", "type": "VIRTUAL_MACHINE", "name": "build-vm", "region": "us-east-1",
                        "providerUniqueId": "arn:aws:ec2:us-east-1:111:instance/i-1"}}],
    "pageInfo": {"hasNextPage": False, "endCursor": None}}}}


def test_wiz_health_and_sync(http, db):
    _wiz_auth(http)
    http.route("post", "api.us17.app.wiz.io/graphql", 200, WIZ_PAGE)
    c = WizConnector(connector_id=1, credentials=WIZ)
    assert c.health_check().status == "ok"
    res = c.sync(db)
    assert (res.assets_new, res.vulnerabilities_new, res.errors) == (1, 1, [])
    v = db.query(Vulnerability).one()
    assert (v.cve_id, v.severity, v.cvss_score, v.vuln_id) == ("CVE-2024-3094", "critical", 10.0, "WIZ-f-1")
    assert db.query(ITAsset).one().name == "build-vm"
    assert db.query(VulnerabilityAssetLink).count() == 1
    assert http.sent("post", "graphql")[-1]["headers"]["Authorization"] == "Bearer wt"
    # Idempotent: a second sync updates, never duplicates.
    res2 = c.sync(db)
    assert (res2.assets_new, res2.vulnerabilities_new, res2.vulnerabilities_updated) == (0, 0, 1)


def test_wiz_bad_secret_and_bad_endpoint(http, db):
    http.route("post", "auth.app.wiz.io", 401, {"error": "access_denied"})
    c = WizConnector(connector_id=1, credentials=WIZ)
    assert c.health_check().status == "error"
    assert c.sync(db).errors and db.query(Vulnerability).count() == 0
    with pytest.raises(ConnectorCredentialsInvalid):
        c.validate_credentials({**WIZ, "api_endpoint": "http://evil.example/graphql"})


# ─── Prisma Cloud ───────────────────────────────────────────────────

def test_prisma_health_and_fetch(http):
    http.route("post", "/login", 200, {"token": "jwt"})
    http.pages("post", "/v2/alert",
               {"items": [{"id": "P-1", "status": "open",
                           "policy": {"name": "S3 bucket is publicly readable", "severity": "high",
                                      "description": "Public ACL", "recommendation": "Block public access"},
                           "resource": {"rrn": "rrn::s3:1", "name": "payroll-exports", "region": "eu-west-1",
                                        "resourceType": "s3"}}], "nextPageToken": "n2"},
               {"items": [{"id": "P-2", "policy": {"name": "SG open to world", "severity": "medium"},
                           "resource": {"id": "sg-1"}}]})
    c = PrismaCloudConnector(connector_id=1, credentials=PRISMA)
    assert c.health_check().status == "ok"
    f1, f2 = c.fetch_findings()
    assert (f1.resource_name, f1.severity, f1.external_id, f1.location) == ("payroll-exports", "high", "PC-P-1", "eu-west-1")
    assert "Block public access" in f1.description and f2.resource_id == "sg-1"
    calls = http.sent("post", "/v2/alert")
    assert calls[0]["headers"]["x-redlock-auth"] == "jwt" and calls[1]["json"]["pageToken"] == "n2"


def test_prisma_login_rejected(http):
    http.route("post", "/login", 401, None, text="")
    assert PrismaCloudConnector(connector_id=1, credentials=PRISMA).health_check().status == "error"


# ─── Lacework ───────────────────────────────────────────────────────

def test_lacework_health_and_fetch(http):
    http.route("post", "acme.lacework.net/api/v2/access/tokens", 201, {"token": "lt", "expiresAt": "x"})
    http.route("post", "/Vulnerabilities/Hosts/search", 200, {"data": [{
        "mid": 42, "vulnId": "CVE-2023-38408", "severity": "High", "status": "Active",
        "machineTags": {"Hostname": "bastion", "InstanceId": "i-9", "InternalIp": "10.9.0.1", "Zone": "us-east-1a"},
        "featureKey": {"name": "openssh", "version_installed": "8.9"},
        "cveProps": {"description": "ssh-agent RCE", "metadata": {"NVD": {"CVSSv3": {"Score": 9.8}}}}}],
        "paging": {"urls": {"nextPage": "https://acme.lacework.net/api/v2/Vulnerabilities/Hosts/search/p2"}}})
    http.route("get", "/search/p2", 200, {"data": [], "paging": {}})
    c = LaceworkConnector(connector_id=1, credentials=LW)
    assert c.health_check().status == "ok"
    [f] = c.fetch_findings()
    assert (f.cve_id, f.severity, f.cvss_score, f.resource_name, f.ip_address) == (
        "CVE-2023-38408", "high", 9.8, "bastion", "10.9.0.1")
    assert http.sent("post", "/access/tokens")[0]["headers"]["X-LW-UAKS"] == "SEC"


def test_lacework_bad_key(http):
    http.route("post", "/access/tokens", 401, {"message": "Unauthorized"})
    assert LaceworkConnector(connector_id=1, credentials=LW).health_check().status == "error"
    with pytest.raises(ConnectorCredentialsInvalid):
        LaceworkConnector(connector_id=1, credentials={}).validate_credentials({**LW, "account": "a/../b"})


# ─── AWS Security Hub (boto3 stand-in) ──────────────────────────────

class _FakeBoto3:
    def __init__(self, findings, deny=False):
        self.findings, self.deny = findings, deny

    def client(self, name, **_):
        return self._client(name)

    def Session(self, **_):
        return SimpleNamespace(client=lambda name, **__: self._client(name))

    def _client(self, name):
        if name == "sts":
            if self.deny:
                raise PermissionError("AccessDenied")
            return SimpleNamespace(
                assume_role=lambda **_: {"Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c"}},
                get_caller_identity=lambda: {"Arn": "arn:aws:sts::111:assumed-role/r/s"})
        pages = [{"Findings": self.findings}]
        return SimpleNamespace(get_paginator=lambda op: SimpleNamespace(paginate=lambda **_: pages))


AWS = {"role_arn": "arn:aws:iam::111122223333:role/r", "external_id": "x", "regions": ["us-east-1"]}
ASFF = {"Id": "arn:aws:securityhub:us-east-1:111:subscription/aws-foundational/v/1.0.0/EC2.8/finding/" + "a" * 40,
        "Title": "CVE-2024-6387 - openssh", "Description": "regreSSHion",
        "Severity": {"Label": "CRITICAL"},
        "Resources": [{"Id": "arn:aws:ec2:us-east-1:111:instance/i-0abc", "Region": "us-east-1"}],
        "Vulnerabilities": [{"Id": "CVE-2024-6387", "Cvss": [{"BaseScore": 8.1}],
                             "VulnerablePackages": [{"Name": "openssh-server"}]}]}


def test_security_hub_health_and_sync(monkeypatch, db):
    fake = _FakeBoto3([ASFF])
    monkeypatch.setattr(aws_inspector, "_try_import_boto3", lambda: (fake, (Exception,)))
    monkeypatch.setattr(aws_security_hub, "_try_import_boto3", lambda: (fake, (Exception,)))
    c = aws_security_hub.AwsSecurityHubConnector(connector_id=1, credentials=AWS)
    assert c.health_check().status == "ok"
    res = c.sync(db)
    assert (res.assets_new, res.vulnerabilities_new, res.errors) == (1, 1, [])
    v = db.query(Vulnerability).one()
    assert (v.cve_id, v.severity, v.cvss_score, v.affected_component) == ("CVE-2024-6387", "critical", 8.1, "openssh-server")
    assert len(v.vuln_id) <= 50 and v.vuln_id == ext_id("SH-", ASFF["Id"])
    assert db.query(ITAsset).one().name == "i-0abc"


def test_security_hub_assume_role_denied(monkeypatch, db):
    fake = _FakeBoto3([], deny=True)
    monkeypatch.setattr(aws_inspector, "_try_import_boto3", lambda: (fake, (PermissionError,)))
    monkeypatch.setattr(aws_security_hub, "_try_import_boto3", lambda: (fake, (PermissionError,)))
    c = aws_security_hub.AwsSecurityHubConnector(connector_id=1, credentials=AWS)
    assert c.health_check().status == "error"
    assert c.sync(db).errors


# ─── Oracle Cloud Guard (oci stand-in) ──────────────────────────────

OCI = {"tenancy_ocid": "ocid1.tenancy.oc1..aaaa", "user_ocid": "ocid1.user.oc1..bbbb", "fingerprint": "aa:bb",
       "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----", "region": "me-jeddah-1"}


def _fake_oci(problems, fail=False):
    def list_problems(**_):
        if fail:
            raise RuntimeError("NotAuthenticated")
        return SimpleNamespace(data=problems)
    client = SimpleNamespace(list_problems=list_problems)
    return SimpleNamespace(
        config=SimpleNamespace(validate_config=lambda cfg: None),
        cloud_guard=SimpleNamespace(CloudGuardClient=lambda cfg: client),
        pagination=SimpleNamespace(list_call_get_all_results=lambda fn, **kw: fn(**kw)))


def test_cloud_guard_health_and_fetch(monkeypatch):
    p = SimpleNamespace(id="ocid1.cloudguardproblem.oc1.me-jeddah-1." + "z" * 60, risk_level="HIGH",
                        detector_rule_id="BUCKET_IS_PUBLIC", resource_id="ocid1.bucket.oc1..x",
                        resource_name="statements", resource_type="Bucket", region="me-jeddah-1",
                        description=None, recommendation="Make the bucket private")
    monkeypatch.setattr(oci_cloud_guard, "_try_import_oci", lambda: _fake_oci([p]))
    c = oci_cloud_guard.OciCloudGuardConnector(connector_id=1, credentials=OCI)
    assert c.health_check().status == "ok"
    [f] = c.fetch_findings()
    assert (f.title, f.severity, f.resource_name, f.description) == (
        "Bucket Is Public", "high", "statements", "Make the bucket private")
    assert len(f.external_id) <= 50


def test_cloud_guard_auth_failure_and_missing_sdk(monkeypatch):
    monkeypatch.setattr(oci_cloud_guard, "_try_import_oci", lambda: _fake_oci([], fail=True))
    c = oci_cloud_guard.OciCloudGuardConnector(connector_id=1, credentials=OCI)
    assert c.health_check().status == "error"
    monkeypatch.setattr(oci_cloud_guard, "_try_import_oci", lambda: None)
    assert "not installed" in c.health_check().detail


# ─── Catalogue ──────────────────────────────────────────────────────

def test_cloud_catalogue_has_eight():
    assert len(PROVIDER_REGISTRY) >= 8
    for cls in PROVIDER_REGISTRY.values():
        assert cls.display_label and cls.credentials_schema
