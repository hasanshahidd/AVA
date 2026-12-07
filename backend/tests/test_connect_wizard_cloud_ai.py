"""Connect wizard, end to end on SQLite for the three cloud accounts (F14): POST /connect-wizard/handshake ->
stored connection (secret encrypted, never returned) -> credentials resolved back from that row -> collect
(faked SDKs) -> AI items ingested on the account asset -> cloud:ai findings written after the commit."""
import json
import time
from types import SimpleNamespace as NS

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from grc.models import CredentialProfile, DiscoveryCampaign, DiscoveryRun, IntegrationConnection, ITAsset, Vulnerability, get_db
from grc.modules.asset_discovery.services import cloud_ai
from grc.modules.asset_discovery.services import platform_collectors as pc
from grc.modules.compliance_plugins.services import preflight
from grc.routers import connect_wizard_router as cw
from tests.ai_inventory_db import make_db, stub_pentest
from tests.test_cloud_ai import CRED, _account, _dep, _endpoint, aws_session, fake_azure, fake_vertex

SA_KEY = json.dumps({"type": "service_account", "project_id": "p1", "private_key": "-----BEGIN PRIVATE KEY-----\nx\n",
                     "client_email": "caiva@p1.iam.gserviceaccount.com"})
AZ_SECRET = "az-secret-value-123"
AWS_SECRET = "aws-secret-key-456"


@pytest.fixture()
def wiz(monkeypatch):
    stub_pentest(monkeypatch)
    db = make_db(threaded=True)
    ITAsset.__table__.metadata.create_all(db.get_bind(), tables=[
        IntegrationConnection.__table__, CredentialProfile.__table__, DiscoveryCampaign.__table__, DiscoveryRun.__table__])
    app = FastAPI()
    app.include_router(cw.router)
    app.dependency_overrides[get_db] = lambda: db
    seen = {}

    def fake_preflight(itype, creds):          # the real preflights are tested in test_gcp/azure_onboarding
        seen["preflight"] = (itype, creds)
        return preflight.PreflightResult(True, "ok", "fake")
    monkeypatch.setattr(preflight, "preflight_check", fake_preflight)
    yield NS(db=db, client=TestClient(app), seen=seen, mp=monkeypatch)
    db.close()


def _collector(wiz, kind_props):
    """collect_platform stand-in: records the creds the wizard resolved from the stored row, returns the
    account properties with the faked AI block."""
    def fake(itype, creds):
        wiz.seen["collect"] = (itype, creds)
        return "cloud", kind_props()
    wiz.mp.setattr(pc, "collect_platform", fake)


def _handshake(wiz, platform, **body):
    tok = cw._sign({"tenant_id": 1, "nonce": f"n-{platform}", "platform": platform, "user_id": None,
                    "exp": int(time.time()) + 600})
    r = wiz.client.post("/connect-wizard/handshake", json={"tenant_token": tok, **body})
    assert r.status_code == 200, r.text
    return r


def _check(wiz, r, secret, itype):
    db = wiz.db
    assert secret not in r.text                                                   # never echoed back
    conn = db.get(IntegrationConnection, r.json()["connection_id"])
    assert conn.integration_type == itype and secret not in json.dumps(conn.credentials_extra_json or {})
    assert secret not in (conn.password or "")
    a = db.get(ITAsset, r.json()["asset_id"])
    db.refresh(a)
    assert a.platform_kind == "cloud" and a.credential_profile_id
    pp = a.platform_properties
    assert pp["ai_items"] and "items" not in pp["ai_services"]["data"] and pp["ai_services"]["data"]["sections"]
    found = db.query(Vulnerability).filter(Vulnerability.source == "cloud:ai", Vulnerability.status == "open").all()
    assert found, "cloud AI findings are written after the handshake's commit"
    assert db.query(DiscoveryRun).one().status == "succeeded"
    return conn, a, found


def test_aws_handshake_stores_collects_and_raises_findings(wiz):
    _collector(wiz, lambda: {"provider": "AWS", "ai_services": cloud_ai.collect_aws_ai(aws_session(), ["us-east-1"], "111")})
    r = _handshake(wiz, "aws", hostname="Production AWS", os_name="AWS Account · us-east-1",
                   service_account="AKIAEXAMPLE", agent_password=AWS_SECRET)
    _, a, found = _check(wiz, r, AWS_SECRET, "aws_readonly")
    itype, creds = wiz.seen["collect"]
    assert itype == "aws_readonly" and creds["aws_secret_access_key"] == AWS_SECRET and creds["ai_discovery_enabled"] is True
    assert {i["key"] for i in a.platform_properties["ai_items"]} >= {"aws.bedrock.agent"}


def test_azure_handshake_runs_preflight_stores_encrypted_and_raises_findings(wiz):
    acct = _account("oai1")
    fake_azure(wiz.mp, [acct], {"oai1": [_dep(acct, "chat", "Microsoft.DefaultV2")]},
               lambda url, tok: (200, {"value": []}) if "diagnosticSettings" in url else (403, None))
    _collector(wiz, lambda: {"provider": "Azure", "ai_services": cloud_ai.collect_azure_ai(CRED, "s1")})
    r = _handshake(wiz, "azure", hostname="Production Azure", service_account="cid-1",
                   azure_tenant_id=" tid-1 ", azure_client_id="cid-1", azure_client_secret=AZ_SECRET,
                   azure_subscription_id="s1")
    assert wiz.seen["preflight"] == ("azure_readonly", {"azure_tenant_id": "tid-1", "azure_client_id": "cid-1",
                                                        "azure_client_secret": AZ_SECRET, "azure_subscription_id": "s1"})
    conn, _, found = _check(wiz, r, AZ_SECRET, "azure_readonly")
    assert conn.credentials_extra_json["azure_tenant_id"] == "tid-1"
    _, creds = wiz.seen["collect"]
    assert creds["azure_client_secret"] == AZ_SECRET and creds["azure_subscription_id"] == "s1"
    assert any(v.title.startswith("Cloud AI endpoint open to the internet") for v in found)


def test_gcp_handshake_stores_the_key_encrypted_and_raises_findings(wiz):
    fake_vertex(wiz.mp, {"us-central1": [_endpoint(1)]})
    _collector(wiz, lambda: {"provider": "GCP", "ai_services": cloud_ai.collect_gcp_ai(object(), "p1", ["us-central1"])})
    r = _handshake(wiz, "gcp", hostname="Production GCP", service_account="caiva@p1.iam.gserviceaccount.com",
                   gcp_service_account_json=SA_KEY, gcp_locations="us-central1")
    assert wiz.seen["preflight"][0] == "gcp_readonly"
    conn, _, _ = _check(wiz, r, "PRIVATE KEY", "gcp_readonly")
    assert conn.credentials_extra_json["gcp_project_id"] == "p1"            # from the key file
    _, creds = wiz.seen["collect"]
    assert creds["gcp_service_account_json"] == SA_KEY and creds["gcp_locations"] == "us-central1"


def test_failed_preflight_stores_nothing(wiz):
    wiz.mp.setattr(preflight, "preflight_check", lambda itype, creds: preflight.PreflightResult(
        False, "permission_denied", "App cid-1 cannot read subscription s1 (missing ...). Grant the Reader role"))
    tok = cw._sign({"tenant_id": 1, "nonce": "n-x", "platform": "azure", "user_id": None, "exp": int(time.time()) + 600})
    r = wiz.client.post("/connect-wizard/handshake", json={
        "tenant_token": tok, "hostname": "x", "azure_tenant_id": "t", "azure_client_id": "cid-1",
        "azure_client_secret": AZ_SECRET, "azure_subscription_id": "s1"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "permission_denied" and AZ_SECRET not in r.text
    assert wiz.db.query(IntegrationConnection).count() == 0 and wiz.db.query(ITAsset).count() == 0
